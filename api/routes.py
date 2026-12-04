from __future__ import annotations

import asyncio
import platform
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Body, File, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field, ValidationError

from core.config import AppSettings, ConfigManager
from core.events import EventBus
from core.models import (
    BenchmarkSuite, BenchmarkTier, CodexAuthCacheStatus, CodexAuthResetResult, CodexModelsResponse,
    DiagnosticRunRecord, NetworkProbeReport, SnifferMetricEvent, SnifferStatus, utc_now,
)
from core.notifier import send_notification
from core.paths import get_data_dir
from core.proxy_detect import ProxyDetector
from core.scorer import SanityScorer
from core.storage import StorageManager
from probe.benchmark import BenchmarkEngine
from probe.codex_auth import inspect_codex_auth_cache, reset_codex_auth_cache
from probe.codex_models import MODEL_ID_PATTERN, REASONING_EFFORT_PATTERN, discover_codex_models, read_codex_config
from probe.codex_runner import CodexCLIInfo, CodexRunner
from probe.network import NetworkProbe
from probe.proxy_sniffer import LocalProxySniffer, SnifferMode
from probe.suite_loader import SuiteLoader, SuiteValidationError

router = APIRouter(prefix="/api")
_MAX_UPLOAD = 2 * 1024 * 1024


class NetworkRequest(BaseModel):
    proxy_override: str | None = None
    force_refresh: bool = False


class DiagnosticRequest(NetworkRequest):
    suite_id: str | None = "standard"
    codex_model: str | None = None
    reasoning_effort: str | None = None
    run_network: bool = True


class SnifferStartRequest(BaseModel):
    port: int | None = Field(default=None, ge=1, le=65535)
    mode: SnifferMode = "reverse_proxy"
    upstream_base_url: str | None = None


@dataclass(slots=True)
class _ActiveRun:
    record: DiagnosticRunRecord
    cancel: asyncio.Event
    reasoning_effort: str | None = None
    task: asyncio.Task[None] | None = None


class AppServices:
    def __init__(
        self, data_dir: Path, codex_runner: CodexRunner | None, network_probe: NetworkProbe | None,
    ) -> None:
        self.data_dir = data_dir
        self.config = ConfigManager(data_dir / "settings.json")
        self.storage = StorageManager(data_dir / "sanitycheck.db")
        self.event_bus = EventBus()
        self.suites = SuiteLoader(custom_dir=data_dir / "custom_suites")
        self.sniffer = LocalProxySniffer(self.event_bus, self.storage)
        self.codex_runner = codex_runner
        self.network = network_probe if network_probe is not None else NetworkProbe(self.event_bus)
        if isinstance(self.network, NetworkProbe):
            self.network.event_bus = self.event_bus
        self._active: _ActiveRun | None = None
        self._run_lock = asyncio.Lock()
        self._suite_lock = asyncio.Lock()
        self._closing = False
        self._health_lock = asyncio.Lock()
        self._health_cli: tuple[str | None, CodexCLIInfo] | None = None
        self._health_route: tuple[str | None, float, str] | None = None

    async def health_snapshot(self) -> dict[str, Any]:
        settings = await asyncio.to_thread(self.config.load)
        config = await asyncio.to_thread(read_codex_config)
        async with self._health_lock:
            if self.codex_runner is not None:
                cli = self.codex_runner.cli_info or await self.codex_runner.detect_cli()
            else:
                if self._health_cli is None or self._health_cli[0] != settings.codex_binary:
                    cli = await CodexRunner(settings.codex_binary).detect_cli()
                    self._health_cli = (settings.codex_binary, cli)
                else:
                    cli = self._health_cli[1]
            cached = self._health_route
            if cached is None or cached[0] != settings.proxy_override or monotonic() >= cached[1]:
                route = await asyncio.to_thread(ProxyDetector().detect, settings.proxy_override)
                routing_mode = route.routing_mode.value
                self._health_route = (settings.proxy_override, monotonic() + 5, routing_mode)
            else:
                routing_mode = cached[2]
        active = self._active
        return {
            "status": "ok", "version": "0.1.0", "os": platform.system(), "arch": platform.machine(),
            "codex_found": cli.available, "codex_path": str(cli.binary) if cli.binary is not None else None,
            "codex_version": cli.version, "routing_mode": routing_mode,
            "current_model": config.model if config is not None else None,
            "current_reasoning_effort": config.reasoning_effort if config is not None else None,
            "active_run_id": active.record.run_id if active and active.record.status == "running" else None,
            "sniffer_running": self.sniffer.get_status().running,
        }

    async def invalidate_health_cache(self) -> None:
        async with self._health_lock:
            self._health_cli = self._health_route = None

    async def reset_codex_auth(self) -> CodexAuthResetResult:
        async with self._run_lock:
            if self._closing or self._active is not None:
                raise HTTPException(409, "请在诊断结束后清理认证缓存")
            try:
                backup_root = get_data_dir(self.data_dir) / "codex_auth_backups"
                result = await asyncio.to_thread(reset_codex_auth_cache, backup_root)
            except OSError:
                raise HTTPException(409, "无法安全完成认证缓存清理，请检查目录权限及 Codex 是否仍在使用缓存") from None
            await self.invalidate_health_cache()
            return result

    async def initialize(self) -> None:
        await self.storage.init_db()
        self._closing = False

    async def close(self) -> None:
        async with self._run_lock:
            self._closing = True
            active = self._active
            if active is not None:
                active.cancel.set()
        try:
            if active is not None and active.task is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(active.task), timeout=10)
                except TimeoutError:
                    active.task.cancel()
                    await asyncio.gather(active.task, return_exceptions=True)
        finally:
            await self.sniffer.stop()

    async def start_run(self, args: DiagnosticRequest) -> DiagnosticRunRecord:
        async with self._run_lock:
            if self._closing:
                raise HTTPException(503, "SanityCheck is shutting down")
            if self._active is not None:
                raise HTTPException(409, "A diagnostic run is already in progress")
            if args.suite_id is None and not args.run_network:
                raise HTTPException(422, "Enable the network probe or select a benchmark suite")
            suite = await _get_suite(self, args.suite_id) if args.suite_id is not None else None
            settings = await asyncio.to_thread(self.config.load)
            config = await asyncio.to_thread(read_codex_config)
            current_model = config.model if config is not None else None
            model = args.codex_model if args.codex_model is not None else settings.codex_model or current_model
            if model is not None and not MODEL_ID_PATTERN.fullmatch(model):
                raise HTTPException(422, "Invalid Codex model ID")
            effort = args.reasoning_effort or None
            if effort is not None and not REASONING_EFFORT_PATTERN.fullmatch(effort):
                raise HTTPException(422, "Invalid Codex reasoning effort")
            if effort is None and config is not None and model == current_model:
                detected_effort = config.reasoning_effort
                if detected_effort and REASONING_EFFORT_PATTERN.fullmatch(detected_effort):
                    effort = detected_effort
            record = DiagnosticRunRecord(
                run_id=str(uuid4()), status="running", tier=suite.tier if suite else "network",
                suite_id=suite.id if suite else None,
                codex_model=model,
            )
            await self.storage.save_run(record)
            active = _ActiveRun(record=record, cancel=asyncio.Event(), reasoning_effort=effort)
            self._active = active
            active.task = asyncio.create_task(self._run(active, args, suite, settings), name=f"diagnostic:{record.run_id}")
            return record.model_copy()

    async def cancel_run(self, run_id: str) -> None:
        async with self._run_lock:
            active = self._active
            if active is not None and active.record.run_id == run_id and active.record.status == "running":
                active.cancel.set()
                return
            if await self.storage.get_run(run_id) is None:
                raise HTTPException(404, "Diagnostic run not found")
            raise HTTPException(409, "Diagnostic run is no longer active")

    async def _run(
        self, active: _ActiveRun, args: DiagnosticRequest, suite: BenchmarkSuite | None, settings: AppSettings,
    ) -> None:
        record, cancel = active.record, active.cancel
        run_id = record.run_id
        try:
            await self.event_bus.publish("run.started", {
                "run_id": run_id, "suite_id": record.suite_id, "tier": record.tier,
            }, run_id)

            if args.run_network and not cancel.is_set():
                probe = asyncio.create_task(self.network.run_full_probe(
                    proxy_override=args.proxy_override if args.proxy_override is not None else settings.proxy_override,
                    force_refresh=args.force_refresh, run_id=run_id,
                ))
                stopper = asyncio.create_task(cancel.wait())
                try:
                    await asyncio.wait({probe, stopper}, return_when=asyncio.FIRST_COMPLETED)
                    if probe.done() and not cancel.is_set():
                        record.network_report = await probe
                        await self.storage.save_ip_probe(record.network_report)
                finally:
                    for task in (probe, stopper):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(probe, stopper, return_exceptions=True)

            if suite is not None and not cancel.is_set():
                runner = self.codex_runner if self.codex_runner is not None else CodexRunner(settings.codex_binary)
                engine = BenchmarkEngine(runner, self.suites, self.event_bus)
                record.benchmark_report = await engine.run_suite(
                    suite, run_id, codex_model=record.codex_model, cancel_event=cancel,
                    reasoning_effort=active.reasoning_effort,
                )
                if not cancel.is_set() and (
                    not record.benchmark_report.case_results or
                    all(case.status == "error" for case in record.benchmark_report.case_results)
                ):
                    cli = runner.cli_info
                    record.error_message = cli.error if cli is not None and cli.error else "Codex benchmark could not run"
                    record.status = "failed"

            if cancel.is_set():
                record.status = "cancelled"
            elif record.status == "running":
                samples, recent_runs, auth_cache = [], [], None
                if suite is not None:
                    samples, recent_runs, auth_cache = await asyncio.gather(
                        self.storage.get_baseline_samples(record.tier, record.codex_model),
                        self.storage.get_recent_completed_runs(codex_model=record.codex_model),
                        asyncio.to_thread(inspect_codex_auth_cache),
                    )
                if cancel.is_set():
                    record.status = "cancelled"
                else:
                    recent = self.sniffer.get_recent_anomalies() if self.sniffer.get_status().running else []
                    record.sanity_result = SanityScorer.score(
                        suite=suite, network_report=record.network_report, benchmark_report=record.benchmark_report,
                        baseline_samples=samples, sniffer_events=recent,
                        recent_runs=recent_runs, auth_cache=auth_cache,
                    )
                    record.status = "completed"
        except asyncio.CancelledError:
            if record.status == "running":
                record.status = "cancelled"
        except Exception as exc:
            record.status = "failed"
            record.error_message = f"Diagnostic failed ({type(exc).__name__})"
            await self.event_bus.log("error", "diagnostics", record.error_message, run_id)
        finally:
            try:
                record.completed_at = utc_now()
                try:
                    await self.storage.save_run(record)
                except Exception:
                    record.status = "failed"
                    record.error_message = "Could not persist diagnostic results"
                    await self.event_bus.log("error", "diagnostics", record.error_message, run_id)
                await self.event_bus.publish("run.completed", record.model_dump(mode="json"), run_id)
                if record.status == "completed" and record.sanity_result is not None:
                    score = record.sanity_result.sanity_score
                    await send_notification("SanityCheck 诊断完成", f"满血指数 {score:.1f}", settings.notifications_enabled)
            finally:
                async with self._run_lock:
                    if self._active is active:
                        self._active = None


def _services(request: Request) -> AppServices:
    return request.app.state.services


async def _get_suite(services: AppServices, suite_id: str) -> BenchmarkSuite:
    try:
        return await asyncio.to_thread(services.suites.get_suite, suite_id)
    except KeyError:
        raise HTTPException(404, "Suite not found") from None
    except SuiteValidationError as exc:
        raise HTTPException(422, exc.field_errors) from None


@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    return await _services(request).health_snapshot()


@router.get("/codex/models")
async def codex_models(request: Request) -> CodexModelsResponse:
    settings = await asyncio.to_thread(_services(request).config.load)
    return await asyncio.to_thread(discover_codex_models, settings.codex_model)


@router.get("/codex/auth/status")
async def codex_auth_status(response: Response) -> CodexAuthCacheStatus:
    response.headers["Cache-Control"] = "no-store"
    return await asyncio.to_thread(inspect_codex_auth_cache)


@router.post("/codex/auth/reset")
async def reset_auth_cache(request: Request, response: Response) -> CodexAuthResetResult:
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") == "cross-site" or (
        origin is not None and origin != str(request.base_url).rstrip("/")
    ):
        raise HTTPException(403, "认证缓存清理仅支持同源请求")
    response.headers["Cache-Control"] = "no-store"
    return await _services(request).reset_codex_auth()


@router.get("/config")
async def get_config(request: Request) -> AppSettings:
    return await asyncio.to_thread(_services(request).config.load)


@router.put("/config")
async def update_config(request: Request, patch: dict[str, Any]) -> AppSettings:
    services = _services(request)
    try:
        settings = await asyncio.to_thread(services.config.update, patch)
    except ValidationError as exc:
        raise HTTPException(422, exc.errors(include_url=False, include_input=False, include_context=False)) from None
    await services.invalidate_health_cache()
    return settings


@router.post("/probe/network")
async def probe_network(
    request: Request, args: Annotated[NetworkRequest, Body()] = NetworkRequest(),
) -> NetworkProbeReport:
    services = _services(request)
    settings = await asyncio.to_thread(services.config.load)
    report = await services.network.run_full_probe(
        proxy_override=args.proxy_override if args.proxy_override is not None else settings.proxy_override,
        force_refresh=args.force_refresh,
    )
    await services.storage.save_ip_probe(report)
    return report


@router.get("/suites")
async def list_suites(request: Request) -> list[BenchmarkSuite]:
    try:
        return await asyncio.to_thread(_services(request).suites.list_all_suites)
    except SuiteValidationError as exc:
        raise HTTPException(422, exc.field_errors) from None


@router.get("/suites/template")
async def suite_template(
    request: Request, format: Literal["yaml", "json"] = "yaml",
) -> Response:
    name, media_type, content = await asyncio.to_thread(_services(request).suites.export_template, format)
    return Response(content, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/suites/import", status_code=201)
async def import_suite(request: Request, file: Annotated[UploadFile, File()]) -> BenchmarkSuite:
    services = _services(request)
    try:
        content = await file.read(_MAX_UPLOAD + 1)
    finally:
        await file.close()
    if len(content) > _MAX_UPLOAD:
        raise HTTPException(413, "Suite exceeds the 2 MB size limit")
    async with services._suite_lock:
        try:
            suite = await asyncio.to_thread(services.suites.import_suite_bytes, file.filename or "", content)
        except SuiteValidationError as exc:
            raise HTTPException(422, exc.field_errors) from None
        # The same ID can already exist on disk in YAML form.
        entries = await asyncio.to_thread(services.suites._custom_suites)
        path = next(path for path, candidate in entries if candidate.id == suite.id)
        await services.storage.upsert_custom_suite_meta(suite.id, suite.name, path, suite.metadata)
    return suite


@router.get("/suites/{suite_id}")
async def get_suite(request: Request, suite_id: str) -> BenchmarkSuite:
    return await _get_suite(_services(request), suite_id)


@router.delete("/suites/{suite_id}", status_code=204)
async def delete_suite(request: Request, suite_id: str) -> Response:
    services = _services(request)
    async with services._suite_lock:
        suite = await _get_suite(services, suite_id)
        if suite.is_builtin:
            raise HTTPException(403, "Built-in suites cannot be deleted")
        try:
            await asyncio.to_thread(services.suites.delete_custom_suite, suite.id)
        except PermissionError:
            raise HTTPException(403, "Suite cannot be deleted") from None
        except KeyError:
            raise HTTPException(404, "Suite not found") from None
        await services.storage.delete_custom_suite_meta(suite.id)
    return Response(status_code=204)


@router.post("/diagnostics/run", status_code=202)
async def run_diagnostics(
    request: Request, args: Annotated[DiagnosticRequest, Body()] = DiagnosticRequest(),
) -> DiagnosticRunRecord:
    return await _services(request).start_run(args)


@router.post("/diagnostics/{run_id}/cancel", status_code=202)
async def cancel_diagnostics(request: Request, run_id: str) -> dict[str, str]:
    await _services(request).cancel_run(run_id)
    return {"run_id": run_id, "status": "cancelling"}


@router.get("/diagnostics/{run_id}")
async def get_diagnostics(request: Request, run_id: str) -> DiagnosticRunRecord:
    record = await _services(request).storage.get_run(run_id)
    if record is None:
        raise HTTPException(404, "Diagnostic run not found")
    return record


@router.get("/history")
async def history(
    request: Request, tier: str | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0, model: str | None = None,
) -> dict[str, Any]:
    runs, total = await _services(request).storage.list_runs(tier, limit, offset, codex_model=model or None)
    return {"runs": runs, "total": total, "limit": limit, "offset": offset}


@router.get("/baseline")
async def baseline(
    request: Request, tier: BenchmarkTier = "standard", model: str | None = None,
) -> dict[str, Any]:
    samples = await _services(request).storage.get_baseline_samples(tier, model or None)
    summary = SanityScorer.summarize_baseline(samples)
    return {"tier": tier, "model": model or None, "samples": samples, **summary.model_dump(mode="json")}


@router.get("/sniffer/status")
async def sniffer_status(request: Request) -> SnifferStatus:
    return _services(request).sniffer.get_status()


@router.post("/sniffer/start")
async def start_sniffer(
    request: Request, args: Annotated[SnifferStartRequest, Body()] = SnifferStartRequest(),
) -> SnifferStatus:
    services = _services(request)
    settings = await asyncio.to_thread(services.config.load)
    try:
        return await services.sniffer.start(
            args.port if args.port is not None else settings.sniffer_port,
            args.mode, args.upstream_base_url if args.upstream_base_url is not None else settings.sniffer_upstream_url,
            proxy_override=settings.proxy_override,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except RuntimeError:
        raise HTTPException(409, "Sniffer is already running") from None
    except OSError:
        raise HTTPException(503, "Could not bind the sniffer listener") from None


@router.post("/sniffer/stop")
async def stop_sniffer(request: Request) -> SnifferStatus:
    return await _services(request).sniffer.stop()


@router.get("/sniffer/events")
async def sniffer_events(
    request: Request, limit: Annotated[int, Query(ge=1, le=2000)] = 50,
) -> list[SnifferMetricEvent]:
    return await _services(request).storage.list_sniffer_events(limit)

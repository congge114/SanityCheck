from __future__ import annotations

import asyncio
import logging
import os
import platform
import signal
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from time import monotonic
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Body, File, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field, ValidationError

from core.autostart import AutoStartError, AutoStartManager
from core.config import AppSettings, ConfigIOError, ConfigManager
from core.events import EventBus
from core.models import (
    AgentId, AgentStatusItem, AppliedModelStandard, BenchmarkReport, BenchmarkSuite, BenchmarkTier, CodexAuthCacheStatus,
    CodexAuthResetResult, CodexModelsResponse, DiagnosticRunRecord, ModelStandardRule, NetworkProbeReport,
    ModelTrackInfo, ModelVendorInfo, SnifferMetricEvent, SnifferStatus, TokenizerFingerprintReport,
    VendorDetectionResult, utc_now,
)
from core.notifier import send_notification
from core.paths import get_data_dir
from core.profiles import (
    BUILTIN_MODEL_STANDARDS, MODEL_PROFILES, MODEL_TRACKS, MODEL_VENDORS, VALID_MODEL_TRACKS, VALID_VENDOR_IDS,
    ModelProfileId, ModelProfileSpec, detect_model_vendor, resolve_model_standard,
)
from core.proxy_detect import ProxyDetector
from core.scorer import SanityScorer, evaluate_effort_gradient
from core.storage import CorruptRunError, StorageManager
from core.updater import AppUpdater, UpdateStatus
from core.version import APP_VERSION
from probe.agent_models import clear_agent_models_cache, discover_agent_models
from probe.benchmark import BenchmarkEngine
from probe.case_generator import MAX_SEED, resolve_seed
from probe.codex_auth import inspect_codex_auth_cache, reset_codex_auth_cache
from probe.codex_models import MODEL_ID_PATTERN, REASONING_EFFORT_PATTERN, discover_codex_models, read_codex_config
from probe.codex_runner import CodexCLIInfo, CodexRunner
from probe.llm_judge import LLMJudgeEvaluator, judge_secrets
from probe.network import NetworkProbe
from probe.proxy_sniffer import LocalProxySniffer, SnifferMode
from probe.runners import BaseAgentRunner, RUNNER_REGISTRY, create_runner
from probe.runners.base import redact_secrets
from probe.runners.openai_api import valid_api_model
from probe.suite_loader import SuiteLoader, SuiteValidationError
from probe.tokenizer_fingerprint import TokenizerFingerprinter

router = APIRouter(prefix="/api")
_MAX_UPLOAD = 2 * 1024 * 1024
_NON_CACHE_BUSTING_CONFIG_KEYS = {
    "theme", "notifications_enabled", "companion_mode", "pet_character", "pet_follow_agent", "pet_size",
    "companion_on_top", "companion_hide_taskbar", "companion_surface", "pet_edge_cling_enabled", "pet_edge_cling_delay_sec",
    "auto_check_updates", "launch_at_login", "ignored_update_version",
    "tokenizer_fingerprint_enabled", "tokenizer_abort_on_mismatch",
}
logger = logging.getLogger(__name__)


class NetworkRequest(BaseModel):
    proxy_override: str | None = None
    force_refresh: bool = False
    agent_id: AgentId = "codex"


class TokenizerProbeRequest(NetworkRequest):
    codex_model: str | None = None


class DiagnosticRequest(TokenizerProbeRequest):
    suite_id: str | None = "standard"
    reasoning_effort: str | None = None
    run_network: bool = True
    run_tokenizer_check: bool = False
    abort_on_tokenizer_mismatch: bool | None = None
    seed: int | None = Field(default=None, ge=0, le=MAX_SEED)
    model_profile: ModelProfileId = "auto"
    enable_judge: bool | None = None
    effort_gradient_check: bool = False
    compare_low_effort: str | None = None
    compare_high_effort: str | None = None


class SnifferStartRequest(BaseModel):
    port: int | None = Field(default=None, ge=1, le=65535)
    mode: SnifferMode = "reverse_proxy"
    upstream_base_url: str | None = None


class UpdateCheckRequest(BaseModel):
    force: bool = False


class UpdateIgnoreRequest(BaseModel):
    version: str | None = None


@dataclass(slots=True)
class _ActiveRun:
    record: DiagnosticRunRecord
    cancel: asyncio.Event
    reasoning_effort: str | None = None
    low_effort: str | None = None
    task: asyncio.Task[None] | None = None


class AppServices:
    def __init__(
        self, data_dir: Path, codex_runner: CodexRunner | None, network_probe: NetworkProbe | None,
    ) -> None:
        self.data_dir = data_dir
        self.config = ConfigManager(data_dir / "settings.json")
        self.storage = StorageManager(data_dir / "sanitycheck.db")
        self.event_bus = EventBus()
        self.autostart = AutoStartManager()
        self.updater = AppUpdater(data_dir, self.config, self.event_bus)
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
        self.config_update_lock = asyncio.Lock()
        self._health_cli: tuple[str | None, CodexCLIInfo] | None = None
        self._health_route: tuple[str | None, float, str] | None = None
        self._agents_lock = asyncio.Lock()
        self._agents_cache: tuple[float, list[AgentStatusItem]] | None = None

    async def health_snapshot(self) -> dict[str, Any]:
        try:
            settings = await asyncio.to_thread(self.config.load)
        except ConfigIOError:
            settings = AppSettings()
        secrets = judge_secrets(settings)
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
            "status": "ok", "version": APP_VERSION, "os": platform.system(), "arch": platform.machine(),
            "codex_found": cli.available, "codex_path": redact_secrets(str(cli.binary), secrets) if cli.binary is not None else None,
            "codex_version": redact_secrets(cli.version, secrets), "routing_mode": routing_mode,
            "current_model": redact_secrets(config.model, secrets) if config is not None else None,
            "current_reasoning_effort": config.reasoning_effort if config is not None else None,
            "model_provider": redact_secrets(config.model_provider, secrets) if config is not None else None,
            "active_run_id": active.record.run_id if active and active.record.status == "running" else None,
            "sniffer_running": self.sniffer.get_status().running,
        }

    async def invalidate_health_cache(self) -> None:
        clear_agent_models_cache()
        async with self._health_lock:
            self._health_cli = self._health_route = None
        async with self._agents_lock:
            self._agents_cache = None

    def runner_for(self, agent_id: AgentId, settings: AppSettings) -> BaseAgentRunner:
        if agent_id == "codex" and self.codex_runner is not None:
            return self.codex_runner
        return create_runner(agent_id, settings)

    async def agents_snapshot(self) -> list[AgentStatusItem]:
        async with self._agents_lock:
            cached = self._agents_cache
            if cached is not None and monotonic() < cached[0]:
                return cached[1]
            settings = await asyncio.to_thread(self.config.load)
            secrets = judge_secrets(settings)

            async def status(agent_id: AgentId) -> AgentStatusItem:
                runner = self.runner_for(agent_id, settings)
                info = runner.cli_info or await runner.detect_cli()
                return AgentStatusItem(
                    agent_id=agent_id, display_name=runner.display_name, available=info.available,
                    binary_path=redact_secrets(str(info.binary), secrets) if info.binary else None,
                    version=redact_secrets(info.version, secrets), error=redact_secrets(info.error, secrets),
                    supports_multi_turn=runner.supports_multi_turn,
                    supports_reasoning_effort=runner.supports_reasoning_effort,
                )

            items = await asyncio.gather(*(status(agent_id) for agent_id in RUNNER_REGISTRY))
            self._agents_cache = (monotonic() + 10, items)
            return items

    async def run_network_probe(
        self, args: NetworkRequest, settings: AppSettings, agent_id: AgentId, run_id: str | None = None,
    ) -> NetworkProbeReport:
        options: dict[str, Any] = {"run_id": run_id} if run_id is not None else {}
        if agent_id != "codex":
            options["target_agent"] = agent_id
            if agent_id == "openai_api":
                options["custom_base_url"] = settings.openai_api_base_url
        return await self.network.run_full_probe(
            proxy_override=args.proxy_override if args.proxy_override is not None else settings.proxy_override,
            force_refresh=args.force_refresh, **options,
        )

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
        try:
            settings = await asyncio.to_thread(self.config.load)
            await asyncio.to_thread(self.autostart.sync_if_enabled, settings.launch_at_login)
        except Exception:
            logger.debug("Could not refresh login autostart entry on startup", exc_info=True)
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
            try:
                await self.updater.close()
            finally:
                await self.sniffer.stop()

    async def start_run(self, args: DiagnosticRequest) -> DiagnosticRunRecord:
        async with self._run_lock:
            if self._closing:
                raise HTTPException(503, "SanityCheck is shutting down")
            if self.updater.is_installing():
                raise HTTPException(409, "An application update is currently being installed")
            if self._active is not None:
                raise HTTPException(409, "A diagnostic run is already in progress")
            for effort_option in (args.compare_low_effort, args.compare_high_effort):
                if effort_option is not None and not REASONING_EFFORT_PATTERN.fullmatch(effort_option):
                    raise HTTPException(422, "Invalid comparison reasoning effort")
            if args.effort_gradient_check and args.suite_id is None:
                raise HTTPException(422, "Effort gradient check requires a benchmark suite")
            if args.suite_id is None and not args.run_network and not args.run_tokenizer_check:
                raise HTTPException(422, "Enable a probe or select a benchmark suite")
            suite = await _get_suite(self, args.suite_id) if args.suite_id is not None else None
            settings = await asyncio.to_thread(self.config.load)
            agent_id = args.agent_id if "agent_id" in args.model_fields_set else settings.default_agent
            config = await asyncio.to_thread(read_codex_config) if agent_id == "codex" else None
            current_model = config.model if config is not None else None
            model = args.codex_model
            if model is None and agent_id == "codex":
                model = settings.codex_model or current_model
            elif model is None and (suite is not None or args.run_tokenizer_check):
                catalog = await discover_agent_models(agent_id, settings)
                model = catalog.current_model
                if agent_id == "openai_api":
                    model = (catalog.models[0].slug if catalog.models else "gpt-4o")
            valid_model = valid_api_model if agent_id == "openai_api" else MODEL_ID_PATTERN.fullmatch
            if model is not None and not valid_model(model):
                raise HTTPException(422, "Invalid Codex model ID" if agent_id == "codex" else "Invalid model ID")
            if model is not None and any(secret in model for secret in judge_secrets(settings)):
                raise HTTPException(422, "Invalid model ID")
            effort = args.reasoning_effort or None
            if effort is not None and not REASONING_EFFORT_PATTERN.fullmatch(effort):
                raise HTTPException(422, "Invalid Codex reasoning effort")
            if effort is None and config is not None and model == current_model:
                detected_effort = config.reasoning_effort
                if detected_effort and REASONING_EFFORT_PATTERN.fullmatch(detected_effort):
                    effort = detected_effort
            checked_runner = None
            if agent_id not in {"codex", "openai_api"} and (effort is not None or args.effort_gradient_check):
                checked_runner = self.runner_for(agent_id, settings)
                if checked_runner.cli_info is None:
                    await checked_runner.detect_cli()
                if not checked_runner.supports_reasoning_effort:
                    if args.effort_gradient_check:
                        raise HTTPException(422, "Selected runner cannot set reasoning effort for gradient checks")
                    effort = None
            low_effort = None
            if args.effort_gradient_check:
                low_effort = (args.compare_low_effort or "low").lower()
                requested_high = (args.reasoning_effort or "").lower()
                effort = (args.compare_high_effort or (
                    requested_high if requested_high and requested_high != low_effort else "high"
                )).lower()
                if low_effort == effort:
                    raise HTTPException(422, "Low and high comparison reasoning efforts must differ")
                if checked_runner is None:
                    checked_runner = self.runner_for(agent_id, settings)
                if not checked_runner.supports_reasoning_effort:
                    raise HTTPException(422, "Selected runner cannot set reasoning effort for gradient checks")
            record = DiagnosticRunRecord(
                run_id=str(uuid4()), status="running", tier=suite.tier if suite else "network",
                suite_id=suite.id if suite else None,
                codex_model=model, agent_id=agent_id, seed=resolve_seed(args.seed),
                judge_enabled=bool(suite and (settings.judge_enabled if args.enable_judge is None else args.enable_judge)),
            )
            await self.storage.save_run(record)
            active = _ActiveRun(
                record=record, cancel=asyncio.Event(), reasoning_effort=effort, low_effort=low_effort,
            )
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
        evaluator = LLMJudgeEvaluator(settings) if record.judge_enabled else None
        effective_proxy = (args.proxy_override if args.proxy_override is not None else settings.proxy_override)
        run_settings = settings.model_copy(update={"proxy_override": effective_proxy}) if (
            args.proxy_override is not None
        ) else settings
        abort_on_mismatch = (
            settings.tokenizer_abort_on_mismatch
            if args.abort_on_tokenizer_mismatch is None else args.abort_on_tokenizer_mismatch
        )
        low_report = None
        runner = None
        benchmark_aborted = False
        try:
            await self.event_bus.publish("run.started", {
                "run_id": run_id, "suite_id": record.suite_id, "tier": record.tier,
            }, run_id)

            if args.run_network and not cancel.is_set():
                probe = asyncio.create_task(self.run_network_probe(args, settings, record.agent_id, run_id))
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

            if args.run_tokenizer_check and not cancel.is_set():
                runner = self.runner_for(record.agent_id, run_settings)
                await self.event_bus.publish("tokenizer.started", {"agent_id": record.agent_id}, run_id)
                report = record.tokenizer_report = await TokenizerFingerprinter(runner).run(
                    record.codex_model, cancel_event=cancel,
                )
                benchmark_aborted = (
                    suite is not None and abort_on_mismatch and report.status in {"mismatch", "spoofed_usage"}
                    and report.confidence >= 0.78
                )
                report.aborted_benchmark = benchmark_aborted
                await self.event_bus.publish("tokenizer.completed", report.model_dump(mode="json"), run_id)
                if benchmark_aborted:
                    await self.event_bus.log("warn", "diagnostics", "词表指纹不匹配，已中止后续题库。", run_id)

            if suite is not None and not benchmark_aborted and not cancel.is_set():
                if runner is None:
                    runner = self.runner_for(record.agent_id, run_settings)
                secrets = tuple(sorted({
                    value for value in (*judge_secrets(settings), (effective_proxy or "").strip(),
                                        settings.openai_api_base_url, settings.judge_base_url) if value
                }, key=len, reverse=True))
                engine = BenchmarkEngine(
                    runner, self.suites, self.event_bus, secrets=secrets, judge_evaluator=evaluator,
                    timeout_multiplier=settings.case_timeout_multiplier,
                )

                async def run_phase(effort: str | None, phase: str | None = None) -> BenchmarkReport:
                    if phase is not None:
                        await self.event_bus.publish("effort_gradient.phase", {
                            "phase": phase, "effort": effort, "seed": record.seed,
                        }, run_id)
                    phase_report = await engine.run_suite(
                        suite, run_id, codex_model=record.codex_model, cancel_event=cancel,
                        reasoning_effort=effort, seed=record.seed,
                    )
                    if phase is not None and any(case.status == "cancelled" for case in phase_report.case_results):
                        cancel.set()
                    return phase_report

                if active.low_effort is None:
                    report = record.benchmark_report = await run_phase(active.reasoning_effort)
                else:
                    record.seed = resolve_seed(record.seed)
                    report = low_report = await run_phase(active.low_effort, "low")
                    if not cancel.is_set() and any(case.status != "error" for case in low_report.case_results):
                        report = record.benchmark_report = await run_phase(active.reasoning_effort, "high")
                if not cancel.is_set() and all(case.status == "error" for case in report.case_results):
                    cli = runner.cli_info
                    case_error = next(
                        (case.error_message for case in report.case_results if case.error_message and case.error_message.strip()),
                        None,
                    )
                    message = (cli.error if cli is not None else None) or case_error or (
                        f"{runner.display_name} benchmark could not run"
                    )
                    record.error_message = " ".join(redact_secrets(message, secrets).split())[:400]
                    record.status = "failed"

            if cancel.is_set():
                record.status = "cancelled"
            elif record.status == "running":
                samples, recent_runs, auth_cache = [], [], None
                if record.benchmark_report is not None:
                    samples, recent_runs = await asyncio.gather(
                        self.storage.get_baseline_samples(record.tier, record.codex_model, agent_id=record.agent_id,
                                                          reasoning_effort=active.reasoning_effort),
                        self.storage.get_recent_completed_runs(codex_model=record.codex_model, agent_id=record.agent_id),
                    )
                    if record.agent_id == "codex":
                        auth_cache = await asyncio.to_thread(inspect_codex_auth_cache)
                if cancel.is_set():
                    record.status = "cancelled"
                else:
                    recent = self.sniffer.get_recent_anomalies() if self.sniffer.get_status().running else []
                    network = record.network_report
                    target_proxy = effective_proxy if record.agent_id == "openai_api" else None
                    if target_proxy is None and network is not None:
                        target_proxy = network.proxy_info.proxy_url
                    self_judging = evaluator is not None and evaluator.is_self_judging(
                        record.agent_id, record.codex_model,
                        settings.openai_api_base_url if record.agent_id == "openai_api" else None,
                        target_proxy=target_proxy,
                    )
                    profile, standard = resolve_model_standard(
                        args.model_profile, record.agent_id, record.codex_model, active.reasoning_effort, suite=suite,
                    )
                    if low_report is not None and record.benchmark_report is not None:
                        assert record.seed is not None
                        record.effort_gradient = evaluate_effort_gradient(
                            low_report, record.benchmark_report, record.seed, standard,
                        )
                    record.sanity_result = SanityScorer.score(
                        suite=suite, network_report=record.network_report, benchmark_report=record.benchmark_report,
                        baseline_samples=samples, sniffer_events=recent,
                        recent_runs=recent_runs, auth_cache=auth_cache,
                        profile=profile, standard=standard, self_judge_warning=self_judging,
                        effort_gradient=record.effort_gradient,
                        tokenizer_report=record.tokenizer_report,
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


@router.get("/agents")
async def agents(request: Request) -> list[AgentStatusItem]:
    return await _services(request).agents_snapshot()


@router.get("/profiles")
async def profiles() -> list[ModelProfileSpec]:
    return list(MODEL_PROFILES.values())


class BuiltinStandardEntry(BaseModel):
    vendor_family: str
    rule: ModelStandardRule


class StandardsResponse(BaseModel):
    builtin: list[BuiltinStandardEntry]
    resolved: AppliedModelStandard | None = None
    detected_vendor: VendorDetectionResult | None = None


class VendorsResponse(BaseModel):
    vendors: list[ModelVendorInfo]
    detected: VendorDetectionResult | None = None
    model_tracks: list[ModelTrackInfo] = Field(default_factory=list)


@router.get("/vendors")
async def vendors(
    model: str | None = None,
    agent_id: AgentId | None = None,
    vendor_id: str | None = None,
) -> VendorsResponse:
    if vendor_id and vendor_id != "auto" and vendor_id not in VALID_VENDOR_IDS:
        raise HTTPException(422, "Invalid vendor_id")
    detected = None
    if any(value is not None for value in (model, agent_id, vendor_id)):
        detected = detect_model_vendor(model, agent_id, vendor_id)
    return VendorsResponse(vendors=list(MODEL_VENDORS), detected=detected, model_tracks=list(MODEL_TRACKS))


@router.get("/standards")
async def standards(
    request: Request,
    model: str | None = None,
    reasoning_effort: str | None = None,
    agent_id: AgentId | None = None,
    profile_id: ModelProfileId | None = None,
    suite_id: str | None = None,
) -> StandardsResponse:
    resolved = None
    detected = None
    if any(value is not None for value in (model, reasoning_effort, agent_id, profile_id, suite_id)):
        suite = await _get_suite(_services(request), suite_id) if suite_id is not None else None
        _, resolved = resolve_model_standard(profile_id or "auto", agent_id or "codex", model, reasoning_effort, suite)
        detected = detect_model_vendor(model, agent_id)
    return StandardsResponse(
        builtin=[BuiltinStandardEntry(vendor_family=family, rule=rule) for family, rule in BUILTIN_MODEL_STANDARDS],
        resolved=resolved,
        detected_vendor=detected,
    )


@router.post("/judge/test")
async def test_judge_connection(request: Request) -> dict[str, Any]:
    settings = await asyncio.to_thread(_services(request).config.load)
    return await LLMJudgeEvaluator(settings).test_connection()


@router.get("/agents/{agent_id}/models")
async def agent_models(agent_id: AgentId, request: Request) -> CodexModelsResponse:
    settings = await asyncio.to_thread(_services(request).config.load)
    return await discover_agent_models(agent_id, settings)


@router.get("/codex/auth/status")
async def codex_auth_status(response: Response) -> CodexAuthCacheStatus:
    response.headers["Cache-Control"] = "no-store"
    return await asyncio.to_thread(inspect_codex_auth_cache)


@router.post("/codex/auth/reset")
async def reset_auth_cache(request: Request, response: Response) -> CodexAuthResetResult:
    _same_origin_guard(request, "认证缓存清理仅支持同源请求")
    response.headers["Cache-Control"] = "no-store"
    return await _services(request).reset_codex_auth()


def _same_origin_guard(request: Request, detail: str = "Desktop controls require a same-origin request") -> None:
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") == "cross-site" or (
        origin is not None and origin != str(request.base_url).rstrip("/")
    ):
        raise HTTPException(403, detail)


@router.get("/update/status")
async def update_status(request: Request, response: Response) -> UpdateStatus:
    response.headers["Cache-Control"] = "no-store"
    return _services(request).updater.get_status()


@router.post("/update/check")
async def check_update(request: Request, args: UpdateCheckRequest | None = None) -> UpdateStatus:
    _same_origin_guard(request)
    return await _services(request).updater.check_for_updates(force=args.force if args else False)


@router.post("/update/install")
async def install_update(request: Request) -> UpdateStatus:
    _same_origin_guard(request)
    services = _services(request)
    shell = getattr(request.app.state, "desktop_shell", None)

    def restart() -> None:
        if shell is not None:
            shell.quit_app()
        else:
            os.kill(os.getpid(), signal.SIGTERM)

    async with services._run_lock:
        if services._active is not None and services._active.record.status == "running":
            raise HTTPException(409, "请在诊断结束后安装更新")
        try:
            return await services.updater.start_install(restart)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None


@router.post("/update/ignore")
async def ignore_update(request: Request, args: UpdateIgnoreRequest) -> UpdateStatus:
    _same_origin_guard(request)
    services = _services(request)
    async with services.config_update_lock:
        try:
            return await services.updater.set_ignored_version(args.version)
        except ValidationError as exc:
            raise HTTPException(422, exc.errors(include_url=False, include_input=False, include_context=False)) from None


def _config_payload(services: AppServices, settings: AppSettings, *, sync_autostart: bool = False) -> dict[str, Any]:
    autostart_state = services.autostart.status()
    payload = ConfigManager.public_dump(settings)
    if sync_autostart and autostart_state.supported:
        payload["launch_at_login"] = autostart_state.enabled
    payload["launch_at_login_supported"] = autostart_state.supported
    payload["launch_at_login_reason"] = autostart_state.reason
    return payload


@router.get("/config")
async def get_config(request: Request, response: Response) -> dict[str, Any]:
    services = _services(request)
    settings = await asyncio.to_thread(services.config.load)
    response.headers["Cache-Control"] = "no-store"
    return await asyncio.to_thread(_config_payload, services, settings, sync_autostart=True)


@router.put("/config")
async def update_config(request: Request, response: Response, patch: dict[str, Any]) -> dict[str, Any]:
    services = _services(request)
    async with services.config_update_lock:
        try:
            validated = await asyncio.to_thread(services.config.preview_update, patch)
        except ValidationError as exc:
            raise HTTPException(422, exc.errors(include_url=False, include_input=False, include_context=False)) from None
        if "launch_at_login" in patch:
            try:
                await asyncio.to_thread(services.autostart.set_enabled, validated.launch_at_login)
            except AutoStartError as exc:
                raise HTTPException(400, str(exc)) from None
        try:
            settings = await asyncio.to_thread(services.config.update, patch)
        except ValidationError as exc:
            raise HTTPException(422, exc.errors(include_url=False, include_input=False, include_context=False)) from None
        if set(patch) - _NON_CACHE_BUSTING_CONFIG_KEYS:
            await services.invalidate_health_cache()
        public = await asyncio.to_thread(_config_payload, services, settings)
        await services.event_bus.publish("config.updated", public)
        if shell := getattr(request.app.state, "desktop_shell", None):
            try:
                await asyncio.to_thread(shell.on_config_updated, settings)
            except Exception:
                logger.warning("Could not apply desktop companion settings")
    response.headers["Cache-Control"] = "no-store"
    return public


@router.get("/desktop/status")
async def desktop_status(request: Request) -> dict[str, Any]:
    shell = getattr(request.app.state, "desktop_shell", None)
    if shell is not None:
        return await asyncio.to_thread(shell.status)
    return {"desktop_mode": False, "main_visible": True, "companion_visible": False, "expanded_mode": "collapsed"}


def _desktop_shell(request: Request) -> Any:
    _same_origin_guard(request)
    shell = getattr(request.app.state, "desktop_shell", None)
    if shell is None:
        raise HTTPException(501, "Desktop companion requires desktop mode")
    return shell


@router.post("/desktop/companion")
async def show_desktop_companion(request: Request) -> dict[str, Any]:
    return await asyncio.to_thread(_desktop_shell(request).show_companion, True)


@router.post("/desktop/companion/hide")
async def hide_desktop_companion(request: Request) -> dict[str, Any]:
    return await asyncio.to_thread(_desktop_shell(request).hide_companion)


@router.post("/desktop/main")
async def open_desktop_main(request: Request) -> dict[str, Any]:
    return await asyncio.to_thread(_desktop_shell(request).open_main_window, True)


@router.post("/desktop/quit")
async def quit_desktop(request: Request) -> dict[str, Any]:
    return await asyncio.to_thread(_desktop_shell(request).quit_app)


@router.post("/probe/network")
async def probe_network(
    request: Request, args: Annotated[NetworkRequest, Body()] = NetworkRequest(),
) -> NetworkProbeReport:
    services = _services(request)
    settings = await asyncio.to_thread(services.config.load)
    agent_id = args.agent_id if "agent_id" in args.model_fields_set else settings.default_agent
    report = await services.run_network_probe(args, settings, agent_id)
    await services.storage.save_ip_probe(report)
    return report


@router.post("/probe/tokenizer")
async def probe_tokenizer(
    request: Request, args: Annotated[TokenizerProbeRequest, Body()] = TokenizerProbeRequest(),
) -> TokenizerFingerprintReport:
    services = _services(request)
    settings = await asyncio.to_thread(services.config.load)
    agent_id = args.agent_id if "agent_id" in args.model_fields_set else settings.default_agent
    model = args.codex_model
    if model is None and agent_id == "codex":
        config = await asyncio.to_thread(read_codex_config)
        model = settings.codex_model or (config.model if config else None)
    elif model is None:
        catalog = await discover_agent_models(agent_id, settings)
        model = (catalog.models[0].slug if catalog.models else "gpt-4o") if agent_id == "openai_api" else catalog.current_model
    valid_model = valid_api_model if agent_id == "openai_api" else MODEL_ID_PATTERN.fullmatch
    if model is not None and (not valid_model(model) or any(secret in model for secret in judge_secrets(settings))):
        raise HTTPException(422, "Invalid model ID")
    if args.proxy_override is not None:
        settings = settings.model_copy(update={"proxy_override": args.proxy_override})
    return await TokenizerFingerprinter(services.runner_for(agent_id, settings)).run(model)


@router.get("/suites")
async def list_suites(
    request: Request,
    agent_id: AgentId | None = None,
    vendor_id: str | None = None,
    model: str | None = None,
    capability_band: Literal["auto", "fast", "balanced", "flagship", "apex"] | None = None,
    model_track: str | None = None,
) -> list[BenchmarkSuite]:
    if vendor_id not in (None, "auto") and vendor_id not in VALID_VENDOR_IDS:
        raise HTTPException(422, "Invalid vendor_id")
    if model_track not in (None, "auto") and model_track not in VALID_MODEL_TRACKS:
        raise HTTPException(422, "Invalid model_track")
    if capability_band == "auto":
        detected = detect_model_vendor(model, agent_id, None if vendor_id in (None, "auto") else vendor_id)
        capability_band = detected.capability_band
        if vendor_id in (None, "auto"):
            vendor_id = detected.vendor_id
            if model_track in (None, "auto"):
                model_track = detected.model_track
    elif vendor_id in (None, "auto") and (capability_band is not None or model is not None or vendor_id == "auto"):
        vendor_id = detect_model_vendor(model, agent_id).vendor_id
    loader = _services(request).suites
    try:
        if model_track not in (None, "auto"):
            return await asyncio.to_thread(loader.list_all_suites, model_track=model_track)
        if vendor_id is not None:
            if capability_band is not None:
                return await asyncio.to_thread(loader.list_all_suites, vendor_id=vendor_id, capability_band=capability_band)
            return await asyncio.to_thread(loader.list_all_suites, vendor_id=vendor_id)
        return await asyncio.to_thread(loader.list_all_suites, agent_id=agent_id)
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
        if suite_id.casefold() in {"vendor_cases", "tier_cases"}:
            raise HTTPException(403, "Built-in suites cannot be deleted")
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
    offset: Annotated[int, Query(ge=0)] = 0, model: str | None = None, agent_id: AgentId | None = None,
) -> dict[str, Any]:
    runs, total = await _services(request).storage.list_runs(tier, limit, offset, model or None, agent_id)
    return {"runs": runs, "total": total, "limit": limit, "offset": offset}


def _case_has_score_sample(case: Any) -> bool:
    return case.status in {"passed", "failed", "timeout"} or bool(case.validator_results)


def _case_has_duration_sample(case: Any) -> bool:
    return case.status in {"passed", "failed", "timeout"} or (case.turns_count > 0 and case.duration_ms > 0)


def _compare_run_entry(record: DiagnosticRunRecord) -> dict[str, Any]:
    benchmark, score = record.benchmark_report, record.sanity_result
    cases = benchmark.case_results if benchmark else []
    scored_cases = [case for case in cases if _case_has_score_sample(case)]
    timed_cases = [case for case in cases if _case_has_duration_sample(case)]
    token_sum = sum(case.input_tokens + case.output_tokens for case in cases)

    if score and score.deterministic_score is not None:
        deterministic_score: float | None = score.deterministic_score
    elif benchmark and not record.judge_enabled and scored_cases:
        deterministic_score = (
            benchmark.weighted_score
            if len(scored_cases) == len(cases)
            else round(sum(case.score for case in scored_cases) / len(scored_cases), 1)
        )
    else:
        deterministic_score = None

    if score:
        ip_component: float | None = score.ip_component
    elif record.network_report is not None:
        ip_component = record.network_report.ip_composite_score
    else:
        ip_component = None

    if benchmark and timed_cases:
        median_duration: float | None = (
            benchmark.median_case_duration_ms
            if len(timed_cases) == len(cases)
            else float(median(case.duration_ms for case in timed_cases))
        )
    else:
        median_duration = None

    if benchmark and (token_sum > 0 or bool(scored_cases) or record.status == "completed"):
        total_tokens: int | None = token_sum
    else:
        total_tokens = None

    return {
        "run_id": record.run_id, "status": record.status, "error_message": record.error_message,
        "started_at": record.started_at, "seed": record.seed, "suite_id": record.suite_id,
        "agent_id": record.agent_id, "codex_model": record.codex_model, "tier": record.tier,
        "profile_name": score.profile_name if score else None, "sanity_score": score.sanity_score if score else None,
        "deterministic_score": deterministic_score,
        "judge_score": score.judge_score if score else None, "ip_component": ip_component,
        "latency_component": score.latency_component if score else None,
        "median_case_duration_ms": median_duration,
        "total_tokens": total_tokens,
        "attribution_title": score.attribution_title if score else None,
        "total_cases": len(cases),
        "measured_cases": len(scored_cases),
        "partial_metrics": bool(
            record.status != "completed"
            and (bool(scored_cases) or bool(timed_cases) or ip_component is not None or token_sum > 0)
        ),
    }


@router.get("/compare")
async def compare(request: Request, run_ids: Annotated[str, Query(min_length=3, max_length=768)]) -> dict[str, Any]:
    ids = [item.strip() for item in run_ids.split(",")]
    if not 2 <= len(ids) <= 6 or not all(ids) or len(set(ids)) != len(ids):
        raise HTTPException(422, "Specify 2–6 distinct run IDs")
    storage = _services(request).storage
    try:
        records = await storage.get_runs(ids)
    except CorruptRunError:
        raise HTTPException(500, "A stored diagnostic run is corrupt") from None
    runs, matrix = [], {}
    for record in records:
        if record is None:
            raise HTTPException(404, "One or more diagnostic runs were not found")
        benchmark = record.benchmark_report
        runs.append(_compare_run_entry(record))
        for case in benchmark.case_results if benchmark else ():
            row = matrix.setdefault(case.case_id, {
                "case_id": case.case_id, "title": case.title,
                "scores": dict.fromkeys(ids), "statuses": dict.fromkeys(ids),
            })
            row["statuses"][record.run_id] = case.status
            row["scores"][record.run_id] = case.score if _case_has_score_sample(case) else None
    return {"runs": runs, "cases": list(matrix.values())}


@router.get("/baseline")
async def baseline(
    request: Request, tier: BenchmarkTier = "standard", model: str | None = None, agent_id: AgentId = "codex",
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    samples = await _services(request).storage.get_baseline_samples(
        tier, model or None, agent_id=agent_id, reasoning_effort=reasoning_effort,
    )
    summary = SanityScorer.summarize_baseline(samples)
    return {"tier": tier, "model": model or None, "agent_id": agent_id, "samples": samples, **summary.model_dump(mode="json")}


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

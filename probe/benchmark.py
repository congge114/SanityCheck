from __future__ import annotations

import asyncio
from statistics import median
from time import perf_counter
from typing import Any

from core.events import EventBus
from core.models import BenchmarkCase, BenchmarkReport, BenchmarkSuite, CaseResult
from probe.codex_runner import CodexRunner, CodexTurnOutput, SandboxContext
from probe.suite_loader import SuiteLoader
from probe.validators import ValidationContext, evaluate_case_validators


def _codex_event_preview(event: dict[str, Any]) -> tuple[str, str]:
    event_type = event.get("type")
    if not isinstance(event_type, str):
        event_type = "unknown"
    item = event.get("item")
    item = item if isinstance(item, dict) else {}
    item_type = item.get("type")
    if not isinstance(item_type, str) or not item_type:
        item_type = event_type
    error = event.get("error")
    error_message = error.get("message") if isinstance(error, dict) else error
    for value in (item.get("text"), item.get("command"), item.get("message"),
                  item.get("aggregated_output"), event.get("message"), error_message):
        if isinstance(value, str) and (preview := value.strip()):
            return item_type, preview[:200]
    return item_type, item_type[:200]


class BenchmarkEngine:
    def __init__(
        self, codex_runner: CodexRunner, suite_loader: SuiteLoader, event_bus: EventBus,
    ) -> None:
        self.codex_runner = codex_runner
        self.suite_loader = suite_loader
        self.event_bus = event_bus

    async def run_suite(
        self, suite: BenchmarkSuite, run_id: str, codex_model: str | None = None,
        cancel_event: asyncio.Event | None = None, *, reasoning_effort: str | None = None,
    ) -> BenchmarkReport:
        started = perf_counter()
        cli = self.codex_runner.cli_info or await self.codex_runner.detect_cli()
        if not cli.available:
            await self.event_bus.log("error", "benchmark", cli.error or "Codex CLI unavailable", run_id)
            return BenchmarkReport(
                suite_id=suite.id, suite_name=suite.name, tier=suite.tier, codex_model=codex_model,
                codex_version=cli.version, total_duration_ms=(perf_counter() - started) * 1000,
            )

        results: list[CaseResult] = []
        weights: list[float] = []
        total = len(suite.cases)
        for index, case in enumerate(suite.cases, start=1):
            if cancel_event is not None and cancel_event.is_set():
                break
            await self.event_bus.publish("benchmark.case_started", {
                "index": index, "total": total, "case_id": case.id, "title": case.title,
                "category": case.category,
            }, run_id)
            result = await self._run_case(case, run_id, codex_model, cancel_event, reasoning_effort)
            results.append(result)
            weights.append(max(0.0, case.weight))
            await self.event_bus.publish("benchmark.case_completed", result.model_dump(mode="json"), run_id)
            if result.status == "cancelled":
                break

        weight = sum(weights)
        passed = sum(result.status == "passed" for result in results)
        return BenchmarkReport(
            suite_id=suite.id, suite_name=suite.name, tier=suite.tier, codex_model=codex_model,
            codex_version=cli.version, total_cases=len(results), passed_cases=passed,
            pass_rate=passed / len(results) if results else 0.0,
            weighted_score=round(sum(w * result.score for w, result in zip(weights, results)) / weight, 1)
            if weight else 0.0,
            total_duration_ms=(perf_counter() - started) * 1000,
            median_case_duration_ms=median(result.duration_ms for result in results) if results else 0.0,
            total_tokens=sum(result.input_tokens + result.output_tokens for result in results),
            case_results=results,
        )

    async def _run_case(
        self, case: BenchmarkCase, run_id: str, codex_model: str | None,
        cancel_event: asyncio.Event | None, reasoning_effort: str | None = None,
    ) -> CaseResult:
        result = CaseResult(case_id=case.id, title=case.title, category=case.category, status="error")
        started = perf_counter()
        options = {"reasoning_effort": reasoning_effort} if reasoning_effort else {}

        async def run() -> None:
            async with SandboxContext(case.fixtures) as sandbox:
                output: CodexTurnOutput | None = None
                for turn, prompt in enumerate([case.prompt, *case.follow_up_turns], start=1):
                    if turn > 1 and not result.codex_thread_id:
                        result.error_message = "Codex did not report a thread ID for follow-up"
                        return

                    async def on_event(event: dict[str, Any]) -> None:
                        item_type, preview = _codex_event_preview(event)
                        await self.event_bus.publish("benchmark.codex_event", {
                            "case_id": case.id, "turn": turn, "event": event,
                            "item_type": item_type, "preview": preview,
                        }, run_id)

                    output = await self.codex_runner.execute_turn(
                        prompt, sandbox.sandbox_dir, case.sandbox_mode, codex_model=codex_model,
                        thread_id=result.codex_thread_id, cancel_event=cancel_event,
                        timeout_sec=max(0, case.timeout_sec - (perf_counter() - started)), on_event=on_event,
                        **options,
                    )
                    result.codex_thread_id = output.thread_id or result.codex_thread_id
                    result.input_tokens += output.input_tokens
                    result.cached_input_tokens += output.cached_input_tokens
                    result.output_tokens += output.output_tokens
                    result.reasoning_events_count += output.reasoning_events_count
                    result.agent_message_preview = output.agent_message[:400]
                    if output.cancelled:
                        result.status = "cancelled"
                        return
                    if output.timed_out:
                        result.status = "timeout"
                        result.error_message = "Codex turn timed out"
                        return
                    if output.exit_code != 0 or output.failed:
                        result.error_message = output.stderr.strip()[-1000:] or "Codex turn failed"
                        return

                assert output is not None
                ctx = ValidationContext(
                    sandbox.sandbox_dir, sandbox.initial_hashes, output.agent_message, output.raw_stdout,
                )
                result.score, passed, result.validator_results = await evaluate_case_validators(case.validators, ctx)
                result.status = "passed" if passed else "failed"

        task = asyncio.create_task(run())
        cancel = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
        try:
            done, _ = await asyncio.wait(
                {task, cancel} if cancel is not None else {task},
                timeout=case.timeout_sec, return_when=asyncio.FIRST_COMPLETED,
            )
            if task in done:
                await task
            elif cancel is not None and cancel in done:
                result.status = "cancelled"
            else:
                result.status = "timeout"
                result.error_message = "Benchmark case timed out"
        except Exception as exc:
            result.status = "error"
            result.error_message = str(exc) or type(exc).__name__
        finally:
            for pending in (task, cancel):
                if pending is not None and not pending.done():
                    pending.cancel()
            await asyncio.gather(*(entry for entry in (task, cancel) if entry), return_exceptions=True)
            result.duration_ms = (perf_counter() - started) * 1000
        return result

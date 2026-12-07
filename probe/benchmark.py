from __future__ import annotations

import asyncio
import inspect
import re
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any

from core.events import EventBus
from core.profiles import infer_effort_from_slug
from core.models import BenchmarkCase, BenchmarkReport, BenchmarkSuite, CaseResult, VisionCaptchaValidatorSpec
from probe.captcha_gen import write_captcha_png
from probe.case_generator import CaseTemplateEngine, resolve_seed
from probe.codex_runner import (
    CodexTurnOutput, SandboxContext, _error_text, _step_update_errors,
    case_path_parts, file_sha256, safe_resolve_under_sandbox,
)
from probe.llm_judge import LLMJudgeEvaluator
from probe.runners.base import BaseAgentRunner, redact_secrets
from probe.suite_loader import SuiteLoader
from probe.validators import ValidationContext, evaluate_case_validators

_MAX_PER_TURN_SEC = 600.0
_MAX_LLM_BUDGET_SEC = 900.0


def _effective_case_budgets(
    case: BenchmarkCase, reasoning_effort: str | None, timeout_multiplier: float,
) -> tuple[float, float, float]:
    """Return the per-turn, combined model, and local validation budgets in seconds."""
    base = float(case.timeout_sec)
    efforts = {"low": 1.0, "minimal": 1.0, "none": 1.0, "high": 1.6, "xhigh": 2.0, "max": 2.0, "ultra": 2.0}
    factor = efforts.get((reasoning_effort or "").lower(), 1.25) if base >= 10 else 1.0
    per_turn = min(_MAX_PER_TURN_SEC, base * factor * timeout_multiplier)
    llm_budget = min(_MAX_LLM_BUDGET_SEC, per_turn * (1.0 + 0.75 * len(case.follow_up_turns)))
    return per_turn, llm_budget, 45.0 if base >= 10 else max(5.0, base)


def _automatic_idle_timeout(per_turn: float, reasoning_effort: str | None) -> float | None:
    if per_turn < 60:
        return None
    if (reasoning_effort or "").lower() in {"high", "xhigh", "max", "ultra"}:
        return min(105.0, per_turn * 0.65)
    return min(75.0, per_turn * 0.6)


async def _wait_or_cancel(seconds: float, cancel_event: asyncio.Event | None) -> bool:
    if cancel_event is None:
        if seconds > 0:
            await asyncio.sleep(seconds)
        return False
    if cancel_event.is_set() or seconds <= 0:
        return cancel_event.is_set()
    try:
        await asyncio.wait_for(cancel_event.wait(), timeout=seconds)
    except TimeoutError:
        return cancel_event.is_set()
    return True


def _codex_event_preview(event: dict[str, Any]) -> tuple[str, str]:
    event_type = event.get("type")
    if not isinstance(event_type, str):
        event_type = "unknown"
    item = event.get("item")
    item = item if isinstance(item, dict) else {}
    item_type = item.get("type")
    if not isinstance(item_type, str) or not item_type:
        item_type = event_type
    nested = event.get(event_type)
    nested = nested if isinstance(nested, dict) else {}
    if event_type == "step_update":
        if error := next(_step_update_errors(nested), ""):
            return "error", error[:200]
        for delta in (nested.get("text_delta"), nested.get("delta")):
            if isinstance(delta, dict):
                delta = delta.get("text")
            if isinstance(delta, str) and (text := delta.strip()):
                return "text_delta", text[:200]
        state = nested.get("state")
        state = state.strip() if isinstance(state, str) else ""
        tool_name = nested.get("tool_name")
        if isinstance(tool_name, str) and (tool := tool_name.strip()):
            tool_info = nested.get("tool_info")
            parameters = tool_info.get("parameters") if isinstance(tool_info, dict) else None
            target = ""
            if isinstance(parameters, dict):
                path = parameters.get("Path")
                command = parameters.get("CommandLine")
                if isinstance(path, str) and path.strip():
                    target = Path(path.strip().replace("\\", "/")).name
                elif isinstance(command, str):
                    target = command.strip()
            preview = " · ".join(part for part in (tool, state, target) if part)
            return "tool", preview[:200]
        step_type = nested.get("step_type")
        if isinstance(step_type, str) and (step_type := step_type.strip()):
            usage = nested.get("usage")
            if step_type == "agent_response" and isinstance(usage, dict):
                out = usage.get("output_tokens", 0)
                think = usage.get("reasoning_tokens", usage.get("thinking_tokens", 0))
                preview = f"思考/回复完成（out {out} / think {think}）"
            else:
                preview = f"{step_type} · {state}" if state else step_type
            return step_type[:200], preview[:200]
    for value in (item.get("text"), item.get("command"), item.get("message"),
                  item.get("aggregated_output"), item.get("name"), event.get("message"),
                  event.get("content"), event.get("tool_name"), _error_text(event.get("error")),
                  _error_text(nested.get("error")), nested.get("text_delta"), nested.get("delta"),
                  nested.get("text"), nested.get("response"), nested.get("message"),
                  nested.get("content"), nested.get("result"), nested.get("status")):
        if isinstance(value, str) and (preview := value.strip()):
            return item_type, preview[:200]
    return item_type, item_type[:200]


_TRANSIENT_EOF_RE = re.compile(r"(?:^|[^a-z0-9])(?:unexpected\s+)?eof(?:$|[^a-z0-9])")


def _is_transient_transport_error(message: str | None) -> bool:
    text = " ".join((message or "").lower().split())
    if not text:
        return False
    return bool(_TRANSIENT_EOF_RE.search(text)) or any(marker in text for marker in (
        "connection reset", "connection refused", "connection aborted", "broken pipe",
        "tls handshake timeout", "i/o timeout", "context deadline exceeded",
        "remote disconnected", "server closed idle connection", "ssl_error_syscall",
        "forcibly closed by the remote host", "client connection lost", "dial tcp",
    ))


def _is_fatal_cli_error(message: str | None) -> bool:
    text = " ".join((message or "").lower().split())
    if any(marker in text for marker in (
        "not eligible", "not currently available in your location",
        "authentication required", "not logged in", "please log in", "login required",
        "invalid api key", "api key is not set", "unauthorized",
    )):
        return True
    return "eligibility check failed" in text and not _is_transient_transport_error(text)


def _redact_captcha_codes(value: Any, pattern: re.Pattern[str]) -> Any:
    if isinstance(value, str):
        return pattern.sub("[redacted]", value)
    if isinstance(value, dict):
        return {_redact_captcha_codes(key, pattern): _redact_captcha_codes(item, pattern)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_captcha_codes(item, pattern) for item in value]
    return value


class BenchmarkEngine:
    def __init__(
        self, codex_runner: BaseAgentRunner, suite_loader: SuiteLoader, event_bus: EventBus,
        *, secrets: tuple[str, ...] = (), judge_evaluator: LLMJudgeEvaluator | None = None,
        timeout_multiplier: float = 1.0, max_stall_retries: int = 1, case_cooldown_sec: float = 1.5,
        idle_timeout_sec: float | None = None,
    ) -> None:
        self.codex_runner = codex_runner
        self.suite_loader = suite_loader
        self.event_bus = event_bus
        self.secrets = secrets
        self.judge_evaluator = judge_evaluator
        self.timeout_multiplier = timeout_multiplier
        self.max_stall_retries = max(0, max_stall_retries)
        self.case_cooldown_sec = case_cooldown_sec
        self.idle_timeout_sec = idle_timeout_sec
        try:
            parameters = inspect.signature(codex_runner.execute_turn).parameters.values()
            accepts_kwargs = any(param.kind == inspect.Parameter.VAR_KEYWORD for param in parameters)
            keyword_parameters = {
                param.name for param in parameters
                if param.kind in {inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD}
            }
            self._supports_idle_timeout = accepts_kwargs or "idle_timeout_sec" in keyword_parameters
            self._supports_active_grace = accepts_kwargs or "active_grace_sec" in keyword_parameters
        except (TypeError, ValueError):
            self._supports_idle_timeout = self._supports_active_grace = False

    async def run_suite(
        self, suite: BenchmarkSuite, run_id: str, codex_model: str | None = None,
        cancel_event: asyncio.Event | None = None, *, reasoning_effort: str | None = None,
        seed: int | None = None,
    ) -> BenchmarkReport:
        started = perf_counter()
        run_seed = resolve_seed(seed)
        cli = self.codex_runner.cli_info or await self.codex_runner.detect_cli()
        if not cli.available:
            await self.event_bus.log("error", "benchmark", redact_secrets(
                cli.error or f"{self.codex_runner.display_name} unavailable", self.secrets,
            ), run_id)
            return BenchmarkReport(
                suite_id=suite.id, suite_name=suite.name, tier=suite.tier, codex_model=codex_model,
                codex_version=cli.version, total_duration_ms=(perf_counter() - started) * 1000,
                reasoning_effort=reasoning_effort,
                agent_id=self.codex_runner.agent_id,
                seed=run_seed,
            )

        results: list[CaseResult] = []
        weights: list[float] = []
        total = len(suite.cases)
        for index, case in enumerate(suite.cases, start=1):
            if cancel_event is not None and cancel_event.is_set():
                break
            if case.generator is not None:
                case, _ = CaseTemplateEngine.materialize_case(case, run_seed)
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
            if (index < total and result.status == "error" and result.input_tokens == result.output_tokens == 0
                    and _is_fatal_cli_error(result.error_message)):
                summary = redact_secrets(result.error_message, self.secrets)[:300]
                await self.event_bus.log(
                    "error", "benchmark", f"检测到账号/地区/认证错误，已中止剩余 {total - index} 题：{summary}", run_id,
                )
                break
            if (index < total and result.duration_ms >= 2000 and self.case_cooldown_sec > 0
                    and (cancel_event is None or not cancel_event.is_set())):
                if await _wait_or_cancel(self.case_cooldown_sec, cancel_event):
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
            reasoning_effort=reasoning_effort,
            total_reasoning_tokens=sum(result.reasoning_tokens for result in results),
            median_reasoning_duration_ms=median(result.reasoning_duration_ms for result in results)
            if results else 0.0,
            agent_id=self.codex_runner.agent_id,
            seed=run_seed,
        )

    async def _run_case(
        self, case: BenchmarkCase, run_id: str, codex_model: str | None,
        cancel_event: asyncio.Event | None, reasoning_effort: str | None = None,
    ) -> CaseResult:
        result = CaseResult(case_id=case.id, title=case.title, category=case.category, status="error", turns_count=0)
        started = perf_counter()
        budget_effort = reasoning_effort or infer_effort_from_slug(codex_model)
        per_turn, llm_budget, validation_grace = _effective_case_budgets(
            case, budget_effort, self.timeout_multiplier,
        )
        total_turns = 1 + len(case.follow_up_turns)
        turn, turn_budget = 1, per_turn
        validating = False
        options = {"reasoning_effort": reasoning_effort} if reasoning_effort else {}
        idle_timeout = self.idle_timeout_sec
        if idle_timeout is None:
            idle_timeout = _automatic_idle_timeout(per_turn, budget_effort)
        if self._supports_idle_timeout and idle_timeout is not None and idle_timeout > 0:
            options["idle_timeout_sec"] = idle_timeout
        active_grace = 0.0
        if self._supports_active_grace and per_turn >= 60.0:
            active_grace = min(120.0, per_turn * 0.5)
            options["active_grace_sec"] = active_grace
        retry_limit = self.max_stall_retries if case.timeout_sec >= 30 or self.idle_timeout_sec is not None else 0
        retry_backoff = 3.0 if self.idle_timeout_sec is None else min(3.0, max(0.0, self.idle_timeout_sec))
        secret_pattern: re.Pattern[str] | None = None

        def redact(value: Any) -> Any:
            value = redact_secrets(value, self.secrets)
            return _redact_captcha_codes(value, secret_pattern) if secret_pattern is not None else value

        async def mark_model_timeout(output: CodexTurnOutput | None = None) -> None:
            result.status = "timeout"
            if output is not None and output.stalled:
                message = f"第 {turn}/{total_turns} 轮长时间无响应假死（静默超时，可能为上游限流重试或代理断流）"
            elif turn_budget >= _MAX_PER_TURN_SEC - 0.5:
                message = (f"第 {turn}/{total_turns} 轮模型响应超时（已达单轮硬上限 {round(turn_budget, 1):g}s，"
                           "模型思考过长或上游断流，建议更换更快模型、调低推理强度或检查代理）")
            elif turn_budget > 0:
                message = (f"第 {turn}/{total_turns} 轮模型响应超时"
                           f"（上限 {round(turn_budget, 1):g}s，可在偏好设置调大超时倍率）")
            else:
                message = f"第 {turn}/{total_turns} 轮未开始，模型总预算已用尽（{llm_budget:g}s）"
            stderr = " ".join(redact(output.stderr).split())[-240:] if output is not None else ""
            result.error_message = f"{message} · stderr: {stderr}" if stderr else message
            if stderr:
                await self.event_bus.log("warn", "benchmark", result.error_message, run_id)

        async def run_attempt(attempt: int) -> bool:
            nonlocal secret_pattern, turn, turn_budget, validating
            secret_pattern = None
            turn, turn_budget = 1, per_turn
            sandbox = SandboxContext(case.fixtures)
            await sandbox.__aenter__()
            try:
                image_paths: list[Path] = []
                dynamic_secrets: dict[str, str] = {}
                for spec in case.validators:
                    if isinstance(spec, VisionCaptchaValidatorSpec):
                        config = spec.config
                        case_path_parts(config.image_path)
                        path = safe_resolve_under_sandbox(sandbox.sandbox_dir, config.image_path)
                        path.parent.mkdir(parents=True, exist_ok=True)
                        dynamic_secrets[spec.id] = write_captcha_png(path, config.length, config.noise_lines)
                        relative_path = path.relative_to(sandbox.sandbox_dir.resolve()).as_posix()
                        sandbox.initial_hashes[relative_path] = file_sha256(path)
                        image_paths.append(path)
                if dynamic_secrets:
                    secret_pattern = re.compile("|".join(map(re.escape, dynamic_secrets.values())), re.IGNORECASE)
                sandbox_mode = "read-only" if image_paths else case.sandbox_mode

                output: CodexTurnOutput | None = None
                llm_deadline = perf_counter() + llm_budget
                for turn, prompt in enumerate([case.prompt, *case.follow_up_turns], start=1):
                    if turn > 1 and not result.codex_thread_id:
                        result.error_message = "Codex did not report a thread ID for follow-up"
                        return False
                    turn_started = perf_counter()
                    turn_budget = min(per_turn, llm_deadline - turn_started)
                    if turn_budget <= 0:
                        await mark_model_timeout()
                        return False

                    event_error = ""

                    async def on_event(event: dict[str, Any]) -> None:
                        nonlocal event_error
                        event = redact(event)
                        item_type, preview = _codex_event_preview(event)
                        kind = event.get("type")
                        if kind in ("result", "error"):
                            nested = event.get(kind)
                            event_error = (
                                _error_text(event.get("error"))
                                or (_error_text(nested.get("error")) if isinstance(nested, dict) else "")
                                or event_error
                            )
                        await self.event_bus.publish("benchmark.codex_event", {
                            "case_id": case.id, "turn": turn, "event": event,
                            "item_type": item_type, "preview": preview, "agent_id": self.codex_runner.agent_id,
                        }, run_id)

                    turn_options = {**options, "image_paths": image_paths} if turn == 1 and image_paths else options
                    result.turns_count += 1
                    try:
                        output = await self.codex_runner.execute_turn(
                            prompt, sandbox.sandbox_dir, sandbox_mode, codex_model=codex_model,
                            thread_id=result.codex_thread_id, cancel_event=cancel_event,
                            timeout_sec=turn_budget, on_event=on_event, **turn_options,
                        )
                    except TimeoutError:
                        await mark_model_timeout()
                        return False
                    if active_grace and output.saw_stream_activity:
                        # Only spent grace is exempt from the shared budget for subsequent turns.
                        overrun = perf_counter() - turn_started - turn_budget
                        llm_deadline += min(active_grace, max(0.0, overrun))
                    result.codex_thread_id = output.thread_id or result.codex_thread_id
                    if (attempt < retry_limit and turn == 1 and output.timed_out and not output.cancelled
                            and not output.saw_stream_activity and output.input_tokens == 0
                            and output.output_tokens == 0 and not output.agent_message.strip()
                            and (cancel_event is None or not cancel_event.is_set())):
                        await mark_model_timeout(output)
                        await self.event_bus.log(
                            "warn", "benchmark",
                            f"第 1 轮首包静默超时（0 Token），正在清理沙盒并执行第 {attempt + 1} 次自动重试…",
                            run_id,
                        )
                        return True
                    result.input_tokens += output.input_tokens
                    result.cached_input_tokens += output.cached_input_tokens
                    result.output_tokens += output.output_tokens
                    result.reasoning_events_count += output.reasoning_events_count
                    result.reasoning_tokens += output.reasoning_tokens
                    result.reasoning_duration_ms += output.reasoning_duration_ms
                    result.reasoning_chars += output.reasoning_chars
                    result.agent_message_preview = redact(output.agent_message)[:400]
                    if output.cancelled:
                        result.status = "cancelled"
                        return False
                    if output.timed_out:
                        await mark_model_timeout(output)
                        return False
                    if output.exit_code != 0 or output.failed:
                        error = redact(output.stderr.strip() or event_error or output.agent_message.strip())
                        if (attempt < retry_limit and turn == 1 and not output.cancelled
                                and not output.saw_stream_activity and output.input_tokens == 0
                                and output.output_tokens == 0 and not output.agent_message.strip()
                                and _is_transient_transport_error(error)
                                and (cancel_event is None or not cancel_event.is_set())):
                            result.error_message = error[-1000:] or "Codex turn failed"
                            summary = " ".join(error.split())[-240:]
                            await self.event_bus.log(
                                "warn", "benchmark",
                                f"第 1 轮启动阶段网络瞬断（0 Token），正在清理沙盒并执行第 {attempt + 1} 次自动重试：{summary}",
                                run_id,
                            )
                            return True
                        result.error_message = error[-1000:] or "Codex turn failed"
                        return False

                assert output is not None
                validating = True
                ctx = ValidationContext(
                    sandbox.sandbox_dir, sandbox.initial_hashes, output.agent_message, output.raw_stdout,
                    dynamic_secrets=dynamic_secrets,
                    judge_evaluator=self.judge_evaluator, judge_deadline=perf_counter() + validation_grace,
                )
                result.score, passed, result.validator_results = await evaluate_case_validators(case.validators, ctx)
                for validation in result.validator_results:
                    if validation.validator_type == "llm_judge" and validation.details.get("skipped"):
                        await self.event_bus.log("warn", "judge", redact(validation.summary), run_id)
                if secret_pattern is not None or self.secrets:
                    for validation in result.validator_results:
                        validation.summary = redact(validation.summary)
                        validation.details = redact(validation.details)
                result.status = "passed" if passed else "failed"
                return False
            finally:
                try:
                    await sandbox.__aexit__(None, None, None)
                except OSError as exc:
                    await self.event_bus.log(
                        "warn", "benchmark",
                        f"用例 {case.id} 临时沙盒清理失败（不影响已完成的判分结果）：{redact(str(exc))}",
                        run_id,
                    )

        async def run() -> None:
            for attempt in range(retry_limit + 1):
                if not await run_attempt(attempt):
                    return
                if result.codex_thread_id is not None:
                    self.codex_runner.close_session(result.codex_thread_id)
                    result.codex_thread_id = None
                if await _wait_or_cancel(retry_backoff, cancel_event):
                    result.status, result.error_message = "cancelled", None
                    return
                result.status, result.error_message, result.turns_count = "error", None, 0

        task = asyncio.create_task(run())
        cancel = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
        try:
            done, _ = await asyncio.wait(
                {task, cancel} if cancel is not None else {task},
                timeout=llm_budget + active_grace * total_turns + validation_grace
                + retry_limit * (per_turn + retry_backoff),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if task in done:
                await task
            elif cancel is not None and cancel in done:
                result.status = "cancelled"
                result.error_message = None
            elif validating:
                result.status = "error"
                result.error_message = "模型已完成回答，本地判分超过整题安全时限"
            elif result.status != "timeout":
                await mark_model_timeout()
        except Exception as exc:
            result.status = "error"
            result.error_message = redact(str(exc) or type(exc).__name__)
        finally:
            for pending in (task, cancel):
                if pending is not None and not pending.done():
                    pending.cancel()
            await asyncio.gather(*(entry for entry in (task, cancel) if entry), return_exceptions=True)
            result.duration_ms = (perf_counter() - started) * 1000
            result.reasoning_density = result.reasoning_events_count / max(1, result.turns_count)
            if result.turns_count and result.duration_ms > 0:
                result.tokens_per_sec = (result.input_tokens + result.output_tokens) * 1000 / result.duration_ms
            if result.codex_thread_id is not None:
                self.codex_runner.close_session(result.codex_thread_id)
            result.codex_thread_id = redact(result.codex_thread_id)
        return result

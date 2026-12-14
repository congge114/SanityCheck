from __future__ import annotations

from math import isfinite
from statistics import mean, median
from typing import Any, Literal

from core.models import (
    AppliedModelStandard, AstValidatorSpec, AttributionCode, BaselineComparison, BenchmarkReport,
    BenchmarkSuite, CodexAuthCacheStatus, DimensionScore, EffortGradientReport, FormatValidatorSpec, GatewayStatus,
    NetworkProbeReport, RoutingConsistencyStatus, SanityScoreResult, SnifferMetricEvent, TokenizerFingerprintReport,
    UnitTestValidatorSpec,
    apply_required_cap, weighted_validator_score,
)
from core.profiles import MODEL_PROFILES, ModelProfileSpec
from probe.network import compute_ip_composite_score

_WEIGHTS = {
    "lite": (0.50, 0.35, 0.15),
    "standard": (0.60, 0.25, 0.15),
    "deep": (0.68, 0.20, 0.12),
    "frontier": (0.72, 0.18, 0.10),
    "ultra": (0.74, 0.16, 0.10),
    "vendor": (0.72, 0.18, 0.10),
    "custom": (0.60, 0.25, 0.15),
}
_GATEWAY_CAP = {GatewayStatus.GEO_RESTRICTED, GatewayStatus.UNREACHABLE}
_GATEWAY_BLOCKED = _GATEWAY_CAP | {GatewayStatus.CF_CHALLENGED}
_NETWORK_BLOCKERS = {
    AttributionCode.PROXY_MISCONFIGURED, AttributionCode.GATEWAY_THROTTLED_OR_BLOCKED,
    AttributionCode.SPLIT_ROUTING_HIGH_RISK,
}
_GRADIENT_ADVICE = "核对 CLI/API 实际接收的推理强度与代理转发设置，再用同一模型、节点和种子复测。"
_REASONING_CATEGORIES = {"reasoning", "algorithm", "debugging", "multi_turn"}
_TRIVIAL_BYPASS_EXEMPT_IDS = {"warehouse-balance", "lite-order-total", "state-aliasing-micro"}
_BYPASS_EXCLUDED_STATUSES = {"error", "cancelled", "timeout"}
_GRADE_THRESHOLDS: tuple[tuple[float, Literal["S", "A", "B", "C", "D"]], ...] = (
    (90, "S"), (80, "A"), (65, "B"), (50, "C"), (0, "D"),
)
_AGENT_DISPLAY_NAMES: dict[str, str] = {
    "codex": "Codex",
    "claude_code": "Claude Code",
    "gemini_cli": "Gemini / AGY",
    "deepseek_harness": "DeepSeek Harness",
    "openai_api": "API 模型",
}
_LOW_REASONING_EFFORTS = {"low", "minimal", "none"}


def _agent_display_name(benchmark: BenchmarkReport | None, network: NetworkProbeReport | None) -> str:
    agent_id = benchmark.agent_id if benchmark is not None else (
        network.target_agent if network is not None else "codex"
    )
    return _AGENT_DISPLAY_NAMES.get(agent_id, "模型")


def _effort_ratio(low: float, high: float) -> float | None:
    # Avoid infinite ratios when only the high run reports activity.
    return high / (low or 1.0) if low or high else None


def evaluate_effort_gradient(
    low_report: BenchmarkReport, high_report: BenchmarkReport, seed: int,
    standard: AppliedModelStandard | None = None,
) -> EffortGradientReport:
    low, high = low_report.weighted_score, high_report.weighted_score
    gain = round(high - low, 1)
    low_tokens, high_tokens = low_report.total_reasoning_tokens, high_report.total_reasoning_tokens
    low_duration = low_report.median_reasoning_duration_ms
    high_duration = high_report.median_reasoning_duration_ms
    token_ratio = _effort_ratio(low_tokens, high_tokens)
    duration_ratio = _effort_ratio(low_duration, high_duration)
    total_ratio = high_report.total_duration_ms / max(low_report.total_duration_ms, 1.0)

    mode = standard.reasoning_telemetry_mode if standard else "tokens_and_duration"
    passing, full = (standard.correctness_pass, standard.correctness_full) if standard else (80.0, 90.0)
    inverted_telemetry = False
    flat_telemetry = False
    if mode == "tokens_and_duration":
        inverted_telemetry = any(
            ratio is not None and ratio < 0.85 for ratio in (token_ratio if low_tokens else None,
                                                             duration_ratio if low_duration else None)
        )
        flat_telemetry = high_tokens == 0 or (
            token_ratio is not None and duration_ratio is not None and token_ratio < 1.25 and duration_ratio < 1.25
        )
    elif mode == "duration_or_density":
        comparison = duration_ratio if low_duration else total_ratio if low_report.total_duration_ms else None
        inverted_telemetry = comparison is not None and comparison < 0.85
        flat_telemetry = low_report.total_duration_ms > 0 and total_ratio < 1.15

    status: Literal["healthy", "flat_warning", "inverted", "inconclusive"]
    if low >= 92 and high >= 92 and not inverted_telemetry:
        status = "inconclusive"
        detail = "低强度已接近题库天花板，建议用 frontier 或 ultra 档位复测。"
    elif gain <= -8.0 or (high < passing and inverted_telemetry):
        status = "inverted"
        detail = "高强度得分或思考投入低于低强度。"
    elif high < full and gain < 3.0 and flat_telemetry:
        status = "flat_warning"
        detail = "高强度未达满血线，得分与思考投入未随强度明显提升。"
    else:
        status = "healthy"
        detail = "本次对照未触发梯度异常阈值。"
    return EffortGradientReport(
        low_effort=low_report.reasoning_effort or "low", high_effort=high_report.reasoning_effort or "high",
        seed=seed, low_score=low, high_score=high, score_gain=gain,
        low_reasoning_tokens=low_tokens, high_reasoning_tokens=high_tokens, reasoning_token_ratio=token_ratio,
        low_reasoning_duration_ms=low_duration, high_reasoning_duration_ms=high_duration,
        reasoning_duration_ratio=duration_ratio, low_total_duration_ms=low_report.total_duration_ms,
        high_total_duration_ms=high_report.total_duration_ms, gradient_status=status,
        summary=f"同种子低强度 {low:g} 分，高强度 {high:g} 分（{gain:+.1f}）。{detail}",
    )


class SanityScorer:
    @staticmethod
    def summarize_baseline(samples: list[dict[str, float]]) -> BaselineComparison:
        valid = []
        for sample in samples:
            duration, score = sample.get("median_case_duration_ms"), sample.get("bench_score")
            if (duration is not None and isfinite(duration) and duration > 0
                    and score is not None and isfinite(score) and 0 <= score <= 100):
                valid.append((duration, score))
        reasoning = _reasoning_samples(samples)
        return BaselineComparison(
            sample_count=len(valid),
            baseline_median_duration_ms=median(duration for duration, _ in valid) if valid else None,
            baseline_median_score=median(score for _, score in valid) if valid else None,
            baseline_median_reasoning_ms=median(reasoning) if reasoning else None,
        )

    @staticmethod
    def score(
        suite: BenchmarkSuite | None = None,
        network_report: NetworkProbeReport | None = None,
        benchmark_report: BenchmarkReport | None = None,
        baseline_samples: list[dict[str, float]] | None = None,
        sniffer_events: list[SnifferMetricEvent] | None = None,
        recent_runs: list[dict[str, Any]] | None = None,
        auth_cache: CodexAuthCacheStatus | None = None,
        profile: ModelProfileSpec | None = None,
        self_judge_warning: bool = False,
        standard: AppliedModelStandard | None = None,
        effort_gradient: EffortGradientReport | None = None,
        tokenizer_report: TokenizerFingerprintReport | None = None,
    ) -> SanityScoreResult:
        profile = profile or MODEL_PROFILES["balanced_coding"]
        applied = standard or AppliedModelStandard(
            source="profile", vendor_family="generic", label=profile.name, matched_pattern="*", matched_effort="*",
            correctness_pass=profile.bench_pass_threshold, correctness_full=min(100, profile.bench_pass_threshold + 10),
            discipline_pass=85, craft_pass=75, reasoning_telemetry_mode="tokens_and_duration",
            min_reasoning_tokens=0, min_reasoning_duration_ms=0, fast_downgrade_ratio=profile.fast_downgrade_ratio,
            slow_ratio_threshold=profile.slow_ratio_threshold,
        )
        tier = suite.tier if suite is not None else (
            benchmark_report.tier if benchmark_report is not None else "standard"
        )
        messages: list[str] = []
        if network_report is None:
            ip = 75.0
            source_confidence = 0.75
            gateway = None
            messages.append("缺少网络探针结果，IP 子分按 75 分估算。可运行网络探针补齐测量。")
        else:
            ippure = network_report.ippure
            gateway = network_report.scoring_gateway.status
            ip = compute_ip_composite_score(
                ippure, network_report.dual_channel, network_report.api_gateway,
                network_report.domain_routing, network_report.vendor_gateway,
            )
            source_confidence = ippure.source_confidence

        flags = {flag for event in sniffer_events or () for flag in event.anomaly_flags}
        penalty = min(20, 15 * ("MODEL_MISMATCH" in flags) + 10 * ("ZERO_REASONING_ANOMALY" in flags))
        reasoning_penalty = 0.0
        deterministic_score, judge_score = _review_scores(benchmark_report, suite)
        divergence = None
        if (deterministic_score is not None and judge_score is not None
                and abs(deterministic_score - judge_score) >= profile.judge_divergence_threshold):
            divergence = "确定性单测与模型裁判分歧较大，建议展开单题证据人工复核"
        if benchmark_report is None:
            bench, objective, latency, baseline = 0.0, 0.0, 0.0, BaselineComparison()
            raw, cap = ip - penalty, None
            if tokenizer_report is None:
                messages.append(f"本次只评估网络。运行一套题库即可测量 {_agent_display_name(benchmark_report, network_report)} 算力。")
            elif tokenizer_report.aborted_benchmark:
                messages.append("已按本次诊断设置中止后续题库。")
            else:
                messages.append("本次未运行题库，分数基于 IP 子分与嗅探扣分。")
        else:
            bench = benchmark_report.weighted_score
            objective = deterministic_score if judge_score is not None and deterministic_score is not None else bench
            samples = baseline_samples or []
            latency, baseline = _benchmark_latency(benchmark_report, samples, profile, objective)
            wb, wi, wl = _WEIGHTS[tier]
            raw = wb * bench + wi * ip + wl * latency - penalty
            cap = (55.0, f"BENCHMARK_BELOW_{profile.severe_cap_threshold}") if objective < profile.severe_cap_threshold else (
                (72.0, f"BENCHMARK_BELOW_{profile.moderate_cap_threshold}") if objective < profile.moderate_cap_threshold else None
            )
            reasoning_median = baseline.baseline_median_reasoning_ms
            threshold = 0.35 * reasoning_median if reasoning_median is not None and (
                len(_reasoning_samples(samples)) >= 3
            ) else 800.0
            if applied.reasoning_telemetry_mode == "tokens_and_duration":
                baseline.reasoning_bypass_warning = _check_reasoning_bypass(benchmark_report, threshold)
            else:
                benchmark_report.reasoning_bypass_cases = []
                for case in benchmark_report.case_results:
                    case.reasoning_bypass_warning = False
            if baseline.reasoning_bypass_warning:
                if objective < applied.correctness_pass:
                    reasoning_penalty = 12.0
                    raw -= reasoning_penalty
                    if cap is None or cap[0] > 78.0:
                        cap = (78.0, "REASONING_BYPASS_WARNING")
                    messages.append("高推理强度下缺少有效思考遥测，且本次正确率未达标。请核对推理强度并复测。")
                else:
                    messages.append("高推理强度下未采集到有效思考遥测，但本次正确率已达标；"
                                    "可能为 CLI 未回传思考明细，建议开启双强度梯度校验确认。")
        gradient_alert = effort_gradient if effort_gradient and effort_gradient.gradient_status in {
            "flat_warning", "inverted",
        } else None
        if gradient_alert is not None:
            reasoning_penalty += 10.0
            raw -= 10.0
            if cap is None or cap[0] > 76.0:
                cap = (76.0, "EFFORT_GRADIENT_FLAT")
        elif effort_gradient is not None and effort_gradient.gradient_status == "inconclusive":
            messages.append(effort_gradient.summary)
        if gateway in _GATEWAY_CAP and (benchmark_report is not None or tokenizer_report is None):
            cap = (45.0, "API_GATEWAY_BLOCKED")
        tokenizer_alert = tokenizer_report if tokenizer_report and tokenizer_report.status in {
            "mismatch", "spoofed_usage",
        } else None
        if tokenizer_alert is not None:
            cap = (20.0, "TOKENIZER_USAGE_SPOOFED") if tokenizer_alert.status == "spoofed_usage" else (
                35.0, "TOKENIZER_FAMILY_MISMATCH"
            )
        if cap is not None:
            raw = min(raw, cap[0])
        score = round(max(0.0, min(raw, 100.0)), 1)
        grade = next(label for minimum, label in _GRADE_THRESHOLDS if score >= minimum)
        dimensions = _dimensions(
            benchmark_report, suite, applied, baseline, objective,
        ) if benchmark_report else []
        if gradient_alert is not None:
            for dimension in dimensions:
                if dimension.key == "reasoning_depth":
                    if dimension.score is not None:
                        dimension.score = min(dimension.score, dimension.pass_target - 1.0)
                    dimension.status = "degraded"
                    dimension.evidence = f"{dimension.evidence} {gradient_alert.summary}"
        if score >= applied.correctness_pass:
            for dimension in dimensions:
                if dimension.key in {"discipline", "reasoning_depth"} and dimension.status == "degraded":
                    actual = f"实测 {dimension.score:g} 分，低于" if dimension.score is not None else "未达到"
                    messages.append(
                        f"{dimension.label}{actual}「{applied.label}」的"
                        f" {dimension.pass_target:g} 分达标线。{dimension.evidence}"
                    )

        case_results = benchmark_report.case_results if benchmark_report is not None else []
        timeout_cases = sum(case.status == "timeout" for case in case_results)
        error_cases = sum(case.status == "error" for case in case_results)
        zero_token_timeouts = sum(
            case.status == "timeout" and case.input_tokens == case.output_tokens == 0 for case in case_results
        )
        all_zero_token_timeout = bool(timeout_cases) and zero_token_timeouts == timeout_cases
        weights = {case.id: max(0.0, case.weight) for case in suite.cases} if suite else {}
        completed = [(case.score, weights.get(case.case_id, 1.0))
                     for case in case_results if case.status in {"passed", "failed"}]
        completed_weight = sum(weight for _, weight in completed)
        completed_score = sum(score * weight for score, weight in completed) / completed_weight if completed_weight else None
        runtime_driven_drop = (
            bool(timeout_cases or error_cases) and objective < profile.bench_pass_threshold
            and (completed_score is None or completed_score >= profile.bench_pass_threshold)
        )
        last_run = recent_runs[0] if recent_runs else {}
        last_bench = last_run.get("bench_score")
        session_risk = (
            auth_cache is not None and auth_cache.has_auth_cache
            and network_report is not None and network_report.ippure.fraud_score <= 25 and ip >= 75
            and benchmark_report is not None and objective < profile.bench_pass_threshold
            and type(last_bench) in {int, float} and 0 <= last_bench < profile.bench_pass_threshold
            and not runtime_driven_drop
            and not last_run.get("timeout_cases", 0) and not last_run.get("error_cases", 0)
        )
        code, title, detail, action = _attribute(
            network_report, benchmark_report, ip, baseline, session_risk, objective, profile.bench_pass_threshold,
            timeout_cases if runtime_driven_drop else 0, completed_score,
            all_zero_token_timeout=all_zero_token_timeout,
            error_cases=error_cases if runtime_driven_drop else 0,
        )
        if gradient_alert is not None:
            if (gateway in {None, GatewayStatus.CLEAN} and ip >= 75
                    and code not in _NETWORK_BLOCKERS and code != AttributionCode.CODEX_RUNTIME_ERROR):
                code = AttributionCode.EFFORT_GRADIENT_FLAT
                title = "推理强度梯度异常，疑似设置未生效"
                detail = gradient_alert.summary
                action = _GRADIENT_ADVICE
            else:
                messages.extend((gradient_alert.summary, _GRADIENT_ADVICE))
        if tokenizer_alert is not None:
            code = AttributionCode.TOKENIZER_FAMILY_MISMATCH
            title = "疑似伪造 Token 用量" if tokenizer_alert.status == "spoofed_usage" else "Tokenizer 家族不匹配"
            detail = tokenizer_alert.summary or (
                f"声明家族为 {tokenizer_alert.expected_family_label}，实测为 {tokenizer_alert.detected_family_label}。"
            )
            action = "核对模型 ID 和代理的实际转发目标，使用可信端点复测词表指纹。"
        messages.insert(0, action)
        if benchmark_report is not None:
            effort = (benchmark_report.reasoning_effort or "").strip().lower()
            if effort in _LOW_REASONING_EFFORTS:
                messages.append(
                    f"当前思考等级（推理强度）为 {effort}，思考等级过低容易导致分差失真或误判降智，"
                    "建议将推理强度设为高（high）及以上后复测。"
                )
            elif not effort and objective < applied.correctness_full:
                messages.append(
                    "本次未显式指定高思考等级，若模型默认推理强度偏低容易导致评测不准，建议在侧边栏或桌宠将推理强度设为高（high）及以上。"
                )
        if tier == "lite" and benchmark_report is not None and 55 <= score <= 82:
            messages.append("建议切换 standard (~91%) 或 deep (~97%) 档位进行高置信度复测")
        suite_confidence = suite.metadata.detection_confidence if suite is not None else 1.0
        return SanityScoreResult(
            sanity_score=score, grade=grade, confidence=round(suite_confidence * source_confidence, 2),
            benchmark_component=bench, ip_component=ip, latency_component=latency, sniffer_penalty=penalty,
            reasoning_penalty=reasoning_penalty,
            cap_applied=cap[1] if cap is not None else None, attribution_code=code, attribution_title=title,
            attribution_detail=detail, recommendations=messages, baseline=baseline,
            session_poisoning_suspected=code is AttributionCode.SESSION_POISONING_SUSPECTED,
            profile_id=profile.id, profile_name=profile.name, deterministic_score=deterministic_score,
            judge_score=judge_score, judge_divergence_warning=divergence, self_judge_warning=self_judge_warning,
            dimensions=dimensions, applied_standard=applied if benchmark_report else standard,
            effort_gradient=effort_gradient,
            tokenizer_report=tokenizer_report,
        )


def _dimension(
    key: Literal["correctness", "reasoning_depth", "discipline", "craft"],
    label: str, score: float | None, passing: float, full: float, evidence: str,
) -> DimensionScore:
    score = round(max(0.0, min(score, 100.0)), 1) if score is not None else None
    status = "na" if score is None else "full" if score >= full else "pass" if score >= passing else "degraded"
    return DimensionScore(key=key, label=label, score=score, pass_target=passing, full_target=full,
                          status=status, evidence=evidence)


def _dimensions(
    report: BenchmarkReport, suite: BenchmarkSuite | None, standard: AppliedModelStandard,
    baseline: BaselineComparison, objective: float,
) -> list[DimensionScore]:
    cases = {case.id: case for case in suite.cases} if suite else {}
    accuracy: list[tuple[float, float]] = []
    discipline: list[tuple[float, float]] = []
    craft: list[tuple[float, float]] = []
    for case in report.case_results:
        definition = cases.get(case.case_id)
        specs = {spec.id: spec for spec in definition.validators} if definition else {}
        case_weight = max(0.0, definition.weight) if definition else 1.0
        if not case.validator_results and case.status in {"timeout", "error", "failed"}:
            accuracy.append((case.score, case_weight))
        if case.category == "anti_sycophancy":
            local = [item for item in case.validator_results if item.validator_type != "llm_judge"]
            local_score = weighted_validator_score(local) if local else case.score
            if local:
                local_score = apply_required_cap(local_score, local)
            discipline.append((local_score, case_weight))
        for result in case.validator_results:
            weight = max(0.0, result.weight) * case_weight
            spec = specs.get(result.validator_id)
            pure_format = isinstance(spec, FormatValidatorSpec) and (
                spec.config.forbid_markdown_fences or spec.config.exact_json or spec.config.json_schema is not None
            )
            checks_answer = isinstance(spec, FormatValidatorSpec) and (
                bool(spec.config.must_match_regex) or _schema_has_answer(spec.config.json_schema)
            )
            if result.validator_type in {"unit_test", "vision_captcha"} or (
                result.validator_type == "format_check" and (checks_answer or not pure_format)
            ):
                accuracy.append((result.score, weight))
            if result.validator_type in {"sandbox_state", "ast_check"} or pure_format:
                discipline.append((result.score, weight))
            if isinstance(spec, UnitTestValidatorSpec) and (limit := spec.config.execution_time_limit_ms):
                duration = result.details.get("duration_ms")
                if type(duration) in {int, float} and isfinite(duration) and duration >= 0:
                    craft.append((100 * max(0, 1 - duration / limit) if result.passed else 0.0, weight))
                elif not result.passed:
                    craft.append((0.0, weight))
            elif isinstance(spec, AstValidatorSpec) and (
                spec.config.max_ast_nodes is not None or spec.config.max_function_lines is not None
            ) or (result.validator_type == "llm_judge" and not result.details.get("skipped")):
                craft.append((result.score, weight))

    def aggregate(readings: list[tuple[float, float]]) -> float | None:
        total = sum(weight for _, weight in readings)
        return sum(value * weight for value, weight in readings) / total if total else None

    correctness = aggregate(accuracy)
    reasoning, evidence = _reasoning_depth(report, standard, baseline, objective)
    accuracy_evidence = ("无细分答案信号，使用确定性总分。" if correctness is None else
                         f"按题目与判分器权重汇总 {len(accuracy)} 项核心答案检查。")
    timeouts = sum(case.status == "timeout" for case in report.case_results)
    errors = sum(case.status == "error" for case in report.case_results)
    notes = [*([f"{timeouts} 题超时"] if timeouts else []), *([f"{errors} 题执行报错"] if errors else [])]
    if notes:
        accuracy_evidence += f"（含 {'、'.join(notes)}）"
    return [
        _dimension("correctness", "正确度", objective if correctness is None else correctness,
                   standard.correctness_pass, standard.correctness_full,
                   accuracy_evidence),
        _dimension("reasoning_depth", "推理深度", reasoning, 80, 95, evidence),
        _dimension("discipline", "工程纪律", aggregate(discipline), standard.discipline_pass,
                   min(100, standard.discipline_pass + 5), f"汇总 {len(discipline)} 项规则遵守信号。"),
        _dimension("craft", "代码质量", aggregate(craft), standard.craft_pass,
                   min(100, standard.craft_pass + 8), f"汇总 {len(craft)} 项耗时余量、AST 上限或裁判信号。"),
    ]


def _schema_has_answer(schema: Any) -> bool:
    if isinstance(schema, dict):
        return "const" in schema or (isinstance(schema.get("enum"), list) and len(schema["enum"]) == 1) or any(
            _schema_has_answer(value) for value in schema.values()
        )
    return isinstance(schema, list) and any(_schema_has_answer(value) for value in schema)


def _reasoning_depth(
    report: BenchmarkReport, standard: AppliedModelStandard, baseline: BaselineComparison, objective: float,
) -> tuple[float | None, str]:
    mode = standard.reasoning_telemetry_mode
    if mode == "none":
        return None, "当前轻量标准不要求深度思考遥测"
    if mode == "tokens_and_duration" and baseline.reasoning_bypass_warning:
        if objective >= standard.correctness_pass:
            return None, "高强度下未采集到思考遥测（可能为 CLI 未回传），但正确率已达标，暂不计为降级。"
        return 0.0, "思考 Token、内容和耗时触发疑似跳过思考告警。"
    if mode == "tokens_and_duration" and objective >= standard.correctness_pass:
        has_telemetry = (
            report.total_reasoning_tokens > 0 or report.median_reasoning_duration_ms > 0
            or any(
                case.reasoning_tokens > 0 or case.reasoning_duration_ms > 0
                or case.reasoning_chars > 0 or case.reasoning_events_count > 0
                for case in report.case_results
            )
        )
        if not has_telemetry:
            return None, "未采集到思考遥测（可能为 CLI 未回传），但本次正确率已达标，暂不计为降级。"

    cases = [case for case in report.case_results if case.status in {"passed", "failed"}]
    allow_aggregate = True
    if mode == "tokens_and_duration":
        reasoning_cases = [case for case in cases if case.category in _REASONING_CATEGORIES
                           and case.case_id not in _TRIVIAL_BYPASS_EXEMPT_IDS]
        cases = reasoning_cases or cases
        allow_aggregate = len(cases) == len(report.case_results)
    if mode == "duration_or_density":
        durations = [case.reasoning_duration_ms for case in cases if case.reasoning_duration_ms > 0]
        duration = report.median_reasoning_duration_ms or (median(durations) if durations else 0)
    else:
        durations = [case.reasoning_duration_ms for case in cases if case.reasoning_duration_ms > 0]
        duration = median(durations) if durations else (report.median_reasoning_duration_ms if allow_aggregate else 0)
    target_ms = standard.min_reasoning_duration_ms
    if mode == "duration_or_density":
        historical_ms = baseline.baseline_median_reasoning_ms if baseline.sample_count >= 3 else None
        target_ms = max(target_ms, 0.60 * historical_ms) if historical_ms else target_ms

    readings: list[tuple[float, str]] = []
    if duration and target_ms:
        readings.append((duration / target_ms, f"思考耗时中位数 {duration:g} ms，参考线 {target_ms:g} ms"))
    if mode == "tokens_and_duration" and (target := standard.min_reasoning_tokens):
        measured = [case.reasoning_tokens for case in cases if "reasoning_tokens" in case.model_fields_set]
        if measured:
            tokens = median(measured)
        elif allow_aggregate and report.total_reasoning_tokens and report.total_cases:
            tokens = report.total_reasoning_tokens / report.total_cases
        else:
            tokens = None
        if tokens is not None:
            readings.append((tokens / target, f"每题思考 Token {tokens:g}，参考线 {target:g}"))
    if mode == "duration_or_density" and not readings:
        densities = [case.reasoning_density for case in cases
                     if case.reasoning_density is not None and isfinite(case.reasoning_density)]
        if densities and max(densities) > 0:
            density = median(densities)
            readings.append((density, f"每轮思考事件中位数 {density:g}，参考线 1"))
        if baseline.sample_count >= 3 and baseline.baseline_median_duration_ms:
            elapsed = [case.duration_ms for case in cases if case.category in _REASONING_CATEGORIES and case.duration_ms]
            if elapsed:
                current = median(elapsed)
                comparison = baseline.baseline_median_duration_ms * standard.fast_downgrade_ratio
                readings.append((current / comparison, f"推理题耗时中位数 {current:g} ms，历史参考线 {comparison:g} ms"))
    if readings:
        return 80 * min(ratio for ratio, _ in readings), "；".join(detail for _, detail in readings) + "。"
    return None, "缺少可与当前模型标准对照的思考遥测。"


def _review_scores(
    report: BenchmarkReport | None, suite: BenchmarkSuite | None,
) -> tuple[float | None, float | None]:
    if report is None:
        return None, None
    if not any(case.validator_results for case in report.case_results):
        return report.weighted_score, None
    weights = {case.id: max(0.0, case.weight) for case in suite.cases} if suite else {}
    objective_sum = weight_sum = 0.0
    judges = []
    for case in report.case_results:
        local = [item for item in case.validator_results if item.validator_type != "llm_judge"]
        judges.extend(item.score for item in case.validator_results
                      if item.validator_type == "llm_judge" and not item.details.get("skipped"))
        score = weighted_validator_score(local) if case.validator_results else case.score
        if local:
            score = apply_required_cap(score, local)
        weight = weights.get(case.case_id, 1.0)
        objective_sum += weight * score
        weight_sum += weight
    return (round(objective_sum / weight_sum, 1) if weight_sum else 0.0,
            round(mean(judges), 1) if judges else None)


def _reasoning_samples(samples: list[dict[str, float]]) -> list[float]:
    return [duration for sample in samples
            if (duration := sample.get("median_reasoning_duration_ms")) is not None
            and isfinite(duration) and duration > 0]


def _check_reasoning_bypass(report: BenchmarkReport, threshold_ms: float) -> bool:
    effort = (report.reasoning_effort or "").strip().lower()
    enabled = report.agent_id in {"codex", "openai_api"} and effort in {"high", "xhigh", "max", "ultra"}
    eligible = 0
    suspected = []
    for case in report.case_results:
        # Older reports omit the measurement fields. Their default zeros are not observations.
        measured = "reasoning_effort" in report.model_fields_set or bool(
            {"reasoning_tokens", "reasoning_duration_ms", "reasoning_chars"} & case.model_fields_set
        )
        case.reasoning_bypass_warning = False
        if (
            enabled and measured and case.category in _REASONING_CATEGORIES
            and case.case_id not in _TRIVIAL_BYPASS_EXEMPT_IDS
            and case.status not in _BYPASS_EXCLUDED_STATUSES
        ):
            eligible += 1
        else:
            continue
        if (
            case.reasoning_tokens <= 5 and (case.reasoning_chars == 0 or case.reasoning_events_count == 0)
            and case.reasoning_duration_ms < threshold_ms
        ):
            suspected.append(case)
    detected = eligible > 0 and len(suspected) * 2 >= eligible
    if detected:
        for case in suspected:
            case.reasoning_bypass_warning = True
    report.reasoning_bypass_cases = [case.case_id for case in suspected] if detected else []
    return detected


def _benchmark_latency(
    report: BenchmarkReport, samples: list[dict[str, float]], profile: ModelProfileSpec, objective: float,
) -> tuple[float, BaselineComparison]:
    baseline = SanityScorer.summarize_baseline(samples)
    if baseline.baseline_median_score is not None:
        baseline.score_delta = report.weighted_score - baseline.baseline_median_score

    if baseline.sample_count < 3:
        timeouts = sum(case.status == "timeout" for case in report.case_results)
        return (40.0 if timeouts and 2 * timeouts >= len(report.case_results) else 85.0), baseline

    assert baseline.baseline_median_duration_ms is not None
    ratio = report.median_case_duration_ms / baseline.baseline_median_duration_ms
    baseline.duration_ratio = ratio
    if ratio > profile.slow_ratio_threshold:
        return max(35.0, 100.0 - (ratio - profile.slow_ratio_threshold) * 45.0), baseline
    if ratio >= 0.60:
        return 100.0, baseline
    if ratio < profile.fast_downgrade_ratio and objective < profile.bench_pass_threshold:
        baseline.suspicious_fast_downgrade = True
        return 25.0, baseline
    return 95.0, baseline


def _attribute(
    network: NetworkProbeReport | None, benchmark: BenchmarkReport | None,
    ip: float, baseline: BaselineComparison, session_risk: bool, bench: float, pass_threshold: float,
    timeout_cases: int = 0, completed_score: float | None = None, *,
    all_zero_token_timeout: bool = True, error_cases: int = 0,
) -> tuple[AttributionCode, str, str, str]:
    if network is not None and network.dual_channel.proxy_effective is False:
        return (AttributionCode.PROXY_MISCONFIGURED, "代理出口配置异常",
                "直连与代理通道使用同一出口 IP，当前代理未改变出口。",
                "检查系统代理、环境变量或手动覆盖地址，确认代理通道出口后复测。")
    if network is not None and network.scoring_gateway.status in _GATEWAY_BLOCKED:
        title = "OpenAI 网关受限或不可达" if network.target_agent == "codex" else "API 网关受限或不可达"
        return (AttributionCode.GATEWAY_THROTTLED_OR_BLOCKED, title,
                f"API 网关探针状态为 {network.scoring_gateway.status.value}。",
                "核对出口所在地区和代理连通性，恢复网关访问后重跑诊断。")
    routing = network.domain_routing if network is not None else None
    if routing is not None and routing.status is RoutingConsistencyStatus.SPLIT_ROUTING_HIGH_RISK:
        return (AttributionCode.SPLIT_ROUTING_HIGH_RISK, "OpenAI 域名分流存在高风险",
                "OpenAI 域名的出口国家、ASN 或 IP 存在差异，IP 子分扣减 20 分（最低 0 分）。",
                "检查 Clash / 小火箭的代理分流规则组，确保 auth.openai.com、api.openai.com、"
                "chatgpt.com 走同一节点后复测。")

    if session_risk:
        return (AttributionCode.SESSION_POISONING_SUSPECTED,
                "疑似旧 Session Token 风控标签残留（Session Poisoning）",
                f"当前 IP 纯净度较高，最近两次评测均低于 {pass_threshold:g} 分，且本机存在 Codex 认证缓存。",
                "若怀疑旧 Session Token 风控标签残留，请先备份并清理认证缓存，"
                "再执行 codex login 重新登录，用同一模型复测。")

    if timeout_cases or error_cases:
        completed_detail = ("没有可计分的已完成题目。" if completed_score is None else
                            f"已完成题目加权均分 {completed_score:.1f}，达到 {pass_threshold:g} 分。")
        clean_gateway = ip >= 75 and (
            network is None or network.scoring_gateway.status in {GatewayStatus.CLEAN, GatewayStatus.HTTP_ERROR}
        )
        if timeout_cases and not error_cases:
            if clean_gateway:
                if all_zero_token_timeout:
                    return (AttributionCode.CODEX_RUNTIME_ERROR, "部分题目 0-Token 响应超时，非模型降智",
                            f"{timeout_cases} 题在收到任何 Token 前超时。{completed_detail}",
                            "排查代理连接稳定性，或在偏好设置调大单题超时倍率后用同一模型复测。")
                return (AttributionCode.CODEX_RUNTIME_ERROR, "部分题目响应超时，非模型降智",
                        f"{timeout_cases} 题响应超时拉低总分。{completed_detail}",
                        "检查代理稳定性、更换更快模型/调低推理强度，或适当调整超时倍率后复测。")
            if completed_score is not None and completed_score >= pass_threshold:
                return (AttributionCode.CODEX_RUNTIME_ERROR, "部分题目响应超时，已完成题达标（出口风险或延迟偏高）",
                        f"{timeout_cases} 题响应超时导致总分偏低，IP 子分为 {ip:.1f}。{completed_detail}",
                        "已完成题目表现达标；请优先检查代理断流/切换高纯净稳定节点，或调低推理强度后复测。")
        else:
            reason = (f"{timeout_cases} 题响应超时、{error_cases} 题执行报错"
                      if timeout_cases else f"{error_cases} 题执行报错")
            if clean_gateway:
                title = ("部分题目超时或执行报错，非模型降智" if timeout_cases
                         else "全部题目执行报错，非模型降智" if completed_score is None
                         else "部分题目执行报错，非模型降智")
                return (AttributionCode.CODEX_RUNTIME_ERROR, title,
                        f"{reason}拉低总分。{completed_detail}",
                        "检查代理连接稳定性与 CLI 报错日志后，用同一模型复测。")
            if completed_score is not None and completed_score >= pass_threshold:
                title = ("部分题目超时或执行报错，已完成题达标（出口风险或延迟偏高）" if timeout_cases
                         else "部分题目执行报错，已完成题达标（出口风险或延迟偏高）")
                return (AttributionCode.CODEX_RUNTIME_ERROR, title,
                        f"{reason}导致总分偏低，IP 子分为 {ip:.1f}。{completed_detail}",
                        "已完成题目表现达标；请优先检查代理断流/切换高纯净稳定节点，并排查报错日志后复测。")

    agent_label = _agent_display_name(benchmark, network)
    if benchmark is None:
        if ip < 55:
            return (AttributionCode.IP_RISK_LATENT_WARNING, "网络探针发现 IPPure 风险偏高",
                    f"IP 子分为 {ip:.1f}，本次尚无算力测量。",
                    "先复测出口风险，再运行题库验证实际算力。")
        return (AttributionCode.HEALTHY_FULL_POWER, f"网络探针完成，{agent_label} 算力待评测",
                f"IP 子分为 {ip:.1f}。",
                "运行 standard 或 deep 题库获得算力评分。")

    risky = ip < 60 or (network is not None and network.ippure.fraud_score >= 51)
    if risky and (bench < pass_threshold or baseline.suspicious_fast_downgrade):
        return (AttributionCode.IP_RISK_SILENT_DEGRADATION, "IPPure 风险过高触发静默降级",
                f"IP 子分 {ip:.1f}、评测分 {bench:.1f}，风险信号与算力下降同时出现。",
                "切换到信誉更好的出口，用相同题库和模型复测以核对影响。")
    if ip >= 75 and bench < pass_threshold:
        detail = "当前出口的 IP 子分" if network is not None else "按缺省值估算的 IP 子分"
        return (AttributionCode.IP_CLEAN_REASONING_DEGRADED, "IP 纯净但深层推理不达标",
                f"{detail}为 {ip:.1f}，评测分为 {bench:.1f}。",
                "核对模型与推理设置，再用同一出口对比 standard 或 deep 题库结果。")
    if ip < 55 and bench >= pass_threshold:
        return (AttributionCode.IP_RISK_LATENT_WARNING, "当前算力达标但 IPPure 风险偏高",
                f"评测分 {bench:.1f} 已达标，IP 子分 {ip:.1f} 偏低。",
                "比较其他出口的 IP 风险与网关状态，保留稳定的出口。")
    return (AttributionCode.HEALTHY_FULL_POWER, f"节点纯净，{agent_label} 处于满血算力状态",
            f"评测分 {bench:.1f}、IP 子分 {ip:.1f}，未命中上述故障条件。",
            "保留本次出口与模型作为后续同档位复测的对照。")

from __future__ import annotations

from math import isfinite
from statistics import mean, median
from typing import Any, Literal

from core.models import (
    AttributionCode, BaselineComparison, BenchmarkReport, BenchmarkSuite, CodexAuthCacheStatus,
    GatewayStatus, NetworkProbeReport, RoutingConsistencyStatus, SanityScoreResult, SnifferMetricEvent,
    weighted_validator_score,
)
from core.profiles import MODEL_PROFILES, ModelProfileSpec
from probe.network import compute_ip_composite_score

_WEIGHTS = {
    "lite": (0.50, 0.35, 0.15),
    "standard": (0.60, 0.25, 0.15),
    "deep": (0.68, 0.20, 0.12),
    "ultra": (0.74, 0.16, 0.10),
    "custom": (0.60, 0.25, 0.15),
}
_GATEWAY_CAP = {GatewayStatus.GEO_RESTRICTED, GatewayStatus.UNREACHABLE}
_GATEWAY_BLOCKED = _GATEWAY_CAP | {GatewayStatus.CF_CHALLENGED}
_REASONING_CATEGORIES = {"reasoning", "algorithm", "debugging", "multi_turn"}
_GRADE_THRESHOLDS: tuple[tuple[float, Literal["S", "A", "B", "C", "D"]], ...] = (
    (90, "S"), (80, "A"), (65, "B"), (50, "C"), (0, "D"),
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
    ) -> SanityScoreResult:
        profile = profile or MODEL_PROFILES["balanced_coding"]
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
            messages.append("本次只评估网络。运行一套题库即可测量 Codex 算力。")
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
            baseline.reasoning_bypass_warning = _check_reasoning_bypass(benchmark_report, threshold)
            if baseline.reasoning_bypass_warning:
                reasoning_penalty = 12.0
                raw -= reasoning_penalty
                if cap is None or cap[0] > 78.0:
                    cap = (78.0, "REASONING_BYPASS_WARNING")
                messages.append("高推理强度下部分题目的思考 Token、内容或耗时偏低。"
                                "请核对所选强度和 Codex CLI 遥测支持，再用同一模型复测。")
        if gateway in _GATEWAY_CAP:
            cap = (45.0, "API_GATEWAY_BLOCKED")
        if cap is not None:
            raw = min(raw, cap[0])
        score = round(max(0.0, min(raw, 100.0)), 1)
        grade = next(label for minimum, label in _GRADE_THRESHOLDS if score >= minimum)

        last_bench = recent_runs[0].get("bench_score") if recent_runs else None
        session_risk = (
            auth_cache is not None and auth_cache.has_auth_cache
            and network_report is not None and network_report.ippure.fraud_score <= 25 and ip >= 75
            and benchmark_report is not None and objective < profile.bench_pass_threshold
            and type(last_bench) in {int, float} and 0 <= last_bench < profile.bench_pass_threshold
        )
        code, title, detail, action = _attribute(
            network_report, benchmark_report, ip, baseline, session_risk, objective, profile.bench_pass_threshold,
        )
        messages.insert(0, action)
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
        )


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
        if any(item.required and not item.passed for item in local):
            score = min(score, 40.0)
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
    effort = (report.reasoning_effort or "").lower()
    enabled = report.agent_id in {"codex", "openai_api"} and (
        effort in {"high", "xhigh"} or (report.tier in {"deep", "ultra"} and effort not in {"low", "minimal"})
    )
    warnings = []
    for case in report.case_results:
        # Older reports omit the measurement fields. Their default zeros are not observations.
        measured = "reasoning_effort" in report.model_fields_set or bool(
            {"reasoning_tokens", "reasoning_duration_ms", "reasoning_chars"} & case.model_fields_set
        )
        case.reasoning_bypass_warning = (
            enabled and measured and case.category in _REASONING_CATEGORIES
            and case.status not in {"error", "cancelled"}
            and case.reasoning_tokens <= 5 and (case.reasoning_chars == 0 or case.reasoning_events_count == 0)
            and case.reasoning_duration_ms < threshold_ms
        )
        if case.reasoning_bypass_warning:
            warnings.append(case.case_id)
    report.reasoning_bypass_cases = warnings
    return bool(warnings)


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

    if benchmark is None:
        if ip < 55:
            return (AttributionCode.IP_RISK_LATENT_WARNING, "网络探针发现 IPPure 风险偏高",
                    f"IP 子分为 {ip:.1f}，本次尚无算力测量。",
                    "先复测出口风险，再运行题库验证实际算力。")
        return (AttributionCode.HEALTHY_FULL_POWER, "网络探针完成，Codex 算力待评测",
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
    return (AttributionCode.HEALTHY_FULL_POWER, "节点纯净，Codex 处于满血算力状态",
            f"评测分 {bench:.1f}、IP 子分 {ip:.1f}，未命中上述故障条件。",
            "保留本次出口与模型作为后续同档位复测的对照。")

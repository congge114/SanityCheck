from __future__ import annotations

from math import isfinite
from statistics import median
from typing import Literal

from core.models import (
    AttributionCode, BaselineComparison, BenchmarkReport, BenchmarkSuite,
    GatewayStatus, NetworkProbeReport, SanityScoreResult, SnifferMetricEvent,
)
from probe.network import compute_ip_composite_score

_WEIGHTS = {
    "lite": (0.50, 0.35, 0.15),
    "standard": (0.60, 0.25, 0.15),
    "deep": (0.68, 0.20, 0.12),
    "custom": (0.60, 0.25, 0.15),
}
_GATEWAY_CAP = {GatewayStatus.GEO_RESTRICTED, GatewayStatus.UNREACHABLE}
_GATEWAY_BLOCKED = _GATEWAY_CAP | {GatewayStatus.CF_CHALLENGED}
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
        if not valid:
            return BaselineComparison()
        return BaselineComparison(
            sample_count=len(valid),
            baseline_median_duration_ms=median(duration for duration, _ in valid),
            baseline_median_score=median(score for _, score in valid),
        )

    @staticmethod
    def score(
        suite: BenchmarkSuite | None = None,
        network_report: NetworkProbeReport | None = None,
        benchmark_report: BenchmarkReport | None = None,
        baseline_samples: list[dict[str, float]] | None = None,
        sniffer_events: list[SnifferMetricEvent] | None = None,
    ) -> SanityScoreResult:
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
            gateway = network_report.api_gateway.status
            ip = compute_ip_composite_score(ippure, network_report.dual_channel, network_report.api_gateway)
            source_confidence = ippure.source_confidence

        flags = {flag for event in sniffer_events or () for flag in event.anomaly_flags}
        penalty = min(20, 15 * ("MODEL_MISMATCH" in flags) + 10 * ("ZERO_REASONING_ANOMALY" in flags))
        if benchmark_report is None:
            bench, latency, baseline = 0.0, 0.0, BaselineComparison()
            raw, cap = ip - penalty, None
            messages.append("本次只评估网络。运行一套题库即可测量 Codex 算力。")
        else:
            bench = benchmark_report.weighted_score
            latency, baseline = _benchmark_latency(benchmark_report, baseline_samples or [])
            wb, wi, wl = _WEIGHTS[tier]
            raw = wb * bench + wi * ip + wl * latency - penalty
            cap = (55.0, "BENCHMARK_BELOW_40") if bench < 40 else (
                (72.0, "BENCHMARK_BELOW_60") if bench < 60 else None
            )
        if gateway in _GATEWAY_CAP:
            cap = (45.0, "API_GATEWAY_BLOCKED")
        if cap is not None:
            raw = min(raw, cap[0])
        score = round(max(0.0, min(raw, 100.0)), 1)
        grade = next(label for minimum, label in _GRADE_THRESHOLDS if score >= minimum)

        code, title, detail, action = _attribute(network_report, benchmark_report, ip, baseline)
        messages.insert(0, action)
        if tier == "lite" and benchmark_report is not None and 55 <= score <= 82:
            messages.append("建议切换 standard (~91%) 或 deep (~97%) 档位进行高置信度复测")
        suite_confidence = suite.metadata.detection_confidence if suite is not None else 1.0
        return SanityScoreResult(
            sanity_score=score, grade=grade, confidence=round(suite_confidence * source_confidence, 2),
            benchmark_component=bench, ip_component=ip, latency_component=latency, sniffer_penalty=penalty,
            cap_applied=cap[1] if cap is not None else None, attribution_code=code, attribution_title=title,
            attribution_detail=detail, recommendations=messages, baseline=baseline,
        )


def _benchmark_latency(
    report: BenchmarkReport, samples: list[dict[str, float]],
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
    if ratio > 1.40:
        return max(35.0, 100.0 - (ratio - 1.40) * 45.0), baseline
    if ratio >= 0.60:
        return 100.0, baseline
    if ratio < 0.45 and report.weighted_score < 75:
        baseline.suspicious_fast_downgrade = True
        return 25.0, baseline
    return 95.0, baseline


def _attribute(
    network: NetworkProbeReport | None, benchmark: BenchmarkReport | None,
    ip: float, baseline: BaselineComparison,
) -> tuple[AttributionCode, str, str, str]:
    if network is not None and network.dual_channel.proxy_effective is False:
        return (AttributionCode.PROXY_MISCONFIGURED, "代理出口配置异常",
                "直连与代理通道使用同一出口 IP，当前代理未改变出口。",
                "检查系统代理、环境变量或手动覆盖地址，确认代理通道出口后复测。")
    if network is not None and network.api_gateway.status in _GATEWAY_BLOCKED:
        return (AttributionCode.GATEWAY_THROTTLED_OR_BLOCKED, "OpenAI 网关受限或不可达",
                f"API 网关探针状态为 {network.api_gateway.status.value}。",
                "核对出口所在地区和代理连通性，恢复网关访问后重跑诊断。")

    if benchmark is None:
        if ip < 55:
            return (AttributionCode.IP_RISK_LATENT_WARNING, "网络探针发现 IPPure 风险偏高",
                    f"IP 子分为 {ip:.1f}，本次尚无算力测量。",
                    "先复测出口风险，再运行题库验证实际算力。")
        return (AttributionCode.HEALTHY_FULL_POWER, "网络探针完成，Codex 算力待评测",
                f"IP 子分为 {ip:.1f}。",
                "运行 standard 或 deep 题库获得算力评分。")

    bench = benchmark.weighted_score
    risky = ip < 60 or (network is not None and network.ippure.fraud_score >= 51)
    if risky and (bench < 75 or baseline.suspicious_fast_downgrade):
        return (AttributionCode.IP_RISK_SILENT_DEGRADATION, "IPPure 风险过高触发静默降级",
                f"IP 子分 {ip:.1f}、评测分 {bench:.1f}，风险信号与算力下降同时出现。",
                "切换到信誉更好的出口，用相同题库和模型复测以核对影响。")
    if ip >= 75 and bench < 75:
        detail = "当前出口的 IP 子分" if network is not None else "按缺省值估算的 IP 子分"
        return (AttributionCode.IP_CLEAN_REASONING_DEGRADED, "IP 纯净但深层推理不达标",
                f"{detail}为 {ip:.1f}，评测分为 {bench:.1f}。",
                "核对模型与推理设置，再用同一出口对比 standard 或 deep 题库结果。")
    if ip < 55 and bench >= 75:
        return (AttributionCode.IP_RISK_LATENT_WARNING, "当前算力达标但 IPPure 风险偏高",
                f"评测分 {bench:.1f} 已达标，IP 子分 {ip:.1f} 偏低。",
                "比较其他出口的 IP 风险与网关状态，保留稳定的出口。")
    return (AttributionCode.HEALTHY_FULL_POWER, "节点纯净，Codex 处于满血算力状态",
            f"评测分 {bench:.1f}、IP 子分 {ip:.1f}，未命中上述故障条件。",
            "保留本次出口与模型作为后续同档位复测的对照。")

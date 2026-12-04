from __future__ import annotations

from pathlib import Path

import aiosqlite
import pytest

from core.models import (
    AttributionCode, BenchmarkReport, BenchmarkTier, CaseResult, DataSourceType,
    DiagnosticRunRecord, DualChannelComparison, GatewayProbeResult, GatewayStatus, IPPureInfo,
    IPType, NetworkProbeReport, ProxyDetectResult, RoutingMode, SnifferMetricEvent,
)
from core.scorer import SanityScorer
from core.storage import StorageManager
from probe.suite_loader import SuiteLoader


def network_sample(
    fraud: float = 0, gateway: GatewayStatus = GatewayStatus.CLEAN, effective: bool | None = True,
) -> NetworkProbeReport:
    api = GatewayProbeResult(url="https://api.openai.com/v1/models", status=gateway)
    return NetworkProbeReport(
        proxy_info=ProxyDetectResult(routing_mode=RoutingMode.DIRECT),
        ippure=IPPureInfo(
            ip="203.0.113.8", fraud_score=fraud, purity_score=100 - fraud,
            risk_level="high" if fraud >= 70 else "medium" if fraud > 50 else "safe",
            ip_type=IPType.RESIDENTIAL_ISP, is_native=True, data_source=DataSourceType.IPPURE_API,
            source_confidence=0.90,
        ),
        dual_channel=DualChannelComparison(proxy_effective=effective),
        api_gateway=api, chatgpt_gateway=api,
    )


def benchmark(
    score: float, duration: float = 1000, tier: BenchmarkTier = "standard", *, status: str = "passed",
) -> BenchmarkReport:
    return BenchmarkReport(
        suite_id=tier, suite_name="Synthetic", tier=tier, codex_model="codex-example",
        weighted_score=score, median_case_duration_ms=duration,
        total_cases=1, case_results=[CaseResult(
            case_id="test", title="Synthetic", category="test", status=status,
            score=score, duration_ms=duration, input_tokens=12, output_tokens=8, cached_input_tokens=6,
        )],
    )


@pytest.mark.parametrize(("fraud", "gateway", "effective", "bench", "code", "title"), [
    (0, GatewayStatus.CLEAN, False, 10, AttributionCode.PROXY_MISCONFIGURED, "代理出口"),
    (0, GatewayStatus.CF_CHALLENGED, True, 100, AttributionCode.GATEWAY_THROTTLED_OR_BLOCKED, "网关"),
    (60, GatewayStatus.CLEAN, True, 50, AttributionCode.IP_RISK_SILENT_DEGRADATION, "IPPure 风险过高触发静默降级"),
    (0, GatewayStatus.CLEAN, True, 60, AttributionCode.IP_CLEAN_REASONING_DEGRADED, "IP 纯净但深层推理不达标"),
    (60, GatewayStatus.CLEAN, True, 95, AttributionCode.IP_RISK_LATENT_WARNING, "当前算力达标但 IPPure 风险偏高"),
    (0, GatewayStatus.CLEAN, True, 95, AttributionCode.HEALTHY_FULL_POWER, "节点纯净，Codex 处于满血算力状态"),
])
def test_six_attributions(
    fraud: float, gateway: GatewayStatus, effective: bool, bench: float, code: AttributionCode, title: str,
) -> None:
    score = SanityScorer.score(network_report=network_sample(fraud, gateway, effective), benchmark_report=benchmark(bench))
    assert score.attribution_code is code
    assert title in score.attribution_title
    assert score.attribution_detail and score.recommendations


def test_caps_grades_and_lite_upgrade(tmp_data_dir: Path) -> None:
    loader = SuiteLoader()
    lite = loader.get_suite("lite")
    normal = network_sample()
    weak = SanityScorer.score(lite, normal, benchmark(39, tier="lite"))
    assert (weak.sanity_score, weak.cap_applied, weak.grade) == (55.0, "BENCHMARK_BELOW_40", "C")
    assert weak.confidence == 0.70
    assert any("建议切换 standard (~91%) 或 deep (~97%)" in entry for entry in weak.recommendations)
    moderate = SanityScorer.score(lite, normal, benchmark(59, tier="lite"))
    assert (moderate.sanity_score, moderate.cap_applied) == (72.0, "BENCHMARK_BELOW_60")
    for status in (GatewayStatus.GEO_RESTRICTED, GatewayStatus.UNREACHABLE):
        blocked = SanityScorer.score(lite, network_sample(gateway=status), benchmark(100, tier="lite"))
        assert (blocked.sanity_score, blocked.cap_applied, blocked.grade) == (45.0, "API_GATEWAY_BLOCKED", "D")
    best = SanityScorer.score(lite, normal, benchmark(100, tier="lite"))
    assert (best.sanity_score, best.grade, best.cap_applied) == (97.8, "S", None)


@pytest.mark.parametrize(("median_ms", "bench", "latency", "suspicious"), [
    (600, 88, 100, False),
    (1400, 88, 100, False),
    (2400, 88, 55, False),
    (6000, 88, 35, False),
    (400, 70, 25, True),
    (450, 70, 95, False),
    (300, 90, 95, False),
])
def test_latency_against_five_baseline_samples(
    median_ms: float, bench: float, latency: float, suspicious: bool,
) -> None:
    samples = [{"bench_score": score, "median_case_duration_ms": duration} for score, duration in
               [(77, 900), (83, 950), (88, 1000), (89, 1100), (92, 1300)]]
    result = SanityScorer.score(
        network_report=network_sample(), benchmark_report=benchmark(bench, median_ms), baseline_samples=samples,
    )
    assert result.latency_component == pytest.approx(latency)
    baseline = result.baseline
    assert baseline.sample_count == 5
    assert baseline.baseline_median_score == 88
    assert baseline.baseline_median_duration_ms == 1000
    assert baseline.duration_ratio == pytest.approx(median_ms / 1000)
    assert baseline.score_delta == bench - 88
    assert baseline.suspicious_fast_downgrade is suspicious


def test_cold_start_network_only_and_penalty() -> None:
    cold = SanityScorer.score(benchmark_report=benchmark(85))
    assert (cold.latency_component, cold.ip_component, cold.baseline.sample_count) == (85, 75, 0)
    assert any("缺少网络探针" in entry for entry in cold.recommendations)
    timed = SanityScorer.score(benchmark_report=benchmark(0, status="timeout"))
    assert timed.latency_component == 40
    events = [SnifferMetricEvent(mode="reverse_proxy", path="/v1/responses",
                                 anomaly_flags=["MODEL_MISMATCH", "ZERO_REASONING_ANOMALY"])]
    network_only = SanityScorer.score(network_report=network_sample(), sniffer_events=events * 2)
    assert (network_only.benchmark_component, network_only.latency_component) == (0, 0)
    assert network_only.sniffer_penalty == 20
    assert network_only.sanity_score == 80
    assert network_only.cap_applied is None


@pytest.mark.asyncio
async def test_storage_round_trip_and_baseline_filters(tmp_storage: StorageManager) -> None:
    probe = network_sample()
    good = benchmark(88)
    score = SanityScorer.score(network_report=probe, benchmark_report=good)
    record = DiagnosticRunRecord(
        run_id="sample", status="completed", tier="standard", suite_id=good.suite_id, codex_model=good.codex_model,
        network_report=probe, benchmark_report=good, sanity_result=score,
    )
    await tmp_storage.save_run(record)
    await tmp_storage.save_ip_probe(probe)
    for run_id, status, tier, model, value in [
        ("low", "completed", "standard", good.codex_model, 49),
        ("other-model", "completed", "standard", "other", 82),
        ("other-tier", "completed", "lite", good.codex_model, 87),
        ("failed", "failed", "standard", good.codex_model, 96),
        ("running", "running", "standard", good.codex_model, 95),
        ("cancelled", "cancelled", "standard", good.codex_model, 93),
    ]:
        await tmp_storage.save_run(DiagnosticRunRecord(
            run_id=run_id, status=status, tier=tier, codex_model=model, benchmark_report=benchmark(value, tier=tier),
        ))
    assert await tmp_storage.get_run("sample") == record
    assert await tmp_storage.get_run("missing") is None
    assert await tmp_storage.get_baseline_samples("standard", good.codex_model) == [
        {"bench_score": 88, "median_case_duration_ms": 1000},
    ]
    assert len(await tmp_storage.get_baseline_samples("standard")) == 2
    rows, total = await tmp_storage.list_runs("standard", limit=2, offset=1)
    assert len(rows) == 2 and total == 6
    async with aiosqlite.connect(tmp_storage.db_path) as db:
        assert await db.execute_fetchall("SELECT total_tokens FROM case_results WHERE run_id='sample'") == [(20,)]
        assert await db.execute_fetchall("SELECT ip FROM ip_probes") == [("203.0.113.8",)]

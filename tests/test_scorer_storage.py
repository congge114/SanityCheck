from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from statistics import median

import aiosqlite
import pytest

from core.models import (
    AttributionCode, BenchmarkReport, BenchmarkTier, CaseResult, DataSourceType,
    DiagnosticRunRecord, DomainRoutingConsistency, DualChannelComparison, GatewayProbeResult,
    GatewayStatus, IPPureInfo, IPType, NetworkProbeReport, ProxyDetectResult,
    RoutingConsistencyStatus, RoutingMode, SnifferMetricEvent,
)
from core.scorer import SanityScorer
from core.storage import StorageManager, _SCHEMA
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


@pytest.mark.parametrize(("gateway", "effective", "ip_score", "attribution"), [
    (GatewayStatus.CLEAN, True, 80, AttributionCode.SPLIT_ROUTING_HIGH_RISK),
    (GatewayStatus.CF_CHALLENGED, True, 60, AttributionCode.GATEWAY_THROTTLED_OR_BLOCKED),
    (GatewayStatus.CLEAN, False, 60, AttributionCode.PROXY_MISCONFIGURED),
])
def test_split_routing_score_and_attribution(
    gateway: GatewayStatus, effective: bool, ip_score: float, attribution: AttributionCode,
) -> None:
    report = network_sample(gateway=gateway, effective=effective)
    report.domain_routing = DomainRoutingConsistency(status=RoutingConsistencyStatus.SPLIT_ROUTING_HIGH_RISK)
    score = SanityScorer.score(network_report=report, benchmark_report=benchmark(95))
    assert score.ip_component == ip_score
    assert score.attribution_code is attribution
    if attribution is AttributionCode.SPLIT_ROUTING_HIGH_RISK:
        assert "分流" in score.attribution_title
        assert all(domain in score.recommendations[0] for domain in (
            "Clash", "小火箭", "auth.openai.com", "api.openai.com", "chatgpt.com",
        ))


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


@pytest.mark.parametrize(("effort", "tier", "case_ms", "history_ms", "warn"), [
    ("high", "standard", 0, [], True),
    ("xhigh", "standard", 800, [], False),
    ("medium", "deep", 0, [], True),
    ("low", "deep", 0, [], False),
    ("minimal", "deep", 0, [], False),
    ("high", "standard", 600, [1000, 1200], True),
    ("high", "standard", 600, [1000, 1200, 1400], False),
    ("high", "standard", 900, [2800, 3000, 3200], True),
])
def test_reasoning_bypass_threshold_and_cap(
    effort: str, tier: BenchmarkTier, case_ms: float, history_ms: list[float], warn: bool,
) -> None:
    report = benchmark(100, tier=tier)
    report.reasoning_effort = effort
    case = report.case_results[0]
    case.category = "reasoning"
    case.reasoning_duration_ms = case_ms
    samples = [{"bench_score": 100, "median_case_duration_ms": 1000, "median_reasoning_duration_ms": ms}
               for ms in history_ms]
    result = SanityScorer.score(network_report=network_sample(), benchmark_report=report, baseline_samples=samples)
    assert result.baseline.reasoning_bypass_warning is case.reasoning_bypass_warning is warn
    assert report.reasoning_bypass_cases == ([case.case_id] if warn else [])
    assert result.reasoning_penalty == (12.0 if warn else 0.0)
    assert result.cap_applied == ("REASONING_BYPASS_WARNING" if warn else None)
    assert result.baseline.baseline_median_reasoning_ms == (median(history_ms) if history_ms else None)
    if warn:
        assert result.sanity_score == 78.0
        assert any("高推理强度" in message for message in result.recommendations)
        blocked = SanityScorer.score(
            network_report=network_sample(gateway=GatewayStatus.UNREACHABLE),
            benchmark_report=report, baseline_samples=samples,
        )
        assert blocked.cap_applied == "API_GATEWAY_BLOCKED" and blocked.sanity_score <= 45.0
        report.weighted_score = 55
        low_score = SanityScorer.score(network_report=network_sample(), benchmark_report=report)
        if case_ms < 800:
            assert low_score.reasoning_penalty == 12.0
            assert low_score.cap_applied == "BENCHMARK_BELOW_60" and low_score.sanity_score <= 72.0
    else:
        assert result.sanity_score > 78.0


def test_reasoning_bypass_requires_corroborating_case_signals() -> None:
    report = benchmark(100, tier="deep")
    base = report.case_results[0].model_copy(update={"category": "algorithm"})
    report.case_results = [
        base.model_copy(update={"case_id": "legacy"}),
        base.model_copy(update={"case_id": "has_tokens", "reasoning_tokens": 6}),
        base.model_copy(update={"case_id": "has_content", "reasoning_chars": 10, "reasoning_events_count": 1}),
        base.model_copy(update={"case_id": "errored", "status": "error", "reasoning_tokens": 0}),
        base.model_copy(update={"case_id": "cancelled", "status": "cancelled", "reasoning_tokens": 0}),
        base.model_copy(update={"case_id": "other", "category": "tool_use", "reasoning_tokens": 0}),
    ]
    result = SanityScorer.score(network_report=network_sample(), benchmark_report=report)
    assert result.reasoning_penalty == 0.0 and report.reasoning_bypass_cases == []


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


@pytest.mark.asyncio
async def test_legacy_ip_probe_schema_migrates_without_rewriting_rows(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    report = network_sample()
    legacy_data = report.model_dump(mode="json", exclude={
        "auth_gateway": True, "domain_routing": True,
        "api_gateway": {"cf_mitigated"}, "chatgpt_gateway": {"cf_mitigated"},
    })
    legacy_payload = json.dumps(legacy_data)
    async with aiosqlite.connect(path) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("""
            CREATE TABLE ip_probes (
                id INTEGER PRIMARY KEY AUTOINCREMENT, probed_at TEXT, ip TEXT, purity_score REAL,
                fraud_score REAL, data_source TEXT, proxy_effective INTEGER, gateway_status TEXT,
                payload_json TEXT
            )
        """)
        await db.execute(
            "INSERT INTO ip_probes (id, ip, payload_json) VALUES (?, ?, ?)",
            (42, report.ippure.ip, legacy_payload),
        )
        await db.commit()

    storage = StorageManager(path)
    await asyncio.gather(storage.init_db(), StorageManager(path).init_db())
    await storage.init_db()
    report.auth_gateway = GatewayProbeResult(url="https://auth.openai.com/", status=GatewayStatus.CF_CHALLENGED)
    report.domain_routing = DomainRoutingConsistency(status=RoutingConsistencyStatus.SPLIT_ROUTING_HIGH_RISK)
    await storage.save_ip_probe(report)

    async with aiosqlite.connect(path) as db:
        columns = [(row[1], row[2]) for row in await db.execute_fetchall("PRAGMA table_info(ip_probes)")]
        assert columns[-2:] == [("routing_consistency_status", "TEXT"), ("auth_gateway_status", "TEXT")]
        rows = await db.execute_fetchall("""
            SELECT id, ip, payload_json, routing_consistency_status, auth_gateway_status
            FROM ip_probes ORDER BY id
        """)
    assert rows[0] == (42, report.ippure.ip, legacy_payload, None, None)
    old = NetworkProbeReport.model_validate_json(rows[0][2])
    assert old.auth_gateway is None and old.domain_routing is None and old.api_gateway.cf_mitigated is None
    assert rows[1] == (43, report.ippure.ip, report.model_dump_json(), "split_routing_high_risk", "cf_challenged")


@pytest.mark.asyncio
async def test_reasoning_migration_preserves_legacy_runs_and_indexes_new_metrics(tmp_path: Path) -> None:
    path = tmp_path / "legacy-reasoning.db"
    old_report = benchmark(95)
    old_data = DiagnosticRunRecord(
        run_id="legacy", status="completed", tier="standard",
        started_at=datetime(2025, 1, 1, tzinfo=UTC), benchmark_report=old_report,
    )
    legacy_payload = old_data.model_dump_json(exclude_unset=True)
    async with aiosqlite.connect(path) as db:
        await db.executescript(_SCHEMA)
        await db.execute("""
            INSERT INTO diagnostic_runs (run_id, status, tier, bench_score, median_case_duration_ms, payload_json)
            VALUES ('legacy', 'completed', 'standard', 95, 1000, ?)
        """, (legacy_payload,))
        await db.execute("INSERT INTO case_results (id, run_id, case_id) VALUES (11, 'legacy', 'test')")
        await db.commit()

    storage = StorageManager(path)
    await storage.init_db()
    await storage.init_db()
    restored = await storage.get_run("legacy")
    assert restored == old_data
    assert restored.benchmark_report.reasoning_bypass_cases == []
    assert restored.benchmark_report.case_results[0].reasoning_tokens == 0

    report = benchmark(100)
    report.reasoning_effort = "xhigh"
    report.total_reasoning_tokens = 3
    report.median_reasoning_duration_ms = 250
    case = report.case_results[0]
    case.category = "multi_turn"
    case.reasoning_tokens = 3
    case.reasoning_chars = 4
    case.reasoning_duration_ms = 250
    result = SanityScorer.score(network_report=network_sample(), benchmark_report=report)
    record = DiagnosticRunRecord(
        run_id="new", status="completed", tier="standard", benchmark_report=report, sanity_result=result,
    )
    await storage.save_run(record)
    assert await storage.get_run("new") == record
    async with aiosqlite.connect(path) as db:
        assert await db.execute_fetchall("""
            SELECT reasoning_effort, total_reasoning_tokens, median_reasoning_duration_ms, reasoning_bypass_count
            FROM diagnostic_runs ORDER BY run_id
        """) == [(None, 0, None, 0), ("xhigh", 3, 250, 1)]
        assert await db.execute_fetchall("""
            SELECT id, reasoning_tokens, reasoning_duration_ms, reasoning_chars, reasoning_bypass_warning
            FROM case_results ORDER BY id
        """) == [(11, 0, 0, 0, 0), (12, 3, 250, 4, 1)]
        assert await db.execute_fetchall(
            "SELECT payload_json FROM diagnostic_runs WHERE run_id = 'legacy'",
        ) == [(legacy_payload,)]
    samples = await storage.get_baseline_samples("standard")
    assert samples == [
        {"bench_score": 100, "median_case_duration_ms": 1000, "median_reasoning_duration_ms": 250},
        {"bench_score": 95, "median_case_duration_ms": 1000},
    ]

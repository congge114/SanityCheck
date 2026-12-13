from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from statistics import median

import aiosqlite
import pytest

from core.models import (
    AttributionCode, BenchmarkReport, BenchmarkTier, CaseResult, CodexAuthCacheStatus, DataSourceType,
    DiagnosticRunRecord, DomainRoutingConsistency, DualChannelComparison, GatewayProbeResult,
    GatewayStatus, IPPureInfo, IPType, NetworkProbeReport, ProxyDetectResult,
    RoutingConsistencyStatus, RoutingMode, SnifferMetricEvent, ValidatorResult,
)
from core.profiles import resolve_model_standard
from core.scorer import SanityScorer, evaluate_effort_gradient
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


@pytest.mark.parametrize(("agent_id", "expected_label"), [
    ("codex", "Codex"),
    ("gemini_cli", "Gemini / AGY"),
    ("claude_code", "Claude Code"),
    ("openai_api", "API 模型"),
])
def test_healthy_attribution_uses_actual_agent_name(agent_id: str, expected_label: str) -> None:
    report = benchmark(96)
    report.reasoning_effort = "high"
    report.agent_id = agent_id
    net = network_sample(0, GatewayStatus.CLEAN, True)
    net.target_agent = agent_id
    score = SanityScorer.score(network_report=net, benchmark_report=report)
    assert score.attribution_code is AttributionCode.HEALTHY_FULL_POWER
    assert f"节点纯净，{expected_label} 处于满血算力状态" == score.attribution_title


def test_low_reasoning_effort_adds_accuracy_recommendation() -> None:
    report = benchmark(88)
    report.reasoning_effort = "low"
    score = SanityScorer.score(
        network_report=network_sample(0, GatewayStatus.CLEAN, True),
        benchmark_report=report,
    )
    assert any("思考等级" in item and "high" in item for item in score.recommendations)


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
    ("medium", "deep", 0, [], False),
    ("medium", "frontier", 0, [], False),
    ("medium", "ultra", 0, [], False),
    ("low", "deep", 0, [], False),
    ("minimal", "deep", 0, [], False),
    ("high", "standard", 600, [1000, 1200], True),
    ("high", "standard", 600, [1000, 1200, 1400], False),
    ("high", "standard", 900, [2800, 3000, 3200], True),
])
def test_reasoning_bypass_threshold_and_cap(
    effort: str, tier: BenchmarkTier, case_ms: float, history_ms: list[float], warn: bool,
) -> None:
    report = benchmark(73, tier=tier)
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
        assert result.sanity_score <= 78.0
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


def test_timed_out_reasoning_case_cannot_trigger_bypass_or_show_stale_warning() -> None:
    report = benchmark(0, tier="deep", status="timeout")
    report.reasoning_effort = "xhigh"
    case = report.case_results[0]
    case.category = "reasoning"
    case.reasoning_tokens = 0
    case.reasoning_duration_ms = 0
    case.reasoning_bypass_warning = True
    report.reasoning_bypass_cases = [case.case_id]
    profile, standard = resolve_model_standard("auto", "codex", "gpt-5.4", "xhigh")
    result = SanityScorer.score(benchmark_report=report, profile=profile, standard=standard)
    assert not case.reasoning_bypass_warning and not result.baseline.reasoning_bypass_warning
    assert report.reasoning_bypass_cases == [] and result.reasoning_penalty == 0
    depth = next(item for item in result.dimensions if item.key == "reasoning_depth")
    assert depth.status == "na"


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
        sanity_result=SanityScorer.score(benchmark_report=old_report).model_copy(
            update={"dimensions": [], "applied_standard": None},
        ),
    )
    legacy_payload = old_data.model_dump_json(exclude_unset=True, exclude={
        "sanity_result": {"dimensions", "applied_standard"},
    })
    async with aiosqlite.connect(path) as db:
        await db.executescript(_SCHEMA)
        await db.execute("""
            INSERT INTO diagnostic_runs (run_id, status, tier, bench_score, median_case_duration_ms, payload_json)
            VALUES ('legacy', 'completed', 'standard', 95, 1000, ?)
        """, (legacy_payload,))
        await db.execute("INSERT INTO case_results (id, run_id, case_id) VALUES (11, 'legacy', 'test')")
        await db.commit()

    storage = StorageManager(path)
    await asyncio.gather(storage.init_db(), StorageManager(path).init_db())
    await storage.init_db()
    restored = await storage.get_run("legacy")
    assert restored == old_data
    assert restored.benchmark_report.reasoning_bypass_cases == []
    assert restored.benchmark_report.case_results[0].reasoning_tokens == 0
    assert restored.sanity_result.dimensions == [] and restored.sanity_result.applied_standard is None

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
        columns = [row[1] for row in await db.execute_fetchall("PRAGMA table_info(diagnostic_runs)")]
        assert columns.count("standard_label") == columns.count("dimensions_json") == 1
        radar_rows = await db.execute_fetchall("""
            SELECT standard_label, dimensions_json FROM diagnostic_runs ORDER BY run_id
        """)
        assert radar_rows[0] == (None, None)
        assert radar_rows[1][0] == result.applied_standard.label
        assert json.loads(radar_rows[1][1]) == [dimension.model_dump(mode="json") for dimension in result.dimensions]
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


def test_frontier_dimensions_use_distinct_signals_and_keep_global_weights(tmp_data_dir: Path) -> None:
    suite = SuiteLoader().get_suite("frontier")
    profile, standard = resolve_model_standard("auto", "codex", "gpt-5.4", "high", suite)
    report = benchmark(99, tier="frontier")
    report.reasoning_effort = "high"
    report.median_reasoning_duration_ms = 1400

    def row(id_, kind, score, *, details=None, weight=1.0):
        return ValidatorResult(validator_id=id_, validator_type=kind, score=score,
                               passed=score >= 90, details=details or {}, weight=weight)

    report.case_results = [
        CaseResult(case_id="frontier-surgical-refactor", title="Refactor", category="debugging", status="passed",
                   reasoning_tokens=480, reasoning_chars=100, reasoning_events_count=1,
                   validator_results=[
                       row("refactor-correctness", "unit_test", 90, details={"duration_ms": 95}, weight=2),
                       row("refactor-complexity", "ast_check", 80),
                       row("refactor-scope", "sandbox_state", 40),
                       row("optional-review", "llm_judge", 100, details={"skipped": True}),
                   ]),
        CaseResult(case_id="frontier-seeded-scheduler", title="Scheduler", category="reasoning", status="passed",
                   reasoning_tokens=520, reasoning_events_count=1,
                   validator_results=[row("schedule-answer", "format_check", 100)]),
    ]
    score = SanityScorer.score(suite, network_sample(), report, profile=profile, standard=standard)
    dims = {dim.key: dim for dim in score.dimensions}
    assert score.sanity_score == round(0.72 * 99 + 0.18 * 100 + 0.10 * 85, 1)
    assert score.applied_standard == standard
    assert (dims["correctness"].score, dims["correctness"].status) == (93.3, "pass")
    assert dims["correctness"].full_target == 94
    assert dims["discipline"].score == 73.3 and dims["discipline"].status == "degraded"
    assert dims["reasoning_depth"].score == 50.9 and dims["reasoning_depth"].status == "degraded"
    assert dims["craft"].score == 86.7 and dims["craft"].status == "pass"
    assert all(any(label in advice for advice in score.recommendations) for label in ("推理深度", "工程纪律"))


@pytest.mark.parametrize(("model", "duration", "density", "expected"), [
    ("claude-opus-5-5", 2100, 0, "pass"),
    ("claude-opus-5-5", 0, 2, "full"),
    ("claude-opus-5-5", 0, 0, "na"),
    ("claude-haiku", 50, 0, "na"),
])
def test_reasoning_radar_uses_claude_duration_or_density_without_tokens(
    model: str, duration: float, density: float, expected: str, tmp_data_dir: Path,
) -> None:
    suite = SuiteLoader().get_suite("frontier")
    profile, standard = resolve_model_standard("auto", "claude_code", model, "high", suite)
    report = benchmark(100, tier="frontier")
    report.agent_id = "claude_code"
    case = report.case_results[0]
    case.category = "reasoning"
    case.reasoning_tokens = 0
    case.reasoning_duration_ms = duration
    case.reasoning_density = density
    case.reasoning_bypass_warning = True
    result = SanityScorer.score(suite, benchmark_report=report, profile=profile, standard=standard)
    dims = {dim.key: dim for dim in result.dimensions}
    assert dims["reasoning_depth"].status == expected
    assert (dims["reasoning_depth"].score is None) == (expected == "na")
    assert (dims["craft"].status, dims["discipline"].status) == ("na", "na")
    assert not result.baseline.reasoning_bypass_warning and result.reasoning_penalty == 0


@pytest.mark.parametrize(("score", "status", "depth_score", "penalty"), [
    (73, "degraded", 0.0, 12.0), (100, "na", None, 0.0),
])
def test_reasoning_bypass_overrides_token_and_duration_radar(score, status, depth_score, penalty) -> None:
    profile, standard = resolve_model_standard("auto", "codex", "gpt-5.4", "high")
    report = benchmark(score)
    report.reasoning_effort = "high"
    report.case_results[0].category = "reasoning"
    report.case_results[0].reasoning_tokens = 0
    result = SanityScorer.score(benchmark_report=report, profile=profile, standard=standard)
    depth = result.dimensions[1]
    assert (depth.key, depth.status, depth.score) == ("reasoning_depth", status, depth_score)
    assert result.baseline.reasoning_bypass_warning and result.reasoning_penalty == penalty
    assert result.cap_applied == ("REASONING_BYPASS_WARNING" if penalty else None)
    assert ("告警" if penalty else "已达标") in depth.evidence


def _effort_report(
    effort: str, score: float, tokens: int, thinking_ms: float, total_ms: float = 1000,
) -> BenchmarkReport:
    return BenchmarkReport(
        suite_id="frontier", tier="frontier", weighted_score=score, reasoning_effort=effort,
        total_reasoning_tokens=tokens, median_reasoning_duration_ms=thinking_ms, total_duration_ms=total_ms,
    )


@pytest.mark.parametrize(("low", "high", "status"), [
    ((71, 50, 200), (88, 250, 900), "healthy"),
    ((80, 400, 1600), (82, 410, 1700), "flat_warning"),
    ((86, 400, 1000), (77, 300, 700), "inverted"),
    ((82, 100, 1000), (81, 80, 1000), "inverted"),
    ((95, 0, 0), (95, 0, 0), "inconclusive"),
    ((80, 0, 0), (81, 0, 0), "flat_warning"),
    ((81, 0, 0), (87, 500, 1200), "healthy"),
])
def test_effort_gradient_states(low: tuple, high: tuple, status: str) -> None:
    _, standard = resolve_model_standard("auto", "codex", "gpt-5.4", "high")
    result = evaluate_effort_gradient(_effort_report("low", *low), _effort_report("high", *high), 42, standard)
    assert (result.gradient_status, result.seed, result.score_gain) == (status, 42, round(high[0] - low[0], 1))
    assert result.reasoning_token_ratio == (high[1] / (low[1] or 1) if low[1] or high[1] else None)
    assert result.reasoning_duration_ratio == (high[2] / (low[2] or 1) if low[2] or high[2] else None)
    if status == "inconclusive":
        assert "frontier" in result.summary and "ultra" in result.summary


def test_effort_gradient_duration_only_and_ceiling_guard() -> None:
    _, standard = resolve_model_standard("auto", "claude_code", "claude-opus", "high")
    low = _effort_report("low", 86, 100, 0, 1000)
    high = _effort_report("high", 87, 0, 0, 1150)
    assert evaluate_effort_gradient(low, high, 7, standard).gradient_status == "healthy"
    high.total_duration_ms = 1140
    assert evaluate_effort_gradient(low, high, 7, standard).gradient_status == "flat_warning"
    low.weighted_score = high.weighted_score = 95
    assert evaluate_effort_gradient(low, high, 7, standard).gradient_status == "inconclusive"


@pytest.mark.parametrize(("high_score", "status"), [(83, "flat_warning"), (75, "inverted")])
def test_effort_gradient_penalty_attribution_and_stronger_blockers(high_score: float, status: str) -> None:
    profile, standard = resolve_model_standard("auto", "codex", "gpt-5.4", "high")
    low = _effort_report("low", 84, 400, 1600)
    high = _effort_report("high", high_score, 400, 1600)
    gradient = evaluate_effort_gradient(low, high, 42, standard)
    assert gradient.gradient_status == status
    score = SanityScorer.score(network_report=network_sample(), benchmark_report=high, profile=profile,
                               standard=standard, effort_gradient=gradient)
    assert score.effort_gradient == gradient
    assert score.attribution_code is AttributionCode.EFFORT_GRADIENT_FLAT
    assert score.sanity_score <= 76 and score.cap_applied == "EFFORT_GRADIENT_FLAT"
    assert score.reasoning_penalty == 10
    depth = next(item for item in score.dimensions if item.key == "reasoning_depth")
    assert depth.status == "degraded" and gradient.summary in depth.evidence
    assert any("复测" in item for item in score.recommendations)

    blocked = SanityScorer.score(network_report=network_sample(gateway=GatewayStatus.UNREACHABLE),
                                 benchmark_report=high, effort_gradient=gradient)
    assert blocked.sanity_score <= 45 and blocked.cap_applied == "API_GATEWAY_BLOCKED"
    assert blocked.attribution_code is AttributionCode.GATEWAY_THROTTLED_OR_BLOCKED
    for probe in (
        network_sample(effective=False),
        network_sample().model_copy(update={
            "domain_routing": DomainRoutingConsistency(status=RoutingConsistencyStatus.SPLIT_ROUTING_HIGH_RISK),
        }),
    ):
        original = SanityScorer.score(network_report=probe, benchmark_report=high)
        with_gradient = SanityScorer.score(network_report=probe, benchmark_report=high, effort_gradient=gradient)
        assert with_gradient.attribution_code is original.attribution_code
    high.weighted_score = 30
    severe = SanityScorer.score(network_report=network_sample(), benchmark_report=high, effort_gradient=gradient)
    assert severe.cap_applied == "BENCHMARK_BELOW_40" and severe.sanity_score <= 55


@pytest.mark.asyncio
async def test_effort_gradient_migration_and_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "legacy-gradient.db"
    legacy = DiagnosticRunRecord(run_id="legacy", tier="frontier", status="completed")
    legacy_payload = legacy.model_dump_json(exclude={"effort_gradient"})
    async with aiosqlite.connect(path) as db:
        await db.executescript(_SCHEMA)
        await db.execute("INSERT INTO diagnostic_runs (run_id, payload_json) VALUES (?, ?)", ("legacy", legacy_payload))
        await db.commit()
    storage = StorageManager(path)
    await asyncio.gather(storage.init_db(), StorageManager(path).init_db())
    await storage.init_db()
    assert await storage.get_run("legacy") == legacy

    low, high = _effort_report("low", 79, 100, 200), _effort_report("high", 80, 100, 200)
    gradient = evaluate_effort_gradient(low, high, 17)
    record = DiagnosticRunRecord(
        run_id="new", tier="frontier", status="completed", seed=17, benchmark_report=high, effort_gradient=gradient,
        sanity_result=SanityScorer.score(benchmark_report=high, effort_gradient=gradient),
    )
    await storage.save_run(record)
    assert await storage.get_run("new") == record
    async with aiosqlite.connect(path) as db:
        rows = await db.execute_fetchall("""
            SELECT effort_gradient_status, payload_json FROM diagnostic_runs ORDER BY run_id
        """)
        assert rows == [(None, legacy_payload), ("flat_warning", record.model_dump_json())]


@pytest.mark.parametrize("missing", [0, 1, 2])
def test_reasoning_bypass_requires_half_of_nontrivial_cases(missing: int) -> None:
    report = benchmark(70, tier="deep")
    report.reasoning_effort = "xhigh"
    report.case_results = [
        CaseResult(case_id=f"case-{i}", title="Case", category="reasoning", status="passed",
                   reasoning_tokens=0 if i < missing else 700,
                   reasoning_duration_ms=0 if i < missing else 3500)
        for i in range(4)
    ] + [
        CaseResult(case_id="warehouse-balance", title="Short", category="reasoning", status="passed",
                   reasoning_tokens=0, reasoning_duration_ms=0, reasoning_bypass_warning=True)
    ]
    report.reasoning_bypass_cases = ["warehouse-balance"]
    score = SanityScorer.score(benchmark_report=report)
    assert score.baseline.reasoning_bypass_warning is (missing >= 2)
    assert report.reasoning_bypass_cases == (["case-0", "case-1"] if missing >= 2 else [])
    assert not report.case_results[-1].reasoning_bypass_warning


def test_reasoning_radar_uses_nontrivial_per_case_medians() -> None:
    profile, standard = resolve_model_standard("auto", "codex", "gpt-5.4", "high")
    report = benchmark(100)
    report.reasoning_effort = "high"
    report.median_reasoning_duration_ms = 0
    report.case_results = [
        CaseResult(case_id="real", title="Case", category="algorithm", status="passed",
                   reasoning_tokens=600, reasoning_duration_ms=3000),
        CaseResult(case_id="state-aliasing-micro", title="Micro", category="reasoning", status="passed",
                   reasoning_tokens=0, reasoning_duration_ms=0),
        CaseResult(case_id="short-text", title="Text", category="format", status="passed",
                   reasoning_tokens=0, reasoning_duration_ms=0),
    ]
    score = SanityScorer.score(benchmark_report=report, profile=profile, standard=standard)
    assert score.dimensions[1].status == "full"
    assert "3000 ms" in score.dimensions[1].evidence

    # Medium effort with zero CLI reasoning telemetry but passing score should report N/A, not 0.0 degraded.
    med_profile, med_standard = resolve_model_standard("auto", "codex", "gpt-6.2-sol", "medium")
    silent = benchmark(100, tier="frontier")
    silent.reasoning_effort = "medium"
    silent.case_results[0].category = "reasoning"
    silent.case_results[0].reasoning_tokens = 0
    silent.case_results[0].reasoning_duration_ms = 0
    med_result = SanityScorer.score(benchmark_report=silent, profile=med_profile, standard=med_standard)
    assert (med_result.dimensions[1].status, med_result.dimensions[1].score) == ("na", None)
    assert med_result.reasoning_penalty == 0.0 and med_result.cap_applied is None


def test_zero_token_timeout_counts_toward_correctness_and_is_not_session_poisoning() -> None:
    report = benchmark(50)
    passed = report.case_results[0]
    passed.score = 100
    passed.validator_results = [ValidatorResult(
        validator_id="unit", validator_type="unit_test", required=True, score=100, passed=True,
    )]
    timeout = CaseResult(case_id="timed", title="Timed", category="reasoning", status="timeout")
    report.case_results.append(timeout)
    auth = CodexAuthCacheStatus(codex_home="synthetic", has_auth_cache=True)
    score = SanityScorer.score(network_report=network_sample(), benchmark_report=report,
                               recent_runs=[{"bench_score": 50}], auth_cache=auth)
    assert score.attribution_code is AttributionCode.CODEX_RUNTIME_ERROR
    assert score.attribution_title == "部分题目 0-Token 响应超时，非模型降智"
    assert not score.session_poisoning_suspected and "1 题" in score.attribution_detail
    assert score.dimensions[0].score == 50 and "含 1 题超时" in score.dimensions[0].evidence

    report.case_results.pop()
    passed.score = 50
    passed.validator_results = []
    score = SanityScorer.score(network_report=network_sample(), benchmark_report=report,
                               recent_runs=[{"bench_score": 50, "timeout_cases": 1}], auth_cache=auth)
    assert not score.session_poisoning_suspected


@pytest.mark.parametrize(("fraud", "title"), [
    (0, "部分题目响应超时，非模型降智"),
    (80, "部分题目响应超时，已完成题达标（出口风险或延迟偏高）"),
])
def test_timeouts_with_completed_work_drive_attribution(fraud: float, title: str) -> None:
    report = benchmark(50)
    report.total_cases = 4
    report.case_results[0].score = 100
    report.case_results.extend([
        CaseResult(case_id="passed-2", title="Passed", category="test", status="passed", score=100),
        CaseResult(case_id="timeout-1", title="Timed", category="test", status="timeout", input_tokens=30),
        CaseResult(case_id="timeout-2", title="Timed", category="test", status="timeout"),
    ])
    network = network_sample(fraud)

    score = SanityScorer.score(network_report=network, benchmark_report=report)

    assert score.attribution_code is AttributionCode.CODEX_RUNTIME_ERROR
    assert score.attribution_title == title
    assert "2 题响应超时" in score.attribution_detail and "100.0" in score.attribution_detail
    if fraud:
        assert score.ip_component < 60
        assert f"IP 子分为 {score.ip_component:.1f}" in score.attribution_detail
        for case in report.case_results[2:]:
            case.status = "failed"
        score = SanityScorer.score(network_report=network, benchmark_report=report)
        assert score.attribution_code is AttributionCode.IP_RISK_SILENT_DEGRADATION


@pytest.mark.parametrize(("fraud", "title"), [
    (0, "部分题目执行报错，非模型降智"),
    (80, "部分题目执行报错，已完成题达标（出口风险或延迟偏高）"),
])
def test_runtime_error_cases_with_completed_work_drive_attribution(fraud: float, title: str) -> None:
    report = benchmark(75, tier="vendor")
    report.codex_model = "gemini-4-neon-xhigh"
    report.total_cases = 4
    report.case_results[0].score = 100
    report.case_results.extend([
        CaseResult(case_id="passed-2", title="Passed", category="test", status="passed", score=100),
        CaseResult(case_id="passed-3", title="Passed", category="test", status="passed", score=100),
        CaseResult(case_id="errored-4", title="Err", category="test", status="error", score=0,
                   error_message='error: Eligibility check failed: Post "...:loadCodeAssist": EOF'),
    ])
    profile, standard = resolve_model_standard("auto", "gemini_cli", "gemini-4-neon-xhigh", None)
    auth = CodexAuthCacheStatus(codex_home="synthetic", has_auth_cache=True)
    network = network_sample(fraud, gateway=GatewayStatus.HTTP_ERROR if not fraud else GatewayStatus.CLEAN)
    score = SanityScorer.score(
        network_report=network, benchmark_report=report,
        recent_runs=[{"bench_score": 50}], auth_cache=auth, profile=profile, standard=standard,
    )
    assert score.attribution_code is AttributionCode.CODEX_RUNTIME_ERROR
    assert score.attribution_title == title
    assert not score.session_poisoning_suspected
    assert "1 题执行报错" in score.attribution_detail and "100.0" in score.attribution_detail
    assert "含 1 题执行报错" in score.dimensions[0].evidence

    report.case_results.pop()
    report.case_results[0].score = 50
    for case in report.case_results[1:]:
        case.score = 50
    report.weighted_score = 50
    if not fraud:
        guarded = SanityScorer.score(
            network_report=network_sample(0), benchmark_report=report,
            recent_runs=[{"bench_score": 75, "error_cases": 1}], auth_cache=auth, profile=profile, standard=standard,
        )
        assert not guarded.session_poisoning_suspected


@pytest.mark.asyncio
async def test_baseline_isolated_by_effort_and_excludes_runs_with_timeouts(tmp_storage) -> None:
    for status, effort, score in (("passed", "LOW", 81), ("passed", "high", 83), ("timeout", "high", 96),
                                  ("error", "high", 75), ("passed", None, 89)):
        report = benchmark(score, status=status)
        report.reasoning_effort = effort
        await tmp_storage.save_run(DiagnosticRunRecord(
            run_id=f"run-{score}", tier=report.tier, status="completed", codex_model=report.codex_model,
            benchmark_report=report,
        ))
    assert [row["bench_score"] for row in await tmp_storage.get_baseline_samples(
        "standard", reasoning_effort=" HiGh ",
    )] == [83]
    assert [row["bench_score"] for row in await tmp_storage.get_baseline_samples(
        "standard", reasoning_effort="LOW",
    )] == [81]
    assert {row["bench_score"] for row in await tmp_storage.get_baseline_samples("standard")} == {81, 83, 89}
    recent = await tmp_storage.get_recent_completed_runs()
    assert {row["bench_score"]: row["timeout_cases"] for row in recent} == {81: 0, 83: 0, 89: 0, 96: 1, 75: 0}
    assert {row["bench_score"]: row["error_cases"] for row in recent} == {81: 0, 83: 0, 89: 0, 96: 0, 75: 1}

@pytest.mark.asyncio
async def test_init_db_handles_cross_thread_contention_retries_and_releases_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gc
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import asynccontextmanager
    from core import storage as storage_mod

    path = tmp_path / "concurrent-init.db"
    async with aiosqlite.connect(path) as db:
        await db.executescript(_SCHEMA)
        await db.commit()

    def init_in_new_loop() -> None:
        asyncio.run(StorageManager(path).init_db())

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(init_in_new_loop) for _ in range(4)]
        for future in futures:
            future.result()

    async with aiosqlite.connect(path) as db:
        mode = (await (await db.execute("PRAGMA journal_mode")).fetchone())[0]
        assert str(mode).lower() == "wal"

    retry_path = tmp_path / "retry-init.db"
    manager = StorageManager(retry_path)
    original_connect = manager._connect
    attempts = 0

    @asynccontextmanager
    async def flaky_connect():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise sqlite3.OperationalError("database is locked")
        async with original_connect() as db:
            yield db

    monkeypatch.setattr(manager, "_connect", flaky_connect)
    await manager.init_db()
    assert attempts == 3

    gc.collect()
    loop_locks = storage_mod._INIT_LOCKS.get(asyncio.get_running_loop())
    assert loop_locks is None or len(loop_locks) == 0


@pytest.mark.asyncio
async def test_storage_get_runs_batch_order_missing_legacy_and_single_connection(
    tmp_storage: StorageManager, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    from contextlib import asynccontextmanager
    from core import storage as storage_mod

    for run_id, score in (("run-1", 91.0), ("run-2", 72.0)):
        await tmp_storage.save_run(DiagnosticRunRecord(
            run_id=run_id, tier="standard", status="completed", codex_model="gpt-5.4",
            benchmark_report=benchmark(score),
        ))

    # Insert a Phase-1 legacy payload with old enum strings to verify shared migration parity.
    legacy_record = DiagnosticRunRecord(
        run_id="run-legacy", tier="standard", status="completed", codex_model="gpt-5.4",
        network_report=network_sample(10),
    )
    legacy_payload = json.loads(legacy_record.model_dump_json())
    legacy_payload["score_result"] = {}
    legacy_payload["network_report"]["ippure"]["ip_type"] = "residential"
    legacy_payload["network_report"]["ippure"]["data_source"] = "ippure"
    legacy_payload["network_report"]["ip_composite_score"] = None
    async with tmp_storage._connect() as db:
        await db.execute(
            "INSERT INTO diagnostic_runs (run_id, status, started_at, tier, payload_json) VALUES (?, ?, ?, ?, ?)",
            ("run-legacy", "completed", "2026-01-01T00:00:00+00:00", "standard", json.dumps(legacy_payload)),
        )
        await db.commit()

    # Empty list opens 0 connections
    connect_calls = 0
    original_connect = tmp_storage._connect

    @asynccontextmanager
    async def counted_connect():
        nonlocal connect_calls
        connect_calls += 1
        async with original_connect() as db:
            yield db

    monkeypatch.setattr(tmp_storage, "_connect", counted_connect)
    assert await tmp_storage.get_runs([]) == []
    assert connect_calls == 0

    # Batch fetch opens ONE connection, parses in a worker thread, preserves order and None for missing IDs
    loop_thread_id = threading.get_ident()
    parse_thread_ids: list[int] = []
    original_parse = storage_mod._parse_run_payload

    def spy_parse(payload_json: str) -> DiagnosticRunRecord:
        parse_thread_ids.append(threading.get_ident())
        return original_parse(payload_json)

    monkeypatch.setattr(storage_mod, "_parse_run_payload", spy_parse)

    requested = ["run-2", "missing-id", "run-legacy", "run-1", "run-2"]
    records = await tmp_storage.get_runs(requested)
    assert connect_calls == 1
    assert [r.run_id if r is not None else None for r in records] == [
        "run-2", None, "run-legacy", "run-1", "run-2",
    ]
    assert records[0] is not None and records[0].benchmark_report.weighted_score == 72.0
    assert records[3] is not None and records[3].benchmark_report.weighted_score == 91.0
    assert records[2] is not None and records[2].network_report is not None
    assert records[2].network_report.ippure.ip_type is IPType.RESIDENTIAL_ISP
    assert records[2].network_report.ippure.data_source is DataSourceType.IPPURE_API
    assert records[2].network_report.ip_composite_score == 0.0
    assert len(parse_thread_ids) == 3
    assert all(tid != loop_thread_id for tid in parse_thread_ids)

    # Parity check with single get_run on legacy payload
    single_legacy = await tmp_storage.get_run("run-legacy")
    assert single_legacy is not None
    assert single_legacy.model_dump() == records[2].model_dump()


@pytest.mark.asyncio
async def test_adversarial_storage_batch(tmp_storage):
    async def write(i):
        await tmp_storage.save_run(DiagnosticRunRecord(
            run_id=f"wal-{i}", tier="standard", status="completed", codex_model="test",
        ))

    await write(0)
    ids = ["wal-0", "' OR 1=1 --", "x" * 100000, "wal-0"]

    async def read():
        rows = await tmp_storage.get_runs(ids)
        assert [r.run_id if r else None for r in rows] == ["wal-0", None, None, "wal-0"]

    await asyncio.gather(*(write(i) for i in range(1, 13)), *(read() for _ in range(24)))
    many = ["wal-12", *map(str, range(33000)), "wal-0", "wal-12"]
    rows = await tmp_storage.get_runs(many)
    assert len(rows) == len(many)
    assert [r.run_id for r in rows if r] == ["wal-12", "wal-0", "wal-12"]

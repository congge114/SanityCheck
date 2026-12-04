from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any, Literal

import aiosqlite
import httpx
import pytest
import respx
from pydantic import ValidationError

from core.events import EventBus
from core.models import (
    AttributionCode, BaselineComparison, BenchmarkReport, BenchmarkSuite, CaseResult, DataSourceType,
    DiagnosticRunRecord, DualChannelComparison, GatewayProbeResult, GatewayStatus, IPPureInfo, IPType,
    NetworkProbeReport, ProxyDetectResult, RoutingConsistencyStatus, RoutingMode, SanityScoreResult, SnifferMetricEvent,
    ValidatorResult,
)
from core.storage import StorageManager
from probe import compute_ip_composite_score, network
from probe.network import (
    AUTH_OPENAI_URL, CHATGPT_URL, IP_API_URL, IPAPI_IS_URL, IPINFO_URL, IPIFY_URL, IPPURE_URL, OPENAI_MODELS_URL,
    TRACE_URL, NetworkProbe,
)

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(("score_key", "score", "residential", "expected_type", "risk"), [
    ("fraudScore", 5.4, True, IPType.RESIDENTIAL_ISP, "safe"),
    ("fraud_score", 87.1, False, IPType.DATACENTER_IDC, "high"),
    ("score", 35.0, False, IPType.DATACENTER_IDC, "low"),
])
@respx.mock
async def test_ippure_fields_and_cache(
    score_key: str, score: float, residential: bool, expected_type: IPType, risk: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = 100.0
    monkeypatch.setattr(network, "monotonic", lambda: clock)
    response = {
        "ip": "203.0.113.5", score_key: score, "isBroadcast": not residential,
        "isResidential": residential, "isDataCenter": not residential, "asn": "AS64496",
        "asOrganization": "Example ISP", "country": "Japan", "countryCode": "jp",
        "region": "Tokyo", "city": "Chiyoda", "timezone": "Asia/Tokyo",
    }
    route = respx.get(IPPURE_URL).respond(json=response)
    probe = NetworkProbe()
    info = await probe.probe_ippure(None)
    request_headers = route.calls.last.request.headers
    assert request_headers["user-agent"].startswith("Mozilla/5.0 (")
    assert "Chrome/" in request_headers["user-agent"]
    assert request_headers["accept"] == "application/json, text/plain, */*"
    assert request_headers["accept-language"] == "en-US,en;q=0.9"
    assert info.ip == "203.0.113.5"
    assert info.is_native is residential
    assert info.ip_type is expected_type
    assert (info.asn, info.as_org) == (64496, "Example ISP")
    assert (info.country, info.country_code, info.region, info.city, info.timezone) == (
        "Japan", "JP", "Tokyo", "Chiyoda", "Asia/Tokyo",
    )
    assert info.fraud_score == score
    assert info.purity_score == round(100 - score, 1)
    assert info.risk_level == risk
    assert info.data_source is DataSourceType.IPPURE_API and not info.is_estimated
    assert not info.from_cache
    info.proxy_tags.append("caller mutation")
    clock += 59
    cached = await probe.probe_ippure(None)
    assert cached.from_cache and "caller mutation" not in cached.proxy_tags
    assert route.call_count == 1
    clock += 1
    assert not (await probe.probe_ippure(None)).from_cache
    assert not (await probe.probe_ippure(None, force_refresh=True)).from_cache
    assert route.call_count == 3


@pytest.mark.parametrize(("score", "level"), [
    (25.0, "safe"), (25.1, "low"), (50.0, "low"), (50.1, "medium"),
    (70.0, "medium"), (70.1, "high"),
])
@respx.mock
async def test_ippure_risk_boundaries(score: float, level: str) -> None:
    respx.get(IPPURE_URL).respond(json={"ip": "203.0.113.5", "score": score})
    assert (await NetworkProbe().probe_ippure(None)).risk_level == level


@pytest.mark.parametrize(("gateway", "expected"), [
    (GatewayStatus.CLEAN, 45.0), (GatewayStatus.HIGH_LATENCY, 37.0),
    (GatewayStatus.RATE_LIMITED, 30.0), (GatewayStatus.CF_CHALLENGED, 20.0),
    (GatewayStatus.GEO_RESTRICTED, 5.0), (GatewayStatus.UNREACHABLE, 5.0),
])
async def test_ip_composite_penalties(gateway: GatewayStatus, expected: float) -> None:
    info = IPPureInfo(
        ip="203.0.113.5", fraud_score=10, purity_score=90, risk_level="safe",
        ip_type=IPType.DATACENTER_IDC, is_native=False, data_source=DataSourceType.IPPURE_API,
    )
    assert compute_ip_composite_score(
        info, DualChannelComparison(proxy_effective=False),
        GatewayProbeResult(url=OPENAI_MODELS_URL, status=gateway),
    ) == expected


async def test_composite_rounding_and_bounds() -> None:
    info = IPPureInfo(
        ip="203.0.113.5", fraud_score=10.26, purity_score=89.7, risk_level="safe",
        ip_type=IPType.RESIDENTIAL_ISP, is_native=True, data_source=DataSourceType.IPPURE_API,
    )
    channels = DualChannelComparison()
    gateway = GatewayProbeResult(url=OPENAI_MODELS_URL, status=GatewayStatus.CLEAN)
    assert compute_ip_composite_score(info, channels, gateway) == 94.7
    assert compute_ip_composite_score(info.model_copy(update={"fraud_score": 0}), channels, gateway) == 100.0
    assert compute_ip_composite_score(info.model_copy(update={"fraud_score": 100, "is_native": False}),
                                      channels, gateway) == 0.0
    assert compute_ip_composite_score(info.model_copy(update={"ip": None}), channels, gateway) == 0.0


@pytest.mark.parametrize(("status", "headers", "reason"), [
    (403, {"cf-mitigated": "challenge"}, "Cloudflare challenge"),
    (429, {"server": "cloudflare"}, "Cloudflare blocked"),
    (403, {}, "HTTP 403"),
    (429, {}, "HTTP 429"),
    (503, {"server": "cloudflare"}, "Cloudflare blocked"),
])
@respx.mock
async def test_ippure_block_immediately_uses_ipapi_is(
    status: int, headers: dict[str, str], reason: str,
) -> None:
    ippure = respx.get(IPPURE_URL).respond(status, headers=headers)
    respx.get(IPAPI_IS_URL).respond(json={
        "ip": "203.0.113.5", "is_datacenter": True, "is_vpn": True, "is_proxy": True,
        "asn": {"asn": 64496, "org": "Example ISP"}, "location": {"country_code": "SG"},
    })
    info = await NetworkProbe().probe_ippure(None)
    assert ippure.call_count == 1
    assert reason in (info.fallback_reason or "")
    assert info.data_source is DataSourceType.FALLBACK_IPAPI_IS
    assert info.is_estimated and info.source_confidence == 0.90
    assert info.fraud_score == 85 and info.purity_score == 15
    assert info.proxy_tags == ["datacenter", "proxy", "vpn"]


@pytest.mark.parametrize(("asn_country", "expected"), [("sg", True), ("MY", False), (None, None)])
@respx.mock
async def test_ipapi_is_native_inference(asn_country: str | None, expected: bool | None) -> None:
    respx.get(IPPURE_URL).respond(403)
    respx.get(IPAPI_IS_URL).respond(json={
        "ip": "203.0.113.5",
        "location": {"country_code": "SG"},
        "asn": {"country": asn_country},
    })
    assert (await NetworkProbe().probe_ippure(None)).is_native is expected


@respx.mock
async def test_turnstile_falls_back_to_ip_api_and_ipinfo() -> None:
    ippure = respx.get(IPPURE_URL).respond(
        200, html='<html><div class="cf-turnstile"></div></html>',
    )
    respx.get(IPAPI_IS_URL).respond(500)
    respx.get(IP_API_URL).respond(json={
        "status": "success", "query": "203.0.113.5", "hosting": True, "proxy": True,
        "mobile": True, "countryCode": "SG", "as": "AS64496 Example",
    })
    respx.get(IPINFO_URL).respond(json={
        "ip": "203.0.113.5", "org": "AS64496 Example ISP", "city": "Singapore",
    })
    info = await NetworkProbe().probe_ippure(None)
    assert ippure.call_count == 1
    assert "cf-turnstile" in (info.fallback_reason or "")
    assert info.data_source is DataSourceType.FALLBACK_IP_API_IPINFO
    assert (info.fraud_score, info.source_confidence, info.is_estimated) == (80, 0.85, True)
    assert (info.asn, info.as_org, info.city) == (64496, "Example ISP", "Singapore")


@respx.mock
async def test_blocked_response_body_is_not_requested() -> None:
    class UnreadableBody(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            pytest.fail("HTTP 429 body was read before fallback")
            yield b""

    ippure = respx.get(IPPURE_URL).mock(return_value=httpx.Response(429, stream=UnreadableBody()))
    respx.get(IPAPI_IS_URL).respond(json={"ip": "203.0.113.5"})
    result = await NetworkProbe().probe_ippure(None)
    assert ippure.call_count == 1
    assert result.fallback_reason == "HTTP 429"


@pytest.mark.parametrize("first_failure", [502, 504, httpx.RemoteProtocolError("h2 failure")])
@respx.mock
async def test_retries_with_http1(
    first_failure: int | httpx.ProtocolError, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client_http2 = []
    real_client = httpx.AsyncClient

    def client(**kwargs: Any) -> httpx.AsyncClient:
        client_http2.append(kwargs["http2"])
        return real_client(**kwargs)

    monkeypatch.setattr(network.httpx, "AsyncClient", client)
    failure = httpx.Response(first_failure) if isinstance(first_failure, int) else first_failure
    ippure = respx.get(IPPURE_URL).mock(side_effect=[
        failure, httpx.Response(200, json={"ip": "203.0.113.5", "score": 12}),
    ])
    info = await NetworkProbe().probe_ippure(None)
    assert ippure.call_count == 2
    assert client_http2 == [True, False]
    assert info.data_source is DataSourceType.IPPURE_API


@pytest.mark.parametrize("trace_available", [True, False])
@respx.mock
async def test_trace_is_last_resort(trace_available: bool) -> None:
    respx.get(IPPURE_URL).respond(403)
    respx.get(IPAPI_IS_URL).respond(500)
    respx.get(IP_API_URL).respond(500)
    respx.get(IPINFO_URL).respond(500)
    if trace_available:
        respx.get(TRACE_URL).respond(text="fl=10\nip=2001:db8::1\nloc=NL\n")
    else:
        respx.get(TRACE_URL).mock(side_effect=httpx.ConnectTimeout)
    info = await NetworkProbe().probe_ippure(None)
    assert info.data_source is DataSourceType.DEGRADED_MINIMAL
    assert info.fraud_score == 50 and info.is_estimated
    assert (info.ip, info.country_code, info.source_confidence) == (
        ("2001:db8::1", "NL", 0.75) if trace_available else (None, None, 0.0)
    )


@respx.mock
async def test_dual_channel_same_ip() -> None:
    respx.get(IPIFY_URL).respond(json={"ip": "2001:db8::1"})
    comparison = await NetworkProbe().probe_dual_channel(
        ProxyDetectResult(routing_mode=RoutingMode.SYSTEM_PROXY, proxy_url="http://localhost:7890"),
        "2001:db8:0::1", "SG",
    )
    assert comparison.direct_ip == "2001:db8::1"
    assert comparison.proxy_effective is False
    assert comparison.warning_code == "PROXY_INEFFECTIVE_SAME_IP"


@pytest.mark.parametrize(("proxy_ip", "expected"), [
    ("203.0.113.5", True), ("invalid", None),
])
@respx.mock
async def test_dual_channel_tun_exit(proxy_ip: str, expected: Literal[True] | None) -> None:
    respx.get(IPIFY_URL).respond(json={"ip": "203.0.113.5"})
    result = await NetworkProbe().probe_dual_channel(
        ProxyDetectResult(routing_mode=RoutingMode.TUN_TRANSPARENT), proxy_ip, None,
    )
    assert result.proxy_effective is expected
    assert result.warning_code is None


@respx.mock
async def test_direct_channel_ignores_proxy_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://localhost:7890")
    options = {}
    real_client = httpx.AsyncClient

    def client(**kwargs: Any) -> httpx.AsyncClient:
        options.update(kwargs)
        return real_client(**kwargs)

    monkeypatch.setattr(network.httpx, "AsyncClient", client)
    respx.get(IPIFY_URL).respond(503)
    respx.get(TRACE_URL).respond(text="ip=203.0.113.5\nloc=SG\n")
    result = await NetworkProbe().probe_dual_channel(
        ProxyDetectResult(routing_mode=RoutingMode.DIRECT), None, None
    )
    assert options == {"trust_env": False, "proxy": None, "timeout": 5.0}
    assert (result.direct_ip, result.direct_country_code) == ("203.0.113.5", "SG")
    assert result.proxy_effective is None


@pytest.mark.parametrize(("response", "expected"), [
    (httpx.Response(401, headers={"cf-ray": "0123abcd-NRT"}), GatewayStatus.CLEAN),
    (httpx.Response(403, json={"error": {"code": "unsupported_country_region_territory"}}),
     GatewayStatus.GEO_RESTRICTED),
    (httpx.Response(429, headers={"server": "cloudflare"}), GatewayStatus.RATE_LIMITED),
    (httpx.Response(403, headers={"cf-mitigated": "challenge"}), GatewayStatus.CF_CHALLENGED),
    (httpx.ConnectTimeout("test timeout"), GatewayStatus.UNREACHABLE),
])
@respx.mock
async def test_gateway_status(
    response: httpx.Response | httpx.ConnectTimeout, expected: GatewayStatus
) -> None:
    api_route = respx.get(OPENAI_MODELS_URL).mock(side_effect=[response])
    respx.head(CHATGPT_URL).respond(200, headers={"cf-ray": "4567abcd-SJC"})
    api, chatgpt = await NetworkProbe().probe_openai_gateways(None)
    assert api.status is expected
    assert "authorization" not in api_route.calls.last.request.headers
    if expected is GatewayStatus.CLEAN:
        assert (api.cf_ray, api.edge_pop, api.http_status) == ("0123abcd-NRT", "NRT", 401)
        assert api.ttfb_ms is not None and api.total_ms is not None
        assert 0 <= api.ttfb_ms <= api.total_ms
    if expected is GatewayStatus.UNREACHABLE:
        assert api.http_status is None and api.error == "ConnectTimeout"
    if expected is GatewayStatus.CF_CHALLENGED:
        assert api.cf_mitigated == "challenge"
    assert chatgpt.method == "HEAD" and chatgpt.status is GatewayStatus.CLEAN
    assert chatgpt.edge_pop == "SJC"


@pytest.mark.parametrize(("case", "expected", "countries", "asns"), [
    ("same", RoutingConsistencyStatus.CONSISTENT, ["US"], [64500]),
    ("same_network", RoutingConsistencyStatus.CONSISTENT, ["US"], [64500]),
    ("country", RoutingConsistencyStatus.SPLIT_ROUTING_HIGH_RISK, ["JP", "US"], [64500]),
    ("asn", RoutingConsistencyStatus.SPLIT_ROUTING_HIGH_RISK, ["US"], [64500, 64501]),
    ("ips_without_asn", RoutingConsistencyStatus.SPLIT_ROUTING_HIGH_RISK, ["US"], []),
    ("partial", RoutingConsistencyStatus.PARTIAL_UNKNOWN, ["US"], [64500]),
])
@respx.mock
async def test_domain_routing_consistency(
    case: str, expected: RoutingConsistencyStatus, countries: list[str], asns: list[int],
) -> None:
    primary_ip, other_ip = "203.0.113.5", "198.51.100.6"
    ippure = IPPureInfo(
        ip=primary_ip, fraud_score=10, purity_score=90, risk_level="safe",
        data_source=DataSourceType.IPPURE_API, country_code="US",
        asn=None if case == "ips_without_asn" else 64500, as_org="Primary Network",
    )
    auth = GatewayProbeResult(
        url=AUTH_OPENAI_URL, status=GatewayStatus.CF_CHALLENGED, method="HEAD",
        cf_mitigated="challenge", cf_ray="123-SJC", edge_pop="SJC",
    )
    api = GatewayProbeResult(url=OPENAI_MODELS_URL, status=GatewayStatus.CLEAN)
    chatgpt = GatewayProbeResult(url=CHATGPT_URL, status=GatewayStatus.CLEAN, method="HEAD")
    respx.get(f"{AUTH_OPENAI_URL}cdn-cgi/trace").respond(text=f"ip={primary_ip}\nloc=US\ncolo=IAD\n")
    api_trace = respx.get("https://api.openai.com/cdn-cgi/trace")
    chat_trace = respx.get(f"{CHATGPT_URL}cdn-cgi/trace")
    if case in {"same", "partial"}:
        api_trace.respond(text=f"ip={primary_ip}\nloc=US\n")
        if case == "partial":
            chat_trace.mock(side_effect=httpx.ConnectTimeout)
        else:
            chat_trace.respond(text=f"ip={primary_ip}\nloc=US\n")
    else:
        cc = "JP" if case == "country" else "US"
        api_trace.respond(text=f"ip={other_ip}\nloc={cc}\ncolo=NRT\n")
        chat_trace.respond(text=f"ip={other_ip}\nloc={cc}\n")
        lookup = respx.get(f"{IPAPI_IS_URL}?q={other_ip}")
        if case in {"asn", "ips_without_asn"}:
            lookup.respond(503)
            fallback = respx.get(f"http://ip-api.com/json/{other_ip}")
            if case == "asn":
                fallback.respond(json={
                    "status": "success", "query": other_ip, "countryCode": cc,
                    "as": "AS64501 Secondary Network", "org": "Secondary Network",
                })
            else:
                fallback.respond(503)
        else:
            lookup.respond(json={
                "ip": other_ip, "location": {"country_code": cc},
                "asn": {"asn": 64500, "org": "Secondary Network"},
            })

    report = await NetworkProbe().probe_domain_routing_consistency(None, ippure, auth, api, chatgpt)
    assert report.status is expected
    assert report.distinct_countries == countries
    assert report.distinct_asns == asns
    first, second, third = report.observations
    assert [first.domain, second.domain, third.domain] == ["auth.openai.com", "api.openai.com", "chatgpt.com"]
    assert (first.asn, first.as_org, first.country_code) == (ippure.asn, ippure.as_org, ippure.country_code)
    assert (first.cf_ray, first.cf_mitigated, first.edge_pop) == ("123-SJC", "challenge", "IAD")
    assert first.gateway_status is GatewayStatus.CF_CHALLENGED
    if case in {"same", "partial"}:
        assert report.distinct_ips == [primary_ip]
        assert len(respx.calls) == 3
    else:
        assert report.distinct_ips == [other_ip, primary_ip]
        assert lookup.call_count == 1
        if case in {"asn", "ips_without_asn"}:
            assert fallback.call_count == 1
        if case != "ips_without_asn":
            assert second.as_org == third.as_org == "Secondary Network"
    if case == "partial":
        assert third.egress_ip is None and "ConnectTimeout" in third.error
    if expected is RoutingConsistencyStatus.SPLIT_ROUTING_HIGH_RISK:
        assert report.warning_code == "SPLIT_ROUTING_HIGH_RISK"
        assert len(report.mismatch_reasons) == 1
    else:
        assert report.warning_code is None and report.mismatch_reasons == []


@respx.mock
async def test_full_probe_events_and_save_ip_probe(
    tmp_storage: StorageManager, event_bus: EventBus, monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = NetworkProbe(event_bus)
    monkeypatch.setattr(probe.proxy_detector, "detect", lambda _: ProxyDetectResult(
        routing_mode=RoutingMode.MANUAL_PROXY, proxy_url="http://user:secret@localhost:7890",
    ))
    respx.get(IPPURE_URL).respond(json={
        "ip": "203.0.113.5", "score": 18, "isResidential": True, "isBroadcast": False,
    })
    respx.get(OPENAI_MODELS_URL).respond(401)
    respx.head(CHATGPT_URL).respond(200)
    auth = respx.head(AUTH_OPENAI_URL).respond(403, headers={"cf-mitigated": "challenge"})
    respx.get(IPIFY_URL).respond(json={"ip": "198.51.100.4"})
    for domain in ("auth.openai.com", "api.openai.com", "chatgpt.com"):
        respx.get(f"https://{domain}/cdn-cgi/trace").respond(text="ip=203.0.113.5\nloc=US\n")

    report = await probe.run_full_probe(run_id="test-run")
    assert auth.called and "authorization" not in auth.calls.last.request.headers
    assert report.auth_gateway.status is GatewayStatus.CF_CHALLENGED
    assert report.auth_gateway.cf_mitigated == "challenge"
    assert report.domain_routing.status is RoutingConsistencyStatus.CONSISTENT
    assert report.ip_composite_score == 87
    assert report.proxy_info.proxy_url == "http://localhost:7890"
    assert report.dual_channel.proxy_effective is True
    async with asyncio.timeout(1):
        stream = event_bus.subscribe("test-run")
        try:
            events = [await anext(stream) for _ in range(4)]
        finally:
            await stream.aclose()
    assert [event.event for event in events] == ["network.progress"] * 3 + ["network.completed"]
    assert NetworkProbeReport.model_validate(events[-1].payload) == report
    await tmp_storage.save_ip_probe(report)
    async with aiosqlite.connect(tmp_storage.db_path) as db:
        async with db.execute("PRAGMA journal_mode") as cursor:
            assert await cursor.fetchone() == ("wal",)
        async with db.execute("""
            SELECT ip, purity_score, data_source, proxy_effective, gateway_status, payload_json
            FROM ip_probes
        """) as query:
            row = await query.fetchone()
    assert row[:5] == ("203.0.113.5", 82, "ippure_api", 1, "clean")
    assert NetworkProbeReport.model_validate_json(row[5]) == report


async def test_storage_run_update_baselines_and_metadata(tmp_storage: StorageManager) -> None:
    validator = ValidatorResult(validator_id="ast", validator_type="ast_check", passed=True, score=100)
    case = CaseResult(
        case_id="c", title="Case", category="code", status="passed", score=75,
        input_tokens=100, cached_input_tokens=30, output_tokens=25, validator_results=[validator],
    )
    benchmark = BenchmarkReport(
        suite_id="suite", tier="lite", codex_model="model", weighted_score=75,
        median_case_duration_ms=240, case_results=[case],
    )
    scores = SanityScoreResult(
        sanity_score=81, grade="A", confidence=0.9, benchmark_component=70,
        ip_component=88, latency_component=84, attribution_code=AttributionCode.HEALTHY_FULL_POWER,
        attribution_title="Healthy", attribution_detail="All signals available", baseline=BaselineComparison(),
    )
    record = DiagnosticRunRecord(
        run_id="r", status="completed", tier="lite", benchmark_report=benchmark, sanity_result=scores,
    )
    await tmp_storage.save_run(record)
    await tmp_storage.save_run(DiagnosticRunRecord(
        run_id="low", tier="lite", status="completed",
        benchmark_report=benchmark.model_copy(update={"weighted_score": 49, "case_results": []}),
    ))
    await tmp_storage.save_run(DiagnosticRunRecord(
        run_id="running", tier="lite", status="running",
        benchmark_report=benchmark.model_copy(update={"weighted_score": 90, "case_results": []}),
    ))
    assert await tmp_storage.get_run("r") == record
    summaries, count = await tmp_storage.list_runs("lite")
    assert count == 3
    summary = next(item for item in summaries if item["run_id"] == "r")
    assert {key: summary[key] for key in (
        "suite_id", "codex_model", "sanity_score", "ip_score", "bench_score", "latency_score",
        "median_case_duration_ms", "attribution_code",
    )} == {
        "suite_id": "suite", "codex_model": "model", "sanity_score": 81, "ip_score": 88,
        "bench_score": 75, "latency_score": 84, "median_case_duration_ms": 240,
        "attribution_code": "HEALTHY_FULL_POWER",
    }
    assert await tmp_storage.get_baseline_samples("lite", "model") == [
        {"bench_score": 75.0, "median_case_duration_ms": 240.0}
    ]
    assert await tmp_storage.get_baseline_samples("lite") == await tmp_storage.get_baseline_samples("lite", "model")
    async with aiosqlite.connect(tmp_storage.db_path) as db:
        [(tokens, validators)] = await db.execute_fetchall(
            "SELECT total_tokens, validators_json FROM case_results WHERE run_id = 'r'"
        )
        assert tokens == 125
        assert json.loads(validators) == [validator.model_dump(mode="json")]

    updated = record.model_copy(update={"benchmark_report": benchmark.model_copy(update={"case_results": []})})
    await tmp_storage.save_run(updated)
    assert await tmp_storage.get_run("r") == updated
    page, count = await tmp_storage.list_runs("lite", limit=1, offset=1)
    assert len(page) == 1 and count == 3
    async with aiosqlite.connect(tmp_storage.db_path) as db:
        assert await db.execute_fetchall("SELECT run_id FROM case_results") == []

    suite_file = tmp_storage.db_path.with_name("custom.yml")
    await tmp_storage.upsert_custom_suite_meta("suite", "One", suite_file, {"some": "data"})
    first, = await tmp_storage.list_custom_suite_metas()
    await tmp_storage.upsert_custom_suite_meta("suite", "Two", suite_file, {"some": "other data"})
    second, = await tmp_storage.list_custom_suite_metas()
    assert (second["created_at"], second["name"], second["metadata"]) == (
        first["created_at"], "Two", {"some": "other data"},
    )
    await tmp_storage.delete_custom_suite_meta("suite")
    assert await tmp_storage.list_custom_suite_metas() == []

    event = SnifferMetricEvent(mode="test", path="/v1/responses", anomaly_flags=["example"])
    await tmp_storage.save_sniffer_event(event)
    assert await tmp_storage.list_sniffer_events() == [event]


async def test_nested_benchmark_cases_survive_reload_and_resave(tmp_storage: StorageManager) -> None:
    case = CaseResult(case_id="c", title="Case", category="code", status="passed", score=75)
    record = DiagnosticRunRecord(
        run_id="r", status="completed", tier="lite",
        benchmark_report=BenchmarkReport(suite_id="suite", tier="lite", case_results=[case]),
    )
    await tmp_storage.save_run(record)
    reloaded = await tmp_storage.get_run("r")
    assert reloaded is not None
    assert reloaded == record
    await tmp_storage.save_run(reloaded)
    async with aiosqlite.connect(tmp_storage.db_path) as db:
        assert await db.execute_fetchall("SELECT run_id, case_id FROM case_results") == [("r", "c")]


async def test_load_legacy_network_report(tmp_storage: StorageManager) -> None:
    payload = json.dumps({
        "run_id": "legacy", "tier": "lite", "status": "completed", "score_result": None,
        "network_report": {
            "proxy_info": {"routing_mode": "direct"},
            "ippure": {
                "ip": "203.0.113.5", "fraud_score": 5, "purity_score": 95, "risk_level": "safe",
                "ip_type": "residential", "data_source": "ippure",
            },
            "dual_channel": {},
            "api_gateway": {"url": OPENAI_MODELS_URL, "status": "clean"},
            "chatgpt_gateway": {"url": CHATGPT_URL, "method": "HEAD", "status": "clean"},
            "ip_composite_score": 95,
        },
    })
    async with aiosqlite.connect(tmp_storage.db_path) as db:
        await db.execute(
            "INSERT INTO diagnostic_runs (run_id, payload_json) VALUES (?, ?)", ("legacy", payload)
        )
        await db.commit()
    record = await tmp_storage.get_run("legacy")
    assert record is not None
    assert record.network_report is not None
    assert record.network_report.ippure.ip_type is IPType.RESIDENTIAL_ISP
    assert record.network_report.ippure.data_source is DataSourceType.IPPURE_API
    assert record.network_report.ip_composite_score == 95
    assert record.network_report.auth_gateway is None
    assert record.network_report.domain_routing is None
    assert record.network_report.api_gateway.cf_mitigated is None


async def test_event_bus_replays_latest_and_drops_oldest_live(event_bus: EventBus) -> None:
    for seq in range(305):
        await event_bus.publish("tick", {"index": seq}, "run")
    stream = event_bus.subscribe("run", last_seq=0)
    async with asyncio.timeout(1):
        try:
            assert (await anext(stream)).seq == 6
            for _ in range(305):
                await event_bus.publish("tick", {}, "run")
            replay = [await anext(stream) for _ in range(299)]
            assert replay[-1].seq == 305
            assert (await anext(stream)).seq == 311
        finally:
            await stream.aclose()
        global_stream = event_bus.subscribe()
        try:
            assert (await anext(global_stream)).seq == 411
        finally:
            await global_stream.aclose()


async def test_event_log_resume_boundary(event_bus: EventBus) -> None:
    old = await event_bus.log("info", "test", "already received", "run")
    replay = await event_bus.log("info", "test", "replayed", "run")
    stream = event_bus.subscribe("run", last_seq=old.seq)
    async with asyncio.timeout(1):
        try:
            assert await anext(stream) == replay
            live = await event_bus.log("info", "test", "live", "run")
            assert await anext(stream) == live
        finally:
            await stream.aclose()
    assert live.event == "log.line"
    assert live.payload == {"level": "info", "module": "test", "message": "live"}


async def test_suite_validator_discriminators_and_required_fields() -> None:
    suite = BenchmarkSuite.model_validate({
        "id": "lite", "name": "Lite suite", "description": "Example benchmark", "tier": "lite",
        "metadata": {"estimated_tokens": 100, "estimated_duration_sec": 30, "detection_confidence": 0.99},
        "cases": [{
            "id": "case", "title": "Example case", "category": "example", "prompt": "Produce JSON",
            "validators": [
                {"type": kind, "id": kind, "config": {}, "required": True}
                for kind in ("ast_check", "unit_test", "format_check", "sandbox_state")
            ],
        }],
    })
    assert (suite.schema_version, suite.author) == ("1.0", "SanityCheck")
    assert BenchmarkSuite.model_validate_json(suite.model_dump_json()) == suite
    case, = suite.cases
    assert (case.timeout_sec, case.sandbox_mode) == (90, "workspace-write")
    ast, unit_test, formatting, sandbox = case.validators
    assert ast.config.target_file == "__stdout__"
    assert unit_test.config.timeout_sec == 15
    assert formatting.config.target == "agent_message"
    assert sandbox.config.file_content_assertions == []
    bad = suite.model_dump()
    del bad["cases"][0]["validators"][0]["required"]
    with pytest.raises(ValidationError, match="required"):
        BenchmarkSuite.model_validate(bad)
    bad = suite.model_dump()
    bad["metadata"]["detection_confidence"] = 1.0
    with pytest.raises(ValidationError, match="detection_confidence"):
        BenchmarkSuite.model_validate(bad)

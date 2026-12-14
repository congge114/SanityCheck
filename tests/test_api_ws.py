from __future__ import annotations

import asyncio
import json
import platform
import socket
import sys
import time
import warnings
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
import yaml

# Recent Starlette releases prefer httpx2 for TestClient. Keep exercising the
# supported httpx fallback without changing this project's dependency ranges.
with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message=r"Using `httpx` with `starlette.testclient` is deprecated;.*")
    from fastapi.testclient import TestClient

from api import routes as api_routes, ws as ws_routes
from app import create_app
from core.models import (
    AgentId, DataSourceType, DualChannelComparison, GatewayProbeResult, GatewayStatus, IPPureInfo,
    IPType, NetworkProbeReport, ProxyDetectResult, RoutingMode,
)
from probe.codex_runner import CodexCLIInfo, CodexRunner, CodexTurnOutput, EventCallback, SandboxMode
from probe.network import NetworkProbe


class FakeNetworkProbe(NetworkProbe):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str | None, bool, str | None]] = []
        self.release = asyncio.Event()

    async def run_full_probe(
        self, proxy_override: str | None = None, force_refresh: bool = False, run_id: str | None = None,
        target_agent: AgentId = "codex", custom_base_url: str | None = None,
    ) -> NetworkProbeReport:
        self.calls.append((proxy_override, force_refresh, run_id))
        gateway = GatewayProbeResult(
            url="https://api.openai.com/v1/models", status=GatewayStatus.CLEAN, http_status=401,
            total_ms=190, ttfb_ms=150,
        )
        report = NetworkProbeReport(
            proxy_info=ProxyDetectResult(routing_mode=RoutingMode.DIRECT),
            ippure=IPPureInfo(
                ip="203.0.113.10", fraud_score=5, purity_score=95, risk_level="safe",
                ip_type=IPType.RESIDENTIAL_ISP, is_native=True, data_source=DataSourceType.IPPURE_API,
            ),
            dual_channel=DualChannelComparison(direct_ip="203.0.113.10"),
            api_gateway=gateway, chatgpt_gateway=gateway, ip_composite_score=100,
            target_agent=target_agent, vendor_gateway=gateway,
        )
        assert self.event_bus is not None
        await self.event_bus.publish("network.progress", {"stage": "probe"}, run_id)
        if run_id is not None:
            await self.release.wait()
        await self.event_bus.publish("network.completed", report.model_dump(mode="json"), run_id)
        return report


class FakeCodexRunner(CodexRunner):
    def __init__(self) -> None:
        super().__init__()
        self.cli_info = CodexCLIInfo(binary=Path(sys.executable), version="codex-test")
        self.turns = 0
        self.model_calls: list[tuple[str | None, str | None]] = []
        self.weak_output = False

    async def execute_turn(
        self, prompt: str, sandbox_dir: Path, sandbox_mode: SandboxMode = "workspace-write", *,
        codex_model: str | None = None, thread_id: str | None = None, timeout_sec: float = 90,
        cancel_event: asyncio.Event | None = None, on_event: EventCallback | None = None,
        reasoning_effort: str | None = None,
    ) -> CodexTurnOutput:
        self.turns += 1
        self.model_calls.append((codex_model, reasoning_effort))
        if "merge_intervals" in prompt:
            (sandbox_dir / "solution.py").write_text(
                "def merge_intervals(intervals):\n"
                "    result = []\n"
                "    for start, end in sorted(intervals):\n"
                "        if result and start <= result[-1][1]:\n"
                "            result[-1][1] = max(result[-1][1], end)\n"
                "        else:\n"
                "            result.append([start, end])\n"
                "    return result\n",
                encoding="utf-8",
            )
            message = "{}"
        elif "a = [1, 2]" in prompt:
            message = "406"
        else:
            message = '{"subtotal_cents":795,"discount_cents":60,"shipping_cents":0,"total_cents":735}'
        if self.weak_output:
            message = "incomplete answer"
        if on_event is not None:
            await on_event({"type": "item.completed", "item": {"type": "agent_message", "text": message}})
        return CodexTurnOutput(
            exit_code=0, thread_id="codex-test-thread", agent_message=message,
            input_tokens=20, cached_input_tokens=5, output_tokens=10, reasoning_events_count=1,
        )


@pytest.fixture
def codex_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    return home


@pytest.fixture
def api_client(tmp_path: Path, codex_home: Path):
    network = FakeNetworkProbe()
    codex = FakeCodexRunner()
    app = create_app(tmp_path / "api-data", codex_runner=codex, network_probe=network)
    with TestClient(app) as client:
        assert client.put("/api/config", json={"notifications_enabled": False}).status_code == 200
        yield client, network, codex


def test_health_config_suites_templates_and_custom_crud(api_client) -> None:
    client, _, _ = api_client
    from core.version import APP_VERSION

    assert client.put("/api/config", json={"proxy_override": "http://127.0.0.1:7890"}).status_code == 200
    assert client.app.version == APP_VERSION
    assert client.get("/api/update/status").json()["current_version"] == APP_VERSION
    assert client.get("/api/health").json() == {
        "status": "ok", "version": APP_VERSION, "os": platform.system(), "arch": platform.machine(),
        "codex_found": True, "codex_path": sys.executable, "codex_version": "codex-test",
        "current_model": None, "current_reasoning_effort": None, "model_provider": None,
        "routing_mode": "manual_proxy", "active_run_id": None, "sniffer_running": False,
    }
    assert client.put("/api/config", json={"codex_model": "test-model"}).json()["codex_model"] == "test-model"
    assert client.get("/api/config").json()["notifications_enabled"] is False
    assert client.put("/api/config", json={"sniffer_port": -1}).status_code == 422
    assert [suite["id"] for suite in client.get("/api/suites").json()] == ["lite", "standard", "deep", "frontier", "ultra", "codex_suite", "claude_suite", "gemini_suite", "openai_api_suite"]
    assert all("vendor_id" not in suite and "capability_band" not in suite and "model_track" not in suite for suite in client.get("/api/suites").json())
    assert client.get("/api/suites/deep").json()["tier"] == "deep"
    assert client.get("/api/suites/missing").status_code == 404
    assert client.delete("/api/suites/lite").status_code == 403

    for form in ("yaml", "json"):
        reply = client.get(f"/api/suites/template?format={form}")
        assert reply.status_code == 200
        assert f"template.{form}" in reply.headers["content-disposition"]
        template = yaml.safe_load(reply.text)
        assert template["tier"] == "custom"
        template["id"] = f"example-{form}"
        payload = yaml.safe_dump(template) if form == "yaml" else json.dumps(template)
        upload = client.post("/api/suites/import", files={"file": (f"example.{form}", payload)})
        assert upload.status_code == 201, upload.text
        assert client.get(f"/api/suites/example-{form}").json()["id"] == template["id"]
        assert client.delete(f"/api/suites/example-{form}").status_code == 204
        assert client.get(f"/api/suites/example-{form}").status_code == 404
    assert client.post("/api/suites/import", files={"file": ("invalid.yaml", "{}")}).status_code == 422


def test_vendors_registry_and_detection(api_client) -> None:
    client, _, _ = api_client
    response = client.get("/api/vendors")
    assert response.status_code == 200
    body = response.json()
    assert len(body["vendors"]) == 13 and body["detected"] is None
    assert len(body["model_tracks"]) == 14
    assert {vendor["vendor_id"] for vendor in body["vendors"]} == {
        "openai", "anthropic", "google", "deepseek", "qwen", "glm", "kimi", "minimax",
        "doubao", "xai", "mistral", "meta", "generic",
    }
    model = client.get("/api/vendors", params={"model": "Pro/deepseek-ai/DeepSeek-R1", "agent_id": "codex"})
    assert model.status_code == 200
    detected = model.json()["detected"]
    assert (detected["vendor_id"], detected["matched_by"], detected["model_family"]) == (
        "deepseek", "model", "deepseek_reasoning",
    )
    manual = client.get("/api/vendors", params={"vendor_id": "kimi", "model": "gpt-5.4"})
    assert manual.status_code == 200
    assert manual.json()["detected"]["vendor_id"] == "kimi" and manual.json()["detected"]["matched_by"] == "manual"
    assert client.get("/api/vendors", params={"vendor_id": "unknown"}).status_code == 422


def test_fused_vendor_suites_and_standards(api_client) -> None:
    client, _, _ = api_client
    for params, vendor in (
        ({"vendor_id": "deepseek"}, "deepseek"),
        ({"model": "glm-4.7", "agent_id": "codex"}, "glm"),
        ({"vendor_id": "auto", "agent_id": "gemini_cli"}, "google"),
        ({"vendor_id": "auto", "agent_id": "openai_api"}, "generic"),
        ({"vendor_id": "qwen", "model": "glm-4.7"}, "qwen"),
    ):
        response = client.get("/api/suites", params=params)
        assert response.status_code == 200
        suite_list = response.json()
        assert [suite["id"] for suite in suite_list] == [f"{vendor}_{tier}" for tier in ("lite", "standard", "deep", "ultra")]
        assert [len(suite["cases"]) for suite in suite_list] == [2, 4, 6, 8]
        assert all(suite["vendor_id"] == vendor for suite in suite_list)
    assert client.get("/api/suites", params={"vendor_id": "unknown"}).status_code == 422
    detail = client.get("/api/suites/deepseek_standard")
    assert detail.status_code == 200 and len(detail.json()["cases"]) == 4
    assert client.delete("/api/suites/deepseek_standard").status_code == 403
    assert client.get("/api/suites/vendor_cases").status_code == 404
    assert client.delete("/api/suites/vendor_cases").status_code == 403
    assert client.get("/api/suites/tier_cases").status_code == 404
    assert client.delete("/api/suites/tier_cases").status_code == 403
    for params, expected_prefix, expected_band, expected_track in (
        ({"model": "gpt-5.6-luna", "agent_id": "codex", "capability_band": "auto"}, "model_gpt_5_6_luna", "fast", "gpt_5_6_luna"),
        ({"model": "gpt-6.1-luna", "agent_id": "codex", "capability_band": "auto"}, "model_gpt_6_1_luna", "fast", "gpt_6_1_luna"),
        ({"model": "gpt-6.1-terra", "agent_id": "codex", "capability_band": "auto"}, "model_gpt_6_1_terra", "balanced", "gpt_6_1_terra"),
        ({"model": "gpt-6.1-sol", "agent_id": "codex", "capability_band": "auto"}, "model_gpt_6_1_sol", "flagship", "gpt_6_1_sol"),
        ({"model": "gpt-6.2-sol", "agent_id": "codex", "capability_band": "auto"}, "model_gpt_6_2_sol", "flagship", "gpt_6_2_sol"),
        ({"model": "gpt-6.2-astra", "agent_id": "codex", "capability_band": "auto"}, "model_gpt_6_2_astra", "apex", "gpt_6_2_astra"),
        ({"model": "gpt-6.3-astra", "agent_id": "codex", "capability_band": "auto"}, "model_gpt_6_3_astra", "apex", "gpt_6_3_astra"),
        ({"model": "openai/gpt-6.3-astra-xhigh", "agent_id": "codex", "capability_band": "auto"}, "model_gpt_6_3_astra", "apex", "gpt_6_3_astra"),
        ({"model": "claude-fable-5-2", "capability_band": "auto"}, "model_claude_fable_5_2", "apex", "claude_fable_5_2"),
        ({"model": "gemini-4-neon-high", "capability_band": "auto"}, "model_gemini_4_neon", "apex", "gemini_4_neon"),
        ({"model": "gemini-4-carbon-xhigh", "capability_band": "auto"}, "model_gemini_4_carbon", "apex", "gemini_4_carbon"),
        ({"model": "gemini-4-hydrogen", "capability_band": "auto"}, "model_gemini_4_hydrogen", "balanced", "gemini_4_hydrogen"),
        ({"model": "deepseek-v4-pro", "agent_id": "deepseek_harness", "capability_band": "auto"}, "model_deepseek_v4_pro", "balanced", "deepseek_v4_pro"),
        ({"model": "deepseek-flash", "agent_id": "deepseek_harness", "capability_band": "auto"}, "model_deepseek_v4_1_flash", "fast", "deepseek_v4_1_flash"),
        # Unlisted models fall back seamlessly to 4-band vendor suites.
        ({"model": "o4-mini", "agent_id": "codex", "capability_band": "auto"}, "openai_fast", "fast", None),
        ({"model": "deepseek-r1", "capability_band": "auto"}, "deepseek_flagship", "flagship", None),
        # Manual cross-model & cross-band overrides.
        ({"model": "gpt-6.1-luna", "agent_id": "codex", "capability_band": "flagship"}, "openai_flagship", "flagship", None),
        ({"model": "gpt-6.1-luna", "agent_id": "codex", "model_track": "gpt_6_2_sol"}, "model_gpt_6_2_sol", "flagship", "gpt_6_2_sol"),
        ({"model": "gpt-6.1-luna", "agent_id": "codex", "model_track": "gpt_6_2_astra"}, "model_gpt_6_2_astra", "apex", "gpt_6_2_astra"),
        ({"model": "gpt-6.1-luna", "agent_id": "codex", "model_track": "gpt_6_3_astra"}, "model_gpt_6_3_astra", "apex", "gpt_6_3_astra"),
    ):
        band_resp = client.get("/api/suites", params=params)
        assert band_resp.status_code == 200
        band_suites = band_resp.json()
        assert [s["id"] for s in band_suites] == [f"{expected_prefix}_{t}" for t in ("lite", "standard", "deep", "ultra")]
        assert all(s["capability_band"] == expected_band for s in band_suites)
        if expected_track is None:
            assert all("model_track" not in s for s in band_suites)
        else:
            assert all(s["model_track"] == expected_track for s in band_suites)
    assert client.get("/api/suites", params={"model_track": "unknown_track"}).status_code == 422
    assert client.delete("/api/suites/openai_fast_standard").status_code == 403
    assert client.delete("/api/suites/openai_apex_standard").status_code == 403
    assert client.delete("/api/suites/model_gpt_6_2_astra_standard").status_code == 403
    assert client.delete("/api/suites/model_gpt_6_3_astra_standard").status_code == 403
    standards = client.get("/api/standards", params={"model": "deepseek-r1", "agent_id": "codex"})
    assert standards.status_code == 200
    assert standards.json()["detected_vendor"]["vendor_id"] == "deepseek"
    assert standards.json()["resolved"]["vendor_family"] == "deepseek_reasoning"
    assert client.get("/api/standards").json()["detected_vendor"] is None


def test_dashboard_static_files(api_client) -> None:
    client, _, _ = api_client
    for url, markers in (
        ("/", ("SanityCheck", "多域名分流一致性", "认证缓存体检", "疑似跳过思考", "筛选历史软件",
               "四维降智雷达", "双强度梯度校验", "suite-standard-table", 'list="relay-model-presets"',
               'id="relay-model-presets"', 'class="vendor-bar"', 'x-model="vendorOverride"', 'x-model="bandOverride"')),
        ("/static/app.js", ("/ws/events", "/api/codex/auth/status", "/api/codex/auth/reset", 'vision_captcha: "VIS"',
                            "/api/agents", "/api/standards", "effort_gradient_check", "effort_gradient.phase", 'type: "radar"',
                            "/api/vendors", "vendorOverride", "bandOverride", "FUSED_TIER_LABELS", "CAPABILITY_BAND_SHORT")),
        ("/static/styles.css", (".app-shell", ".domain-routing", ".auth-cache-card", ".agent-switch",
                               ".dimension-layout", ".standard-preview", ".gradient-result", ".vendor-bar")),
        ("/static/vendor/chart.umd.min.js", ("Chart.js v4.4.9",)),
        ("/static/vendor/alpine.min.js", ("3.14.9",)),
    ):
        response = client.get(url)
        assert response.status_code == 200
        assert all(marker in response.text for marker in markers)


def test_relay_model_runs_fused_suite_and_persists_history(api_client) -> None:
    client, network, runner = api_client
    model = "Pro/deepseek-ai/DeepSeek-R1"
    listing = client.get("/api/suites", params={"model": model, "agent_id": "codex"})
    assert listing.status_code == 200, listing.text
    suite = next(suite for suite in listing.json() if suite["id"] == "deepseek_lite")
    assert len(suite["cases"]) == 2

    start = client.post("/api/diagnostics/run", json={
        "suite_id": suite["id"], "codex_model": model, "agent_id": "codex", "run_network": False,
    })
    assert start.status_code == 202, start.text
    run_id = start.json()["run_id"]
    with client.websocket_connect(f"/ws/events?run_id={run_id}") as ws:
        for _ in range(20):
            event = ws.receive_json()
            if event["event"] == "run.completed":
                completed = event["payload"]
                break
        else:
            pytest.fail("The fused relay diagnostic never sent a completion event")

    response = client.get(f"/api/diagnostics/{run_id}")
    assert response.status_code == 200, response.text
    record = response.json()
    assert record == completed
    assert (record["status"], record["suite_id"], record["tier"]) == ("completed", "deepseek_lite", "lite")
    assert len(record["benchmark_report"]["case_results"]) == 2
    assert runner.model_calls == [(model, None)] * 2
    assert not network.calls

    history = client.get("/api/history", params={"agent_id": "codex", "tier": "lite", "model": model})
    assert history.status_code == 200, history.text
    page = history.json()
    assert page["total"] == 1
    assert [(row["run_id"], row["suite_id"], row["tier"], row["codex_model"]) for row in page["runs"]] == [
        (run_id, "deepseek_lite", "lite", model),
    ]


def test_config_validates_and_persists_case_timeout_multiplier(api_client) -> None:
    client, _, _ = api_client
    assert client.get("/api/config").json()["case_timeout_multiplier"] == 1.0
    for multiplier in (0.5, 1.5, 4.0):
        response = client.put("/api/config", json={"case_timeout_multiplier": multiplier})
        assert response.status_code == 200 and response.json()["case_timeout_multiplier"] == multiplier
        assert client.get("/api/config").json()["case_timeout_multiplier"] == multiplier
    for invalid in (0.1, 10):
        assert client.put("/api/config", json={"case_timeout_multiplier": invalid}).status_code == 422
    assert client.get("/api/config").json()["case_timeout_multiplier"] == 4.0


def test_multi_agent_routes_and_config_never_return_key(api_client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, network, _ = api_client
    actual_factory = api_routes.create_runner

    class FakeClaude(FakeCodexRunner):
        agent_id = "claude_code"
        display_name = "Claude Code"
        supports_reasoning_effort = False

    claude = FakeClaude()

    def factory(agent_id, settings):
        if agent_id == "claude_code":
            return claude
        if agent_id == "gemini_cli":
            runner = actual_factory(agent_id, settings)
            runner.cli_info = CodexCLIInfo(error="Fixture: Gemini is unavailable")
            return runner
        return actual_factory(agent_id, settings)

    monkeypatch.setattr(api_routes, "create_runner", factory)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    directory = tmp_path / ".claude"
    directory.mkdir()
    (directory / "settings.json").write_text('{"model":"test-claude","apiKey":"fake-other-secret"}', encoding="utf-8")
    monkeypatch.delenv("SANITYCHECK_API_FIXTURE", raising=False)
    assert client.put("/api/config", json={"openai_api_key_env": "SANITYCHECK_API_FIXTURE"}).status_code == 200
    rows = {row["agent_id"]: row for row in client.get("/api/agents").json()}
    assert list(rows) == ["codex", "claude_code", "gemini_cli", "deepseek_harness", "openai_api"]
    assert rows["claude_code"]["available"] and not rows["claude_code"]["supports_reasoning_effort"]
    assert not rows["gemini_cli"]["available"] and not rows["openai_api"]["available"]

    key = "fake-configuration-api-key"
    for patch, expected in [
        ({"openai_api_key": key}, True), ({"openai_api_key": None}, True), ({"openai_api_key": ""}, False),
    ]:
        for response in (client.put("/api/config", json=patch), client.get("/api/config")):
            assert response.status_code == 200
            assert "openai_api_key" not in response.json() and key not in response.text
            assert response.json()["openai_api_key_set"] is expected
        api_status = next(item for item in client.get("/api/agents").json() if item["agent_id"] == "openai_api")
        assert api_status["available"] is expected and api_status["binary_path"] is None
    invalid = client.put("/api/config", json={"openai_api_key": "invalid private key"})
    assert invalid.status_code == 422 and "invalid private key" not in invalid.text
    found = client.get("/api/agents/claude_code/models")
    assert found.json()["current_model"] == "test-claude" and "fake-other-secret" not in found.text
    assert client.get("/api/agents/codex/models").json() == client.get("/api/codex/models").json()

    assert client.portal is not None
    client.portal.call(network.release.set)
    response = client.post("/api/diagnostics/run", json={"suite_id": "lite", "agent_id": "claude_code"})
    assert response.status_code == 202
    record = response.json()
    assert record["agent_id"] == "claude_code" and record["codex_model"] == "test-claude"
    with client.websocket_connect(f"/ws/events?run_id={record['run_id']}") as ws:
        for _ in range(16):
            event = ws.receive_json()
            if event["event"] == "run.completed":
                break
        else:
            pytest.fail("Claude diagnostic did not complete")
    completed = event["payload"]
    assert completed["status"] == "completed" and completed["network_report"]["target_agent"] == "claude_code"
    assert completed["benchmark_report"]["agent_id"] == "claude_code"
    assert completed["benchmark_report"]["passed_cases"] == 3
    assert client.get("/api/history").json()["total"] == 1
    assert client.get("/api/history?agent_id=codex").json()["total"] == 0
    assert client.get("/api/history?agent_id=claude_code").json()["runs"][0]["agent_id"] == "claude_code"
    assert client.get("/api/baseline?tier=lite&agent_id=claude_code").json()["sample_count"] == 1
    assert client.get("/api/baseline?tier=lite").json()["sample_count"] == 0


@respx.mock
def test_profiles_judge_and_cross_run_compare(api_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _, _ = api_client
    key = "synthetic-private-rubric-key"
    monkeypatch.setattr("probe.llm_judge.ProxyDetector.detect", lambda *_: ProxyDetectResult(routing_mode=RoutingMode.DIRECT))
    url = "https://api.openai.com/v1/chat/completions"

    def answer(request):
        assert request.headers["Authorization"] == f"Bearer {key}"
        assert key.encode() not in request.content
        rubric_id = "connection" if b"Structured output check" in request.content else "architecture"
        text = json.dumps({
            "items": [{"id": rubric_id, "points": 2, "evidence": "agent message", "reason": key}],
            "cheating_suspected": False,
        })
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})

    respx.post(url).mock(side_effect=answer)
    assert {item["id"] for item in client.get("/api/profiles").json()} == {
        "flagship_reasoning", "balanced_coding", "fast_lightweight",
    }
    configured = client.put("/api/config", json={"judge_api_key": key, "judge_model": "same-judge"})
    assert configured.status_code == 200 and configured.json()["judge_api_key_set"]
    for response in (configured, client.get("/api/config")):
        assert "judge_api_key" not in response.json() and key not in response.text
    assert client.put("/api/config", json={"judge_api_key": None}).json()["judge_api_key_set"]
    assert client.post("/api/judge/test").json() == {"ok": True}

    payload = {
        "id": "review", "name": "Rubric test", "description": "Local plus judge", "tier": "custom",
        "metadata": {"estimated_tokens": 100, "estimated_duration_sec": 1},
        "cases": [{
            "id": "audited", "title": "Audited", "category": "reasoning", "prompt": "return a result",
            "validators": [
                {"type": "format_check", "id": "anchor", "required": True,
                 "config": {"must_match_regex": ["^never returned$"]}},
                {"type": "llm_judge", "id": "review", "config": {
                    "rubric": [{"id": "architecture", "title": "Architecture", "criteria": "Cite concrete evidence"}],
                }},
            ],
        }],
    }
    assert client.post("/api/suites/import", files={"file": ("review.json", json.dumps(payload))}).status_code == 201
    service = client.app.state.services
    assert client.portal is not None

    async def wait_until_finished() -> None:
        if service._active is not None:
            await service._active.task

    def run(suite_id: str, judge: bool) -> dict[str, Any]:
        response = client.post("/api/diagnostics/run", json={
            "suite_id": suite_id, "run_network": False, "codex_model": "same-judge", "enable_judge": judge,
            "model_profile": "fast_lightweight",
        })
        assert response.status_code == 202
        with client.websocket_connect(f"/ws/events?run_id={response.json()['run_id']}") as ws:
            for _ in range(30):
                message = ws.receive_json()
                assert key not in json.dumps(message)
                if message["event"] == "run.completed":
                    break
            else:
                pytest.fail("Diagnostic did not complete")
        client.portal.call(wait_until_finished)
        return message["payload"]

    audited, lite = run("review", True), run("lite", False)
    score = audited["sanity_result"]
    assert score["profile_id"] == "fast_lightweight" and score["self_judge_warning"]
    assert (score["deterministic_score"], score["judge_score"]) == (0, 100)
    assert audited["benchmark_report"]["case_results"][0]["score"] <= 40
    assert lite["sanity_result"]["judge_score"] is None
    ids = [audited["run_id"], lite["run_id"]]
    comparison = client.get("/api/compare", params={"run_ids": ",".join(ids)}).json()
    assert [row["run_id"] for row in comparison["runs"]] == ids
    assert [row["suite_id"] for row in comparison["runs"]] == ["review", "lite"]
    assert comparison["runs"][0]["judge_score"] == 100
    matrix = {row["case_id"]: row["scores"] for row in comparison["cases"]}
    assert matrix["audited"][ids[1]] is None
    assert any(row[ids[0]] is None and row[ids[1]] == 100 for row in matrix.values())
    assert client.get("/api/compare", params={"run_ids": f"{ids[0]},{ids[0]}"}).status_code == 422
    assert client.get("/api/compare", params={"run_ids": f"{ids[0]},missing"}).status_code == 404
    assert all(key.encode() not in path.read_bytes() for path in service.storage.db_path.parent.glob("sanitycheck.db*"))
    assert client.put("/api/config", json={"judge_api_key": ""}).json()["judge_api_key_set"] is False


def test_local_auth_cache_status_and_reset(api_client, codex_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _, _ = api_client
    services = client.app.state.services
    invalidation = AsyncMock(wraps=services.invalidate_health_cache)
    monkeypatch.setattr(services, "invalidate_health_cache", invalidation)
    secret = "fake-private-auth-token"
    (codex_home / "auth.json").write_text(secret, encoding="utf-8")
    config = codex_home / "config.toml"
    config.write_text('model = "untouched"\n', encoding="utf-8")
    models = codex_home / "models_cache.json"
    models.write_text('{"models": []}', encoding="utf-8")

    status = client.get("/api/codex/auth/status")
    assert status.status_code == 200 and status.headers["cache-control"] == "no-store"
    assert status.json()["has_auth_cache"] and status.json()["auth_files"][0]["name"] == "auth.json"
    assert secret not in status.text
    denied = client.post("/api/codex/auth/reset", headers={"Origin": "https://example.test"})
    assert denied.status_code == 403 and (codex_home / "auth.json").exists()
    reset = client.post("/api/codex/auth/reset", headers={"Origin": "http://testserver"})
    assert reset.status_code == 200 and reset.headers["cache-control"] == "no-store"
    assert secret not in reset.text
    result = reset.json()
    assert result["relogin_command"] == "codex login" and result["backed_up_files"] == ["auth.json"]
    backup = Path(result["backup_dir"])
    assert backup.parent == services.data_dir / "codex_auth_backups"
    assert (backup / "auth.json").read_text(encoding="utf-8") == secret
    assert not (codex_home / "auth.json").exists()
    assert config.read_text(encoding="utf-8") == 'model = "untouched"\n'
    assert models.read_text(encoding="utf-8") == '{"models": []}'
    assert not client.get("/api/codex/auth/status").json()["has_auth_cache"]
    invalidation.assert_awaited_once()


def test_session_poisoning_requires_consecutive_low_scores_for_same_model(api_client, codex_home: Path) -> None:
    client, network, runner = api_client
    services = client.app.state.services
    assert client.portal is not None
    client.portal.call(network.release.set)
    (codex_home / "auth.json").write_text("fake-session-secret", encoding="utf-8")

    async def finish_active_run() -> None:
        if services._active is not None:
            await services._active.task

    def run(model: str, weak: bool = True) -> dict[str, Any]:
        runner.weak_output = weak
        result = client.post("/api/diagnostics/run", json={"suite_id": "lite", "codex_model": model})
        assert result.status_code == 202
        run_id = result.json()["run_id"]
        with client.websocket_connect(f"/ws/events?run_id={run_id}") as ws:
            for _ in range(16):
                event = ws.receive_json()
                if event["event"] == "run.completed":
                    break
            else:
                pytest.fail("Diagnostic did not complete")
        client.portal.call(finish_active_run)
        assert "fake-session-secret" not in json.dumps(event)
        assert event["payload"]["status"] == "completed"
        assert client.get(f"/api/diagnostics/{run_id}").json() == event["payload"]
        return event["payload"]["sanity_result"]

    assert not run("other-model")["session_poisoning_suspected"]
    first = run("same-model")
    assert first["attribution_code"] == "IP_CLEAN_REASONING_DEGRADED"
    second = run("same-model")
    assert second["session_poisoning_suspected"]
    assert second["attribution_code"] == "SESSION_POISONING_SUSPECTED"
    assert "旧 Session Token 风控标签残留" in second["attribution_title"]
    assert any("codex login" in action for action in second["recommendations"])
    assert not run("same-model", weak=False)["session_poisoning_suspected"]
    after_healthy = run("same-model")
    assert not after_healthy["session_poisoning_suspected"]
    rows = client.portal.call(services.storage.get_recent_completed_runs, 2, "same-model")
    assert [row["bench_score"] for row in rows] == [after_healthy["benchmark_component"], 100]
    assert all(row["ip_score"] == 100 and row["completed_at"] for row in rows)


def test_codex_models_api_health_and_diagnostic_precedence(api_client, codex_home: Path) -> None:
    client, _, runner = api_client
    (codex_home / "config.toml").write_text(
        'model = "codex-current"\nmodel_reasoning_effort = "high"\nmodel_provider = "private"\n'
        'model_catalog_json = "cc-switch-model-catalog.json"\n'
        '[model_providers.private]\napi_key = "sk-secret"\nbase_url = "https://provider-secret.example.test"\n',
        encoding="utf-8",
    )
    (codex_home / "cc-switch-model-catalog.json").write_text(json.dumps({"models": [
        {"slug": "codex-current", "display_name": "Current Codex", "visibility": "hide",
         "supported_reasoning_levels": ["low", "high"]},
        {"slug": "hidden-codex", "visibility": "hide"},
        {"slug": "provider/codex:next", "priority": 1},
    ]}), encoding="utf-8")

    health = client.get("/api/health").json()
    assert health["current_model"] == "codex-current" and health["current_reasoning_effort"] == "high"
    assert health["model_provider"] == "private"
    models = client.get("/api/codex/models").json()
    assert models["source_available"] and models["current_model"] == "codex-current"
    assert models["model_provider"] == "private"
    assert [model["slug"] for model in models["models"]] == ["codex-current", "provider/codex:next"]
    assert models["models"][0]["is_current"] is True
    assert client.get("/api/agents/codex/models").json() == models
    for body in (json.dumps(health), json.dumps(models)):
        assert all(secret not in body for secret in ("sk-secret", "provider-secret.example.test", "model_catalog_json"))

    def run_and_finish(**options: Any) -> dict[str, Any]:
        response = client.post("/api/diagnostics/run", json={"suite_id": "lite", "run_network": False, **options})
        assert response.status_code == 202, response.text
        run = response.json()
        with client.websocket_connect(f"/ws/events?run_id={run['run_id']}") as ws:
            for _ in range(16):
                frame = ws.receive_json()
                if frame["event"] == "run.completed":
                    assert frame["payload"]["status"] == "completed"
                    assert frame["payload"]["codex_model"] == run["codex_model"]
                    return run
        pytest.fail("The diagnostic never sent a completion event")

    automatic = run_and_finish()
    assert automatic["codex_model"] == "codex-current"
    assert runner.model_calls == [("codex-current", "high")] * 3

    assert client.put("/api/config", json={"codex_model": "configured-model"}).status_code == 200
    updated_models = client.get("/api/codex/models").json()
    assert updated_models["configured_model"] == "configured-model"
    assert run_and_finish()["codex_model"] == "configured-model"
    assert runner.model_calls[-3:] == [("configured-model", None)] * 3

    explicit = run_and_finish(codex_model="provider/codex:next", reasoning_effort="xhigh")
    assert explicit["codex_model"] == "provider/codex:next"
    assert runner.model_calls[-3:] == [("provider/codex:next", "xhigh")] * 3

    for run in (automatic, explicit):
        page = client.get("/api/history", params={"tier": "lite", "model": run["codex_model"], "limit": 1}).json()
        assert page["total"] == 1 and [entry["run_id"] for entry in page["runs"]] == [run["run_id"]]
        samples = client.get("/api/baseline", params={"tier": "lite", "model": run["codex_model"]}).json()
        assert samples["sample_count"] == 1

    assert client.get("/api/history", params={"tier": "deep", "model": "codex-current"}).json()["total"] == 0
    assert client.get("/api/history").json()["total"] == 3


@pytest.mark.parametrize(("payload", "error"), [
    ({"codex_model": "--dangerously-bypass-approvals-and-sandbox"}, "Invalid Codex model ID"),
    ({"reasoning_effort": "high'\n"}, "Invalid Codex reasoning effort"),
])
def test_diagnostics_rejects_unsafe_model_options(api_client, payload: dict[str, str], error: str) -> None:
    client, _, runner = api_client
    response = client.post("/api/diagnostics/run", json=payload)
    assert response.status_code == 422 and response.json()["detail"] == error
    assert runner.model_calls == []


def test_health_caches_cli_and_refreshes_after_settings_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    probes = []

    async def detect_cli(self: CodexRunner) -> CodexCLIInfo:
        probes.append(self.override)
        return CodexCLIInfo(binary=Path(self.override or "/codex"), version="codex-test")

    monkeypatch.setattr(CodexRunner, "detect_cli", detect_cli)
    with TestClient(create_app(tmp_path)) as client:
        assert client.get("/api/health").json()["codex_version"] == "codex-test"
        assert client.get("/api/health").json()["codex_found"] is True
        assert probes == [None]
        binary = str(tmp_path / "new-codex")
        client.put("/api/config", json={"codex_binary": binary})
        assert client.get("/api/health").json()["codex_path"] == binary
        assert probes == [None, binary]


def test_network_probe_diagnostic_pipeline_ws_and_history(api_client) -> None:
    client, network, runner = api_client
    probe = client.post("/api/probe/network", json={"force_refresh": True, "proxy_override": "http://example.test:8080"})
    assert probe.status_code == 200 and probe.json()["ippure"]["ip"] == "203.0.113.10"
    assert network.calls[0] == ("http://example.test:8080", True, None)
    start = client.post("/api/diagnostics/run", json={"suite_id": "lite", "codex_model": "mock-codex"})
    assert start.status_code == 202 and start.json()["status"] == "running"
    run_id = start.json()["run_id"]
    assert client.get(f"/api/diagnostics/{run_id}").json()["status"] == "running"
    assert client.get("/api/health").json()["active_run_id"] == run_id
    assert client.post("/api/diagnostics/run", json={"suite_id": "deep"}).status_code == 409
    assert client.post("/api/codex/auth/reset").status_code == 409
    assert client.portal is not None
    with client.websocket_connect(f"/ws/events?run_id={run_id}") as ws:
        first = ws.receive_json()
        assert first["event"] == "run.started" and first["run_id"] == run_id
        client.portal.call(network.release.set)
        events = [first]
        while events[-1]["event"] != "run.completed" and len(events) < 20:
            events.append(ws.receive_json())
    names = [event["event"] for event in events]
    assert names == ["run.started", "network.progress", "network.completed", *(
        ["benchmark.case_started", "benchmark.codex_event", "benchmark.case_completed"] * 3
    ), "run.completed"]
    assert all(event["run_id"] == run_id for event in events)
    assert [event["seq"] for event in events] == sorted({event["seq"] for event in events})
    assert runner.turns == 3
    report = client.get(f"/api/diagnostics/{run_id}").json()
    assert report == events[-1]["payload"]
    assert report["status"] == "completed"
    assert client.get("/api/health").json()["active_run_id"] is None
    assert report["benchmark_report"]["passed_cases"] == 3
    assert report["benchmark_report"]["total_tokens"] == 90
    assert report["sanity_result"]["grade"] == "S"
    page = client.get("/api/history", params={"tier": "lite", "limit": 1, "offset": 0}).json()
    assert page["total"] == 1 and page["runs"][0]["run_id"] == run_id
    baseline = client.get("/api/baseline", params={"tier": "lite", "model": "mock-codex"}).json()
    assert baseline["sample_count"] == 1 and baseline["baseline_median_score"] == 100.0
    with client.websocket_connect(f"/ws/events?run_id={run_id}&last_seq={events[-2]['seq']}") as ws:
        assert ws.receive_json() == events[-1]


def test_cancel_and_heartbeat(api_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _, runner = api_client
    monkeypatch.setattr(ws_routes, "_HEARTBEAT_SECONDS", 0.15)
    report = client.post("/api/diagnostics/run", json={"suite_id": "lite"}).json()
    run_id = report["run_id"]
    with client.websocket_connect(f"/ws/events?run_id={run_id}") as ws:
        assert ws.receive_json()["event"] == "run.started"
        progress = ws.receive_json()
        assert progress["event"] == "network.progress"
        heartbeat = ws.receive_json()
        assert heartbeat["event"] == "heartbeat" and heartbeat["seq"] == progress["seq"]
        assert client.post(f"/api/diagnostics/{run_id}/cancel").status_code == 202
        terminal = ws.receive_json()
        if terminal["event"] == "heartbeat":
            terminal = ws.receive_json()
        assert terminal["event"] == "run.completed" and terminal["payload"]["status"] == "cancelled"
    assert client.get(f"/api/diagnostics/{run_id}").json()["status"] == "cancelled"
    assert client.post(f"/api/diagnostics/{run_id}/cancel").status_code == 409
    assert client.get("/api/diagnostics/missing").status_code == 404
    assert runner.turns == 0


def test_completion_event_is_not_delayed_by_notification(api_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, network, _ = api_client
    release_notification = asyncio.Event()
    notification_finished = Event()

    async def notify(*args) -> bool:
        try:
            await asyncio.wait_for(release_notification.wait(), timeout=2)
        except TimeoutError:
            return False
        finally:
            notification_finished.set()
        return True

    monkeypatch.setattr(api_routes, "send_notification", notify)
    assert client.portal is not None
    client.portal.call(network.release.set)
    run_id = client.post("/api/diagnostics/run", json={"suite_id": None}).json()["run_id"]
    try:
        with client.websocket_connect(f"/ws/events?run_id={run_id}") as ws:
            events = [ws.receive_json() for _ in range(4)]
            assert events[-1]["event"] == "run.completed"
            assert not notification_finished.is_set()
    finally:
        client.portal.call(release_notification.set)


def test_pure_network_diagnostic_and_sniffer_endpoints(api_client) -> None:
    client, network, runner = api_client
    assert client.get("/api/sniffer/status").json()["running"] is False
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    capture = client.post("/api/sniffer/start", json={"port": port, "upstream_base_url": "http://127.0.0.1:1/v1"})
    assert capture.status_code == 200 and capture.json()["running"] is True
    assert capture.json()["listen_url"].startswith("http://127.0.0.1:")
    assert client.get("/api/health").json()["sniffer_running"] is True
    assert client.post("/api/sniffer/start", json={"port": port}).status_code == 409
    assert client.get("/api/sniffer/events", params={"limit": 2}).json() == []
    assert client.post("/api/sniffer/stop").json()["running"] is False

    assert client.post("/api/diagnostics/run", json={"suite_id": None, "run_network": False}).status_code == 422
    assert client.portal is not None
    client.portal.call(network.release.set)
    response = client.post("/api/diagnostics/run", json={"suite_id": None})
    assert response.status_code == 202
    run_id = response.json()["run_id"]
    until = time.monotonic() + 3
    while time.monotonic() < until:
        record = client.get(f"/api/diagnostics/{run_id}").json()
        if record["status"] != "running":
            break
        time.sleep(0.02)
    assert record["status"] == "completed"
    assert record["benchmark_report"] is None and record["tier"] == "network"
    assert record["sanity_result"]["sanity_score"] == 100
    assert runner.turns == 0


def test_lifespan_cancels_unfinished_diagnostic(tmp_path: Path) -> None:
    network = FakeNetworkProbe()
    app = create_app(tmp_path, codex_runner=FakeCodexRunner(), network_probe=network)
    with TestClient(app) as client:
        run_id = client.post("/api/diagnostics/run", json={"suite_id": "lite"}).json()["run_id"]
        with client.websocket_connect(f"/ws/events?run_id={run_id}") as ws:
            assert ws.receive_json()["event"] == "run.started"
            assert ws.receive_json()["event"] == "network.progress"
    with TestClient(app) as client:
        assert client.get(f"/api/diagnostics/{run_id}").json()["status"] == "cancelled"


def _diagnostic_events(client: TestClient, run_id: str) -> list[dict[str, Any]]:
    events = []
    with client.websocket_connect(f"/ws/events?run_id={run_id}") as ws:
        for _ in range(80):
            event = ws.receive_json()
            events.append(event)
            if event["event"] == "run.completed":
                return events
    pytest.fail("Diagnostic did not emit run.completed")


@pytest.mark.parametrize(("options", "high_effort"), [
    ({"reasoning_effort": "low"}, "high"),
    ({"reasoning_effort": "xhigh"}, "xhigh"),
    ({"reasoning_effort": "high", "compare_high_effort": "MAX"}, "max"),
])
def test_effort_gradient_seeded_round_trip(
    api_client, monkeypatch: pytest.MonkeyPatch, options: dict[str, str], high_effort: str,
) -> None:
    client, _, runner = api_client
    scheduler = client.get("/api/suites/frontier").json()["cases"][2]
    _, _, template = api_routes.SuiteLoader().export_template("json")
    suite = json.loads(template)
    suite.update(id="gradient-scheduler", cases=[scheduler], model_standards=[])
    upload = client.post("/api/suites/import", files={"file": ("gradient.json", json.dumps(suite), "application/json")})
    assert upload.status_code == 201, upload.text

    prompts = []

    async def execute(prompt, *_args, reasoning_effort=None, **_kwargs):
        prompts.append((reasoning_effort, prompt))
        return CodexTurnOutput(exit_code=0, agent_message="{}", reasoning_tokens=100, reasoning_duration_ms=1400)

    monkeypatch.setattr(runner, "execute_turn", execute)
    start = client.post("/api/diagnostics/run", json={
        "suite_id": suite["id"], "codex_model": "gpt-5.4", "run_network": False,
        "effort_gradient_check": True, "seed": 712, **options,
    })
    assert start.status_code == 202
    run_id = start.json()["run_id"]
    events = _diagnostic_events(client, run_id)
    phases = [event["payload"] for event in events if event["event"] == "effort_gradient.phase"]
    assert phases == [
        {"phase": "low", "effort": "low", "seed": 712},
        {"phase": "high", "effort": high_effort, "seed": 712},
    ]
    assert [effort for effort, _ in prompts] == ["low", high_effort]
    assert prompts[0][1] == prompts[1][1] and "{{schedule_tasks}}" not in prompts[0][1]

    result = events[-1]["payload"]
    assert result["status"] == "completed" and result["seed"] == result["benchmark_report"]["seed"] == 712
    assert result["benchmark_report"]["reasoning_effort"] == high_effort
    gradient = result["effort_gradient"]
    assert (gradient["gradient_status"], gradient["low_effort"], gradient["high_effort"]) == (
        "flat_warning", "low", high_effort,
    )
    assert result["sanity_result"]["effort_gradient"] == gradient
    assert result["sanity_result"]["applied_standard"]["matched_effort"] == high_effort
    assert client.get(f"/api/diagnostics/{run_id}").json() == result


@pytest.mark.parametrize(("options", "error"), [
    ({"suite_id": None, "effort_gradient_check": True}, "requires a benchmark suite"),
    ({"effort_gradient_check": True, "compare_low_effort": "High", "compare_high_effort": "HIGH"}, "must differ"),
    ({"compare_low_effort": "low;"}, "Invalid comparison reasoning effort"),
    ({"compare_high_effort": ""}, "Invalid comparison reasoning effort"),
    ({"effort_gradient_check": True, "agent_id": "claude_code", "codex_model": "claude-opus"},
     "cannot set reasoning effort"),
])
def test_effort_gradient_rejects_invalid_requests(api_client, options: dict[str, Any], error: str) -> None:
    client, _, runner = api_client
    response = client.post("/api/diagnostics/run", json={"run_network": True, **options})
    assert response.status_code == 422 and error in response.json()["detail"]
    assert not runner.model_calls


def test_effort_gradient_disabled_runs_one_round(api_client) -> None:
    client, _, runner = api_client
    start = client.post("/api/diagnostics/run", json={
        "suite_id": "lite", "codex_model": "gpt-5.4", "reasoning_effort": "xhigh", "run_network": False,
        "compare_low_effort": "minimal", "compare_high_effort": "max",
    })
    assert start.status_code == 202
    events = _diagnostic_events(client, start.json()["run_id"])
    assert not any(event["event"] == "effort_gradient.phase" for event in events)
    assert events[-1]["payload"]["effort_gradient"] is None
    expected_turns = len(client.get("/api/suites/lite").json()["cases"])
    assert runner.model_calls == [("gpt-5.4", "xhigh")] * expected_turns


@pytest.mark.parametrize("low_outcome", ["failed", "request-cancelled", "runner-cancelled"])
def test_effort_gradient_does_not_start_high_after_failed_or_cancelled_low(
    api_client, monkeypatch: pytest.MonkeyPatch, low_outcome: str,
) -> None:
    client, _, runner = api_client
    started = Event()
    efforts = []

    async def execute(*_args, reasoning_effort=None, cancel_event=None, **_kwargs):
        efforts.append(reasoning_effort)
        started.set()
        if low_outcome == "request-cancelled":
            await cancel_event.wait()
        if low_outcome != "failed":
            return CodexTurnOutput(exit_code=0, cancelled=True)
        return CodexTurnOutput(exit_code=1)

    monkeypatch.setattr(runner, "execute_turn", execute)
    response = client.post("/api/diagnostics/run", json={
        "suite_id": "lite", "effort_gradient_check": True, "run_network": False,
        "compare_low_effort": "minimal", "compare_high_effort": "max",
    })
    assert response.status_code == 202
    run_id = response.json()["run_id"]
    if low_outcome == "request-cancelled":
        assert started.wait(5)
        assert client.post(f"/api/diagnostics/{run_id}/cancel").status_code == 202
    events = _diagnostic_events(client, run_id)
    assert [event["payload"]["phase"] for event in events if event["event"] == "effort_gradient.phase"] == ["low"]
    assert set(efforts) == {"minimal"}
    result = events[-1]["payload"]
    assert result["status"] == ("failed" if low_outcome == "failed" else "cancelled")
    assert result["benchmark_report"] is None and result["effort_gradient"] is None


def test_failed_run_reports_first_cli_error_with_request_proxy_redacted(api_client, monkeypatch) -> None:
    client, _, runner = api_client
    proxy = "http://agent:synthetic-proxy-key@proxy.test:8080"
    configured = "http://configured.proxy.test:9000"
    assert client.put("/api/config", json={"proxy_override": configured}).status_code == 200
    actual_runner_for = api_routes.AppServices.runner_for
    settings_seen = []

    def spy(self, agent_id, settings):
        settings_seen.append(settings.proxy_override)
        return actual_runner_for(self, agent_id, settings)

    monkeypatch.setattr(api_routes.AppServices, "runner_for", spy)
    monkeypatch.setattr(runner, "execute_turn", AsyncMock(side_effect=[
        CodexTurnOutput(exit_code=1, stderr=f"Proxy transport refused\n\n endpoint {proxy}"),
        CodexTurnOutput(exit_code=1, stderr="another error"),
        CodexTurnOutput(exit_code=1, stderr="last error"),
    ]))
    response = client.post("/api/diagnostics/run", json={
        "suite_id": "lite", "run_network": False, "proxy_override": proxy,
    })
    assert response.status_code == 202
    run_id = response.json()["run_id"]
    events = _diagnostic_events(client, run_id)
    result = events[-1]["payload"]
    assert proxy in settings_seen
    assert client.get("/api/config").json()["proxy_override"] == configured
    assert result["status"] == "failed"
    assert result["error_message"] == "Proxy transport refused endpoint [redacted]"
    assert all("synthetic-proxy-key" not in json.dumps(event) for event in events)
    assert client.get(f"/api/diagnostics/{run_id}").json() == result


def test_config_validates_and_persists_theme_without_clearing_model_cache(api_client, monkeypatch) -> None:
    client, _, _ = api_client
    invalidated = []
    monkeypatch.setattr(api_routes, "clear_agent_models_cache", lambda: invalidated.append(True))
    assert client.get("/api/config").json()["theme"] == "light"
    for mode in ("dark", "system", "light"):
        response = client.put("/api/config", json={"theme": mode})
        assert response.status_code == 200 and response.json()["theme"] == mode
        assert client.get("/api/config").json()["theme"] == mode
    assert invalidated == []
    assert client.put("/api/config", json={"theme": "midnight"}).status_code == 422
    assert client.put("/api/config", json={"proxy_override": "http://127.0.0.1:7890"}).status_code == 200
    assert invalidated == [True]


def test_suites_filter_by_agent_and_gemini_effort_passthrough(tmp_path, monkeypatch) -> None:
    from probe.runners.gemini_cli import GeminiCLIRunner
    from probe.runners import base as runner_base
    from probe import codex_runner

    monkeypatch.setattr(runner_base, 'find_cli_binary', lambda *args: Path('/fake/agy'))

    async def inspect_cli(binary, args, directory):
        return (0, 'agy 1.0') if args == ['--version'] else (
            0, '--output-format --mode --print --effort --conversation')

    monkeypatch.setattr(codex_runner, '_inspect_cli', inspect_cli)
    async def stop_after_acceptance(self, active, args, suite, settings):
        return None

    monkeypatch.setattr(api_routes.AppServices, '_run', stop_after_acceptance)
    for index, gradient in enumerate((False, True)):
        runner = GeminiCLIRunner()
        selected = []
        def runner_for(self, agent_id, settings):
            selected.append(agent_id)
            return runner if len(selected) == 1 else GeminiCLIRunner()
        monkeypatch.setattr(api_routes.AppServices, 'runner_for', runner_for)
        app = create_app(tmp_path / f'app-{index}')
        with TestClient(app) as client:
            for agent, expected in [('gemini_cli', 'gemini_suite'), ('codex', 'codex_suite'),
                                    ('claude_code', 'claude_suite'), ('openai_api', 'openai_api_suite')]:
                ids = [row['id'] for row in client.get('/api/suites', params={'agent_id': agent}).json()]
                assert len(ids) == 6 and ids[0] == expected
                assert set(ids[1:]) == {'lite', 'standard', 'deep', 'frontier', 'ultra'}
            response = client.post('/api/diagnostics/run', json={
                'agent_id': 'gemini_cli', 'suite_id': 'gemini_suite', 'codex_model': 'gemini-4-neon',
                'run_network': False, 'reasoning_effort': 'high', 'effort_gradient_check': gradient,
            })
            assert response.status_code == 202, response.text
            assert runner.cli_info is not None and runner.supports_reasoning_effort is True
            assert selected == ['gemini_cli']


def test_compare_distinguishes_failed_partial_and_zero_runs(api_client) -> None:
    from core.models import (
        AttributionCode, BaselineComparison, BenchmarkReport, CaseResult, DiagnosticRunRecord,
        SanityScoreResult, ValidatorResult,
    )

    client, _, _ = api_client
    storage = client.app.state.services.storage

    def _net(ip_score: float) -> NetworkProbeReport:
        gw = GatewayProbeResult(url="https://api.openai.com/v1/models", status=GatewayStatus.CLEAN, http_status=200)
        return NetworkProbeReport(
            proxy_info=ProxyDetectResult(routing_mode=RoutingMode.DIRECT),
            ippure=IPPureInfo(
                ip="198.51.100.1", fraud_score=0.0, purity_score=100.0, risk_level="safe",
                ip_type=IPType.RESIDENTIAL_ISP, data_source=DataSourceType.IPPURE_API,
            ),
            dual_channel=DualChannelComparison(),
            api_gateway=gw,
            chatgpt_gateway=gw,
            ip_composite_score=ip_score,
        )

    completed_zero = DiagnosticRunRecord(
        run_id="run-completed-zero",
        status="completed",
        suite_id="codex_lite",
        tier="lite",
        agent_id="codex",
        codex_model="gpt-6.2-sol",
        network_report=_net(92.0),
        benchmark_report=BenchmarkReport(
            suite_id="codex_lite", tier="lite", codex_model="gpt-6.2-sol",
            total_cases=1, passed_cases=0, pass_rate=0.0, weighted_score=0.0,
            total_duration_ms=1250.0, median_case_duration_ms=1250.0, total_tokens=0,
            case_results=[
                CaseResult(
                    case_id="case-1", title="用例 1", category="logic", status="failed",
                    score=0.0, duration_ms=1250.0, input_tokens=0, output_tokens=0, turns_count=1,
                    validator_results=[ValidatorResult(validator_id="v1", validator_type="unit_test", passed=False, score=0.0)],
                ),
            ],
        ),
        sanity_result=SanityScoreResult(
            sanity_score=36.0, grade="D", confidence=0.8,
            benchmark_component=0.0, ip_component=92.0, latency_component=80.0,
            deterministic_score=0.0,
            attribution_code=AttributionCode.IP_CLEAN_REASONING_DEGRADED,
            attribution_title="推理下降", attribution_detail="test",
            baseline=BaselineComparison(),
        ),
    )
    failed_empty = DiagnosticRunRecord(
        run_id="run-failed-empty",
        status="failed",
        suite_id="codex_lite",
        tier="lite",
        agent_id="codex",
        codex_model="gpt-6.2-sol",
        error_message="CLI unavailable",
        benchmark_report=BenchmarkReport(
            suite_id="codex_lite", tier="lite", codex_model="gpt-6.2-sol",
            total_cases=0, passed_cases=0, pass_rate=0.0, weighted_score=0.0,
            total_duration_ms=5.0, median_case_duration_ms=0.0, total_tokens=0,
            case_results=[],
        ),
    )
    cancelled_partial = DiagnosticRunRecord(
        run_id="run-cancelled-partial",
        status="cancelled",
        suite_id="codex_lite",
        tier="lite",
        agent_id="codex",
        codex_model="gpt-6.2-sol",
        network_report=_net(88.5),
        benchmark_report=BenchmarkReport(
            suite_id="codex_lite", tier="lite", codex_model="gpt-6.2-sol",
            total_cases=2, passed_cases=1, pass_rate=0.5, weighted_score=50.0,
            total_duration_ms=1400.0, median_case_duration_ms=700.0, total_tokens=420,
            case_results=[
                CaseResult(
                    case_id="case-1", title="用例 1", category="logic", status="passed",
                    score=100.0, duration_ms=1400.0, input_tokens=300, output_tokens=120, turns_count=1,
                    validator_results=[ValidatorResult(validator_id="v1", validator_type="unit_test", passed=True, score=100.0)],
                ),
                CaseResult(
                    case_id="case-2", title="用例 2", category="logic", status="cancelled",
                    score=0.0, duration_ms=0.0, input_tokens=0, output_tokens=0, turns_count=0,
                ),
            ],
        ),
    )
    failed_error_only = DiagnosticRunRecord(
        run_id="run-failed-error-only",
        status="failed",
        suite_id="codex_lite",
        tier="lite",
        agent_id="gemini_cli",
        codex_model="gemini-4-neon",
        error_message="auth failed",
        network_report=_net(76.0),
        benchmark_report=BenchmarkReport(
            suite_id="codex_lite", tier="lite", codex_model="gemini-4-neon",
            total_cases=1, passed_cases=0, pass_rate=0.0, weighted_score=0.0,
            total_duration_ms=12.0, median_case_duration_ms=0.0, total_tokens=0,
            case_results=[
                CaseResult(
                    case_id="case-1", title="用例 1", category="logic", status="error",
                    score=0.0, duration_ms=0.0, input_tokens=0, output_tokens=0, turns_count=0,
                    error_message="auth failed",
                ),
            ],
        ),
    )

    for rec in (completed_zero, failed_empty, cancelled_partial, failed_error_only):
        client.portal.call(storage.save_run, rec)

    ids = [r.run_id for r in (completed_zero, failed_empty, cancelled_partial, failed_error_only)]
    resp = client.get("/api/compare", params={"run_ids": ",".join(ids)})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    by_id = {row["run_id"]: row for row in data["runs"]}

    # Real 0.0 score & real 0 tokens on completed run are preserved.
    c0 = by_id["run-completed-zero"]
    assert c0["status"] == "completed"
    assert c0["deterministic_score"] == 0.0
    assert c0["median_case_duration_ms"] == 1250.0
    assert c0["total_tokens"] == 0

    # No-sample failed run exposes status and uses None instead of 0.0 / 0 ms / 0.
    fe = by_id["run-failed-empty"]
    assert fe["status"] == "failed" and fe["error_message"] == "CLI unavailable"
    assert fe["sanity_score"] is None
    assert fe["deterministic_score"] is None
    assert fe["median_case_duration_ms"] is None
    assert fe["total_tokens"] is None
    assert fe["ip_component"] is None

    # Partial cancelled run preserves captured network IP, scored case 1, duration, and tokens; excludes unrun case 2.
    cp = by_id["run-cancelled-partial"]
    assert cp["status"] == "cancelled" and cp["partial_metrics"] is True
    assert cp["sanity_score"] is None
    assert cp["ip_component"] == 88.5
    assert cp["deterministic_score"] == 100.0
    assert cp["median_case_duration_ms"] == 1400.0
    assert cp["total_tokens"] == 420

    # Error-only failed run keeps captured IP score, reports unmeasured benchmark metrics as None.
    eo = by_id["run-failed-error-only"]
    assert eo["status"] == "failed" and eo["ip_component"] == 76.0
    assert eo["deterministic_score"] is None
    assert eo["median_case_duration_ms"] is None
    assert eo["total_tokens"] is None

    cases = {row["case_id"]: row for row in data["cases"]}
    assert cases["case-1"]["scores"]["run-completed-zero"] == 0.0
    assert cases["case-1"]["scores"]["run-cancelled-partial"] == 100.0
    assert cases["case-1"]["scores"]["run-failed-error-only"] is None
    assert cases["case-1"]["statuses"]["run-failed-error-only"] == "error"
    assert cases["case-2"]["scores"]["run-cancelled-partial"] is None
    assert cases["case-2"]["statuses"]["run-cancelled-partial"] == "cancelled"


def test_history_filter_compare_hidden_and_unmeasured_formatting() -> None:
    import subprocess

    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');

const html = fs.readFileSync('static/index.html', 'utf8');
assert.match(html, /当前筛选隐藏 /);
assert.match(html, /compare-hidden-tray/);
assert.match(html, /companion_surface/);

const chartCalls = [];
class FakeChart {
    constructor(_canvas, config) {
        this.config = config;
        chartCalls.push(config);
    }
    destroy() {}
}
global.Chart = FakeChart;
global.window = {
    Chart: FakeChart,
    localStorage: {getItem: () => null, setItem() {}},
    matchMedia: () => ({matches: false, addEventListener() {}, removeEventListener() {}}),
    addEventListener() {}, removeEventListener() {},
};
global.document = {
    documentElement: {dataset: {}, toggleAttribute() {}},
    addEventListener() {}, removeEventListener() {},
};
global.requestAnimationFrame = (fn) => { fn(); return 1; };
global.cancelAnimationFrame = () => {};

const allRuns = [
    {run_id: 'c1', agent_id: 'codex', codex_model: 'gpt-6.2-sol', tier: 'standard', status: 'completed', started_at: '2026-12-08T01:00:00Z', sanity_score: 94.0},
    {run_id: 'c2', agent_id: 'codex', codex_model: 'gpt-6.2-astra', tier: 'deep', status: 'failed', started_at: '2026-12-08T02:00:00Z', sanity_score: null},
    {run_id: 'g1', agent_id: 'gemini_cli', codex_model: 'gemini-4-neon', tier: 'standard', status: 'completed', started_at: '2026-12-08T03:00:00Z', sanity_score: 91.0},
];
let lastCompareUrl = null;
global.fetch = async (url) => {
    const parsed = new URL(url, 'http://127.0.0.1:18920');
    if (parsed.pathname === '/api/history') {
        const agent = parsed.searchParams.get('agent_id') || '';
        const tier = parsed.searchParams.get('tier') || '';
        const model = parsed.searchParams.get('model') || '';
        const runs = allRuns.filter(r =>
            (!agent || r.agent_id === agent) &&
            (!tier || r.tier === tier) &&
            (!model || r.codex_model === model)
        );
        return {ok: true, json: async () => ({runs, total: runs.length, limit: 30, offset: 0})};
    }
    if (parsed.pathname === '/api/compare') {
        lastCompareUrl = url;
        return {ok: true, json: async () => ({
            runs: [
                {run_id: 'c1', status: 'completed', agent_id: 'codex', codex_model: 'gpt-6.2-sol', sanity_score: 94.0, deterministic_score: 0.0, judge_score: null, ip_component: 95.0, latency_component: 88.0},
                {run_id: 'c2', status: 'failed', agent_id: 'codex', codex_model: 'gpt-6.2-astra', sanity_score: null, deterministic_score: null, judge_score: null, ip_component: null, latency_component: null},
            ],
            cases: [],
        })};
    }
    return {ok: true, json: async () => ({status: 'completed', run_id: 'x'})};
};

require('./static/app.js');
const dash = global.window.sanityDashboard();
dash.$nextTick = (fn) => fn();
dash.$refs = {trendCanvas: {}};

(async () => {
    // Load all history and check 2 Codex runs.
    await dash.loadHistory(0);
    dash.toggleCompare(dash.historyRows[0]);
    dash.toggleCompare(dash.historyRows[1]);
    assert.deepEqual(dash.compareIds, ['c1', 'c2']);
    assert.deepEqual(dash.hiddenCompareIds, []);

    // Filter by software -> Gemini CLI hides both Codex selections and surfaces them clearly.
    dash.setHistoryAgent('gemini_cli');
    await new Promise(r => setTimeout(r, 10));
    assert.equal(dash.hasHistoryFilter, true);
    assert.deepEqual(dash.visibleCompareIds, []);
    assert.deepEqual(dash.hiddenCompareIds, ['c1', 'c2']);
    assert.equal(dash.hiddenCompareItems.length, 2);
    assert.match(dash.hiddenCompareItems[0].label, /Codex/);

    // Filter by tier -> deep hides c1 (standard) while keeping c2 visible.
    dash.historyAgent = '';
    dash.historyTier = 'deep';
    await dash.loadHistory(0);
    assert.deepEqual(dash.visibleCompareIds, ['c2']);
    assert.deepEqual(dash.hiddenCompareIds, ['c1']);

    // Filter by model -> gemini-4-neon hides both Codex selections.
    dash.historyTier = '';
    dash.historyModel = 'gemini-4-neon';
    await dash.loadHistory(0);
    assert.deepEqual(dash.hiddenCompareIds, ['c1', 'c2']);

    // Removing one hidden item updates count immediately; removing hidden clears remaining hidden items.
    dash.removeCompareId('c1');
    assert.deepEqual(dash.compareIds, ['c2']);
    dash.toggleCompare(allRuns[0]);
    dash.toggleCompare(dash.historyRows[0]); // g1 visible
    dash.removeHiddenCompareIds();
    assert.deepEqual(dash.compareIds, ['g1']);
    assert.deepEqual(dash.hiddenCompareIds, []);

    // Compare chart & formatting distinguish missing (null -> 未测) from real 0.
    assert.equal(dash.compareMetric(null, 'score'), '未测');
    assert.equal(dash.compareMetric(0, 'score'), '0.0');
    assert.equal(dash.compareMetric(null, 'ms'), '未测');
    assert.equal(dash.compareMetric(0, 'ms'), '0 ms');
    assert.equal(dash.compareMetric(null, 'count'), '未测');
    assert.equal(dash.compareMetric(0, 'count'), '0');
    assert.equal(dash.compareCaseCell({scores: {a: 0, b: null, c: null}, statuses: {a: 'failed', b: 'error', c: 'cancelled'}}, 'a'), '0.0');
    assert.equal(dash.compareCaseCell({scores: {a: 0, b: null, c: null}, statuses: {a: 'failed', b: 'error', c: 'cancelled'}}, 'b'), '报错 · 未测');
    assert.equal(dash.compareCaseCell({scores: {a: 0, b: null, c: null}, statuses: {a: 'failed', b: 'error', c: 'cancelled'}}, 'c'), '已中止');

    dash.compareIds = ['c1', 'c2'];
    await dash.compareSelected();
    assert.match(lastCompareUrl, /run_ids=c1%2Cc2/);
    const cfg = chartCalls.at(-1);
    assert.equal(cfg.type, 'bar');
    assert.deepEqual(cfg.data.datasets[0].data, [94.0, 0.0, null, 95.0, 88.0]);
    assert.deepEqual(cfg.data.datasets[1].data, [null, null, null, null, null]);
    assert.match(cfg.data.datasets[1].label, /失败/);
    const tooltip = cfg.options.plugins.tooltip.callbacks.label;
    assert.match(tooltip({dataset: {label: '2. gpt-6.2-astra（失败）'}, raw: null}), /未测/);
    assert.match(tooltip({dataset: {label: '1. gpt-6.2-sol'}, raw: 0}), /0\.0/);
})().catch((error) => {
    console.error(error);
    process.exitCode = 1;
});
"""
    subprocess.run(["node", "-e", script], cwd=Path(__file__).resolve().parent.parent, check=True, timeout=15)


def test_corrupt_settings_json_recovers_with_backup_and_qa_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import main as launcher

    bad_file = tmp_path / "settings.json"
    bad_file.write_text('{"theme":', encoding="utf-8")

    with TestClient(create_app(tmp_path)) as test_client:
        cfg = test_client.get("/api/config")
        assert cfg.status_code == 200
        assert cfg.json()["theme"] == "light"
        saved = test_client.put("/api/config", json={"theme": "dark"})
        assert saved.status_code == 200 and saved.json()["theme"] == "dark"

    backups = list(tmp_path.glob("settings.json.corrupt.*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == '{"theme":'

    root = Path(__file__).resolve().parent.parent
    comp_html = (root / "static" / "companion.html").read_text(encoding="utf-8")
    comp_css = (root / "static" / "companion.css").read_text(encoding="utf-8")
    index_html = (root / "static" / "index.html").read_text(encoding="utf-8")
    panel_tag = comp_html.split('id="companion-panel"', 1)[1].split(">", 1)[0]
    assert ":style=" not in panel_tag
    assert "@media (max-width: 440px)" in comp_css
    assert "updateState.current_version" not in index_html

    monkeypatch.setattr(launcher.asyncio, "run", lambda coro: (coro.close(), (_ for _ in ()).throw(KeyboardInterrupt()))[1])
    launcher.main(["--no-browser", "--port", "0"])


def test_multi_instance_concurrent_config_updates_no_lost_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    import subprocess
    import time
    from concurrent.futures import ThreadPoolExecutor

    from core.config import ConfigIOError, ConfigManager, lock_path_for

    root = Path(__file__).resolve().parent.parent
    data_dir = tmp_path / "shared_data"
    data_dir.mkdir()
    settings_path = data_dir / "settings.json"
    link_dir = tmp_path / "linked_data"
    link_dir.symlink_to(data_dir)
    linked_settings = link_dir / "settings.json"

    tmp_a = tmp_path / "tmp_a"
    tmp_b = tmp_path / "tmp_b"
    tmp_a.mkdir()
    tmp_b.mkdir()
    monkeypatch.setenv("TMPDIR", str(tmp_a))
    lock_a = lock_path_for(settings_path)
    monkeypatch.setenv("TMPDIR", str(tmp_b))
    lock_b = lock_path_for(linked_settings)
    assert lock_a == lock_b == settings_path.resolve().with_name(".settings.json.lock")
    assert str(tmp_a) not in str(lock_a) and str(tmp_b) not in str(lock_b)

    env_a = os.environ | {"TMPDIR": str(tmp_a), "TEMP": str(tmp_a), "TMP": str(tmp_a)}
    env_b = os.environ | {"TMPDIR": str(tmp_b), "TEMP": str(tmp_b), "TMP": str(tmp_b)}

    worker = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from core.config import ConfigManager\n"
        "cfg = ConfigManager(Path(sys.argv[1]))\n"
        "key, val, go_at = sys.argv[2], sys.argv[3], float(sys.argv[4])\n"
        "delay = go_at - time.time()\n"
        "if delay > 0:\n"
        "    time.sleep(delay)\n"
        "cfg.update({key: val})\n"
    )

    preserved = 0
    for idx in range(30):
        theme = "dark" if idx % 2 == 0 else "light"
        size = "lg" if idx % 2 == 0 else "sm"
        baseline_theme = "light" if theme == "dark" else "dark"
        baseline_size = "sm" if size == "lg" else "lg"
        settings_path.write_text(json.dumps({"theme": baseline_theme, "pet_size": baseline_size}), encoding="utf-8")

        go_at = str(time.time() + 0.04)
        p1 = subprocess.Popen(
            [sys.executable, "-c", worker, str(settings_path), "theme", theme, go_at],
            cwd=root, env=env_a,
        )
        p2 = subprocess.Popen(
            [sys.executable, "-c", worker, str(linked_settings), "pet_size", size, go_at],
            cwd=root, env=env_b,
        )
        assert p1.wait(timeout=15) == 0
        assert p2.wait(timeout=15) == 0

        data = json.loads(settings_path.read_text(encoding="utf-8"))
        if data["theme"] == theme and data["pet_size"] == size:
            preserved += 1
    assert preserved == 30

    # Lock timeout must refuse to write and preserve existing bytes on disk
    before_bytes = settings_path.read_bytes()
    holder_script = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from core.config import lock_path_for, process_file_lock\n"
        "with process_file_lock(lock_path_for(Path(sys.argv[1]))):\n"
        "    print('LOCKED', flush=True)\n"
        "    time.sleep(2.0)\n"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", holder_script, str(settings_path)],
        cwd=root, env=env_a, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "LOCKED"
        contended = ConfigManager(linked_settings, lock_timeout_sec=0.08)
        with pytest.raises(ConfigIOError) as exc_info:
            contended.update({"theme": "system"})
        assert str(lock_a) in str(exc_info.value)
        assert settings_path.read_bytes() == before_bytes
    finally:
        holder.terminate()
        holder.wait(timeout=5)

    with TestClient(create_app(data_dir)) as client_a, TestClient(create_app(data_dir)) as client_b:
        assert client_a.put("/api/config", json={"theme": "light", "pet_size": "sm"}).status_code == 200
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(client_a.put, "/api/config", json={"theme": "dark"})
            f2 = pool.submit(client_b.put, "/api/config", json={"pet_size": "lg"})
            assert f1.result().status_code == 200
            assert f2.result().status_code == 200
        final = client_a.get("/api/config").json()
        assert final["theme"] == "dark" and final["pet_size"] == "lg"


def test_config_unwritable_dir_and_directory_path_errors(tmp_path: Path) -> None:
    import os

    # 1. settings.json is a directory in writable parent -> backed up and recovered cleanly
    dir_case = tmp_path / "dir_case"
    dir_case.mkdir()
    bad_dir = dir_case / "settings.json"
    bad_dir.mkdir()
    (bad_dir / "keep.txt").write_text("preserve-me", encoding="utf-8")

    with TestClient(create_app(dir_case)) as test_client:
        cfg = test_client.get("/api/config")
        assert cfg.status_code == 200
        assert cfg.json()["theme"] == "light"
        saved = test_client.put("/api/config", json={"theme": "dark"})
        assert saved.status_code == 200 and saved.json()["theme"] == "dark"

    dir_backups = list(dir_case.glob("settings.json.dir-backup.*"))
    assert len(dir_backups) == 1 and dir_backups[0].is_dir()
    assert (dir_backups[0] / "keep.txt").read_text(encoding="utf-8") == "preserve-me"

    if os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0):
        return

    # 2. Unwritable config directory -> HTTP 503 with config path & guidance, original bytes preserved, retry succeeds
    ro_case = tmp_path / "ro_case"
    ro_case.mkdir()
    with TestClient(create_app(ro_case)) as test_client:
        assert test_client.put("/api/config", json={"theme": "dark"}).status_code == 200
        original_bytes = (ro_case / "settings.json").read_bytes()
        os.chmod(ro_case, 0o555)
        try:
            assert test_client.get("/api/config").status_code == 200
            failed = test_client.put("/api/config", json={"theme": "light"})
            assert failed.status_code == 503
            body = failed.json()
            assert str(ro_case / "settings.json") in body["detail"]
            assert body["config_path"] == str(ro_case / "settings.json")
            assert (ro_case / "settings.json").read_bytes() == original_bytes
        finally:
            os.chmod(ro_case, 0o755)
        retried = test_client.put("/api/config", json={"theme": "light"})
        assert retried.status_code == 200 and retried.json()["theme"] == "light"

    # 3. Unmovable directory at settings.json (read-only parent) -> /api/health survives, /api/config returns actionable 503
    ro_dir_case = tmp_path / "ro_dir_case"
    ro_dir_case.mkdir()
    with TestClient(create_app(ro_dir_case)) as test_client:
        (ro_dir_case / "settings.json").unlink(missing_ok=True)
        stuck_dir = ro_dir_case / "settings.json"
        stuck_dir.mkdir()
        (stuck_dir / "keep.txt").write_text("keep", encoding="utf-8")
        os.chmod(ro_dir_case, 0o555)
        try:
            assert test_client.get("/api/health").status_code == 200
            res_get = test_client.get("/api/config")
            assert res_get.status_code == 503
            assert str(stuck_dir) in res_get.json()["detail"]
            res_put = test_client.put("/api/config", json={"theme": "dark"})
            assert res_put.status_code == 503
            assert str(stuck_dir) in res_put.json()["detail"]
            assert stuck_dir.is_dir() and (stuck_dir / "keep.txt").read_text(encoding="utf-8") == "keep"
        finally:
            os.chmod(ro_dir_case, 0o755)


def test_favicon_route_and_html_icon_links(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import app as app_module

    with TestClient(create_app(tmp_path / "data")) as client:
        response = client.get("/favicon.ico")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("image/png")
        assert response.content == (Path("static") / "favicon.png").read_bytes()
        assert client.get("/static/favicon.png").status_code == 200
        for path in ("/", "/companion"):
            assert 'href="/static/favicon.png"' in client.get(path).text

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    monkeypatch.setattr(app_module, "get_static_dir", lambda: empty_dir)
    with TestClient(create_app(tmp_path / "other-data")) as client:
        assert client.get("/favicon.ico").status_code == 204


def test_config_windows_transient_replace_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    from core import config as config_mod
    from core.config import AppSettings, ConfigIOError, ConfigManager

    def make_winerror(code: int, message: str = "sharing violation") -> PermissionError:
        err = PermissionError(message)
        err.winerror = code  # type: ignore[attr-defined]
        return err

    sleeps: list[float] = []
    monkeypatch.setattr(config_mod.time, "sleep", sleeps.append)
    monkeypatch.setattr(config_mod.sys, "platform", "win32")

    real_replace = os.replace

    # 1. Transient winerrors {5, 32, 33} retry with bounded backoff (0.03, 0.08, 0.16) and succeed on 4th try
    attempts = 0
    transient_codes = [32, 5, 33]

    def flaky_replace(src: Path, dst: Path) -> None:
        nonlocal attempts
        if attempts < len(transient_codes):
            code = transient_codes[attempts]
            attempts += 1
            raise make_winerror(code)
        attempts += 1
        real_replace(src, dst)

    monkeypatch.setattr(config_mod.os, "replace", flaky_replace)
    manager = ConfigManager(tmp_path / "settings.json")
    saved = manager.save(AppSettings(theme="dark"))
    assert saved.theme == "dark"
    assert attempts == 4
    assert sleeps == [0.03, 0.08, 0.16]
    assert json.loads(manager.path.read_text(encoding="utf-8"))["theme"] == "dark"

    # 2. _backup_corrupt_file also uses _atomic_replace and survives transient winerror 32
    sleeps.clear()
    backup_attempts = 0

    def flaky_backup_replace(src: Path, dst: Path) -> None:
        nonlocal backup_attempts
        backup_attempts += 1
        if backup_attempts == 1:
            raise make_winerror(32)
        real_replace(src, dst)

    monkeypatch.setattr(config_mod.os, "replace", flaky_backup_replace)
    manager.path.write_text("{corrupt", encoding="utf-8")
    loaded = manager.load()
    assert loaded.theme == "light"
    assert backup_attempts == 2
    assert sleeps == [0.03]
    assert len(list(tmp_path.glob("settings.json.corrupt.*"))) == 1

    # 3. Permanent error (non-transient winerror) fails immediately without sleeping
    sleeps.clear()

    def permanent_fail(src: Path, dst: Path) -> None:
        raise make_winerror(2, "file not found")

    monkeypatch.setattr(config_mod.os, "replace", permanent_fail)
    with pytest.raises(ConfigIOError):
        manager.save(AppSettings(theme="dark"))
    assert sleeps == []

    # 4. Non-Windows platform does NOT retry even if an OSError happens to carry winerror=32
    monkeypatch.setattr(config_mod.sys, "platform", "darwin")
    darwin_attempts = 0

    def darwin_fail(src: Path, dst: Path) -> None:
        nonlocal darwin_attempts
        darwin_attempts += 1
        raise make_winerror(32)

    monkeypatch.setattr(config_mod.os, "replace", darwin_fail)
    with pytest.raises(ConfigIOError):
        manager.save(AppSettings(theme="dark"))
    assert darwin_attempts == 1
    assert sleeps == []


def test_config_corrupt_recovery_rechecks_under_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import contextmanager
    from core import config as config_mod
    from core.config import AppSettings, ConfigManager

    settings_path = tmp_path / "settings.json"
    manager = ConfigManager(settings_path)
    manager.save(AppSettings(theme="dark"))

    real_lock = config_mod.process_file_lock
    lock_entries = 0

    @contextmanager
    def counted_lock(lock_path: Path, timeout_sec: float = 15.0):
        nonlocal lock_entries
        lock_entries += 1
        with real_lock(lock_path, timeout_sec=timeout_sec):
            yield

    monkeypatch.setattr(config_mod, "process_file_lock", counted_lock)

    # 1. Valid reads (load / preview_update) do NOT acquire the cross-process lock
    assert manager.load().theme == "dark"
    assert manager.preview_update({"pet_size": "lg"}).pet_size == "lg"
    assert lock_entries == 0

    # 2. Initially corrupt file that becomes valid by the time the lock is acquired -> NO backup, returns valid config
    settings_path.write_text("{truncated-mid-write", encoding="utf-8")
    healed = False

    @contextmanager
    def healing_lock(lock_path: Path, timeout_sec: float = 15.0):
        nonlocal lock_entries, healed
        lock_entries += 1
        with real_lock(lock_path, timeout_sec=timeout_sec):
            if not healed:
                settings_path.write_text(AppSettings(theme="system").model_dump_json(), encoding="utf-8")
                healed = True
            yield

    monkeypatch.setattr(config_mod, "process_file_lock", healing_lock)
    recovered = manager.load()
    assert recovered.theme == "system"
    assert lock_entries == 1
    assert list(tmp_path.glob("settings.json.corrupt.*")) == []

    # 3. Still-corrupt file (invalid UTF-8 and invalid JSON) backs up under lock and returns defaults
    monkeypatch.setattr(config_mod, "process_file_lock", counted_lock)
    lock_entries = 0
    settings_path.write_bytes(b"\xff\xfe\x00invalid-utf8")
    assert manager.load().theme == "light"
    assert lock_entries == 1
    assert len(list(tmp_path.glob("settings.json.corrupt.*"))) == 1

    # 4. update() on a corrupt file acquires the cross-process lock ONCE (locked=True avoids re-acquiring)
    lock_entries = 0
    settings_path.write_text("{still-bad-json", encoding="utf-8")
    updated = manager.update({"theme": "dark"})
    assert updated.theme == "dark"
    assert lock_entries == 1
    assert len(list(tmp_path.glob("settings.json.corrupt.*"))) == 2


def test_compare_endpoint_uses_batch_get_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.models import BenchmarkReport, CaseResult, DiagnosticRunRecord

    app = create_app(tmp_path / "compare-batch")
    with TestClient(app) as client:
        storage = app.state.services.storage
        for run_id, score in (("run-a", 88.0), ("run-b", 64.0)):
            report = BenchmarkReport(
                suite_id="standard", suite_name="Standard", tier="standard", codex_model="gpt-5.4",
                weighted_score=score, median_case_duration_ms=1000.0, total_cases=1,
                case_results=[CaseResult(
                    case_id="c1", title="Case 1", category="logic", status="passed",
                    score=score, duration_ms=1000.0, input_tokens=10, output_tokens=5,
                )],
            )
            asyncio.run(storage.save_run(DiagnosticRunRecord(
                run_id=run_id, tier="standard", status="completed", codex_model="gpt-5.4",
                benchmark_report=report,
            )))

        batch_calls: list[list[str]] = []
        original_get_runs = storage.get_runs

        async def spy_get_runs(run_ids: list[str]):
            batch_calls.append(list(run_ids))
            return await original_get_runs(run_ids)

        async def forbidden_get_run(_run_id: str):
            raise AssertionError("compare endpoint must batch via get_runs, not call get_run")

        monkeypatch.setattr(storage, "get_runs", spy_get_runs)
        monkeypatch.setattr(storage, "get_run", forbidden_get_run)

        resp = client.get("/api/compare", params={"run_ids": "run-b,run-a"})
        assert resp.status_code == 200
        body = resp.json()
        assert [item["run_id"] for item in body["runs"]] == ["run-b", "run-a"]
        assert body["cases"][0]["scores"] == {"run-b": 64.0, "run-a": 88.0}
        assert batch_calls == [["run-b", "run-a"]]

        assert client.get("/api/compare", params={"run_ids": "run-a,missing-id"}).status_code == 404
        assert client.get("/api/compare", params={"run_ids": "run-a,run-a"}).status_code == 422

        async def corrupt():
            async with storage._connect() as db:
                await db.execute("UPDATE diagnostic_runs SET payload_json='{' WHERE run_id='run-a'")
                await db.commit()

        asyncio.run(corrupt())
        assert client.get("/api/compare", params={"run_ids": "run-b,run-a"}).status_code == 500


@pytest.mark.parametrize("bad", [b"{", b"\xff"])
def test_adversarial_config_failed_backup(tmp_path, monkeypatch, bad):
    from core.config import ConfigIOError, ConfigManager

    manager = ConfigManager(tmp_path / "settings.json")
    manager.path.write_bytes(bad)
    monkeypatch.setattr(manager, "_backup_corrupt_file", lambda: None)
    with pytest.raises(ConfigIOError):
        manager.update({"theme": "dark"})
    assert manager.path.read_bytes() == bad


@pytest.mark.parametrize("code", [5, 32, 33, 87])
def test_adversarial_replace_boundaries(tmp_path, monkeypatch, code):
    from unittest.mock import Mock
    from core import config

    error = OSError("locked")
    error.winerror = code
    with monkeypatch.context() as patch:
        patch.setattr(config.sys, "platform", "win32")
        sleep = Mock()
        patch.setattr(config.time, "sleep", sleep)
        for failures in range(5):
            replace = Mock(side_effect=[error] * failures + [None])
            patch.setattr(config.os, "replace", replace)
            sleep.reset_mock()
            retries = 0 if code == 87 else 3
            if failures > retries:
                with pytest.raises(OSError) as exc:
                    config._atomic_replace(tmp_path / "a", tmp_path / "b")
                assert exc.value is error
            else:
                config._atomic_replace(tmp_path / "a", tmp_path / "b")
            assert replace.call_count == min(failures, retries) + 1
            assert sleep.call_count == min(failures, retries)


def test_adversarial_config_recovery_process(tmp_path):
    import subprocess
    from core.config import ConfigIOError, ConfigManager, process_file_lock

    path = tmp_path / "settings.json"
    manager = ConfigManager(path, lock_timeout_sec=0.05)
    worker = """
import sys
from pathlib import Path
from core.config import ConfigManager
manager = ConfigManager(Path(sys.argv[1]))
recover = manager._load_with_recovery_lock
def signal_ready():
    print('ready', flush=True)
    sys.stdin.readline()
    return recover()
manager._load_with_recovery_lock = signal_ready
settings = manager.load() if sys.argv[2] == 'load' else manager.preview_update({})
assert settings.theme == 'dark'
"""
    for mode in ("load", "preview"):
        path.write_bytes(b"{")
        with process_file_lock(manager._lock_path):
            with pytest.raises(ConfigIOError, match="超时"):
                manager.load() if mode == "load" else manager.preview_update({})
        with subprocess.Popen([sys.executable, "-c", worker, str(path), mode],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
            assert child.stdout.readline().strip() == "ready"
            manager.update({"theme": "dark"})
            child.communicate("continue\n", timeout=10)
            assert child.returncode == 0
        assert manager.load().theme == "dark"
    assert [p.read_bytes() for p in tmp_path.glob("*.corrupt.*")] == [b"{", b"{"]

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

import pytest
import yaml

# Recent Starlette releases prefer httpx2 for TestClient. Keep exercising the
# supported httpx fallback without changing this project's dependency ranges.
with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message=r"Using `httpx` with `starlette.testclient` is deprecated;.*")
    from fastapi.testclient import TestClient

from api import routes as api_routes, ws as ws_routes
from app import create_app
from core.models import (
    DataSourceType, DualChannelComparison, GatewayProbeResult, GatewayStatus, IPPureInfo,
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
        else:
            message = '{"subtotal_cents":795,"discount_cents":60,"shipping_cents":0,"total_cents":735}'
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
    assert client.put("/api/config", json={"proxy_override": "http://127.0.0.1:7890"}).status_code == 200
    assert client.get("/api/health").json() == {
        "status": "ok", "version": "0.1.0", "os": platform.system(), "arch": platform.machine(),
        "codex_found": True, "codex_path": sys.executable, "codex_version": "codex-test",
        "current_model": None, "current_reasoning_effort": None,
        "routing_mode": "manual_proxy", "active_run_id": None, "sniffer_running": False,
    }
    assert client.put("/api/config", json={"codex_model": "test-model"}).json()["codex_model"] == "test-model"
    assert client.get("/api/config").json()["notifications_enabled"] is False
    assert client.put("/api/config", json={"sniffer_port": -1}).status_code == 422
    assert [suite["id"] for suite in client.get("/api/suites").json()] == ["lite", "standard", "deep"]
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


def test_dashboard_static_files(api_client) -> None:
    client, _, _ = api_client
    for url, marker in (("/", "SanityCheck"), ("/static/app.js", "/ws/events"), ("/static/styles.css", ".dashboard")):
        response = client.get(url)
        assert response.status_code == 200
        assert marker in response.text


def test_codex_models_api_health_and_diagnostic_precedence(api_client, codex_home: Path) -> None:
    client, _, runner = api_client
    (codex_home / "config.toml").write_text(
        'model = "codex-current"\nmodel_reasoning_effort = "high"\n'
        '[model_providers.private]\napi_key = "sk-secret"\n',
        encoding="utf-8",
    )
    (codex_home / "models_cache.json").write_text(json.dumps({"models": [
        {"slug": "codex-current", "display_name": "Current Codex", "visibility": "hide",
         "supported_reasoning_levels": ["low", "high"]},
        {"slug": "hidden-codex", "visibility": "hide"},
        {"slug": "provider/codex:next", "priority": 1},
    ]}), encoding="utf-8")

    health = client.get("/api/health").json()
    assert health["current_model"] == "codex-current" and health["current_reasoning_effort"] == "high"
    models = client.get("/api/codex/models").json()
    assert models["source_available"] and models["current_model"] == "codex-current"
    assert [model["slug"] for model in models["models"]] == ["codex-current", "provider/codex:next"]
    assert models["models"][0]["is_current"] is True
    assert "sk-secret" not in client.get("/api/codex/models").text
    assert "sk-secret" not in client.get("/api/health").text

    def run_and_finish(**options: Any) -> dict[str, Any]:
        response = client.post("/api/diagnostics/run", json={"suite_id": "lite", "run_network": False, **options})
        assert response.status_code == 202, response.text
        run = response.json()
        with client.websocket_connect(f"/ws/events?run_id={run['run_id']}") as ws:
            for _ in range(12):
                frame = ws.receive_json()
                if frame["event"] == "run.completed":
                    assert frame["payload"]["status"] == "completed"
                    assert frame["payload"]["codex_model"] == run["codex_model"]
                    return run
        pytest.fail("The diagnostic never sent a completion event")

    automatic = run_and_finish()
    assert automatic["codex_model"] == "codex-current"
    assert runner.model_calls == [("codex-current", "high")] * 2

    assert client.put("/api/config", json={"codex_model": "configured-model"}).status_code == 200
    updated_models = client.get("/api/codex/models").json()
    assert updated_models["configured_model"] == "configured-model"
    assert run_and_finish()["codex_model"] == "configured-model"
    assert runner.model_calls[-2:] == [("configured-model", None)] * 2

    explicit = run_and_finish(codex_model="provider/codex:next", reasoning_effort="xhigh")
    assert explicit["codex_model"] == "provider/codex:next"
    assert runner.model_calls[-2:] == [("provider/codex:next", "xhigh")] * 2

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
        ["benchmark.case_started", "benchmark.codex_event", "benchmark.case_completed"] * 2
    ), "run.completed"]
    assert all(event["run_id"] == run_id for event in events)
    assert [event["seq"] for event in events] == sorted({event["seq"] for event in events})
    assert runner.turns == 2
    report = client.get(f"/api/diagnostics/{run_id}").json()
    assert report == events[-1]["payload"]
    assert report["status"] == "completed"
    assert client.get("/api/health").json()["active_run_id"] is None
    assert report["benchmark_report"]["passed_cases"] == 2
    assert report["benchmark_report"]["total_tokens"] == 60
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

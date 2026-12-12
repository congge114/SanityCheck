import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager
from time import monotonic, sleep
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import routes
from core.config import AppSettings
from core.models import BenchmarkReport, BenchmarkSuite, CaseResult, TokenizerDimensionMeasurement
from core.profiles import MODEL_VENDORS
from probe import tokenizer_fingerprint as fingerprint
from probe.codex_runner import CodexTurnOutput
from probe.runners.openai_api import OpenAIAPIRunner

EXPECTED_VENDOR_FAMILIES = {
    "openai": "openai_o200k",
    "anthropic": "anthropic_claude",
    "google": "google_gemini",
    "deepseek": "deepseek_qwen",
    "qwen": "deepseek_qwen",
    "zhipu": "deepseek_qwen",
}


@pytest.mark.parametrize("vendor", [entry.vendor_id for entry in MODEL_VENDORS])
def test_resolve_manual_vendor(vendor):
    family, label = fingerprint.resolve_expected_tokenizer_family(None, vendor_id=vendor)
    assert family == EXPECTED_VENDOR_FAMILIES.get(vendor, "unknown")
    assert label == fingerprint.FAMILY_LABELS[family]


@pytest.mark.parametrize(("model", "family"), [
    ("gpt-3.5-turbo", "openai_cl100k"),
    ("gpt-4", "openai_cl100k"),
    ("gpt-4-0613", "openai_cl100k"),
    ("gpt-4o", "openai_o200k"),
    ("gpt-4.1", "openai_o200k"),
    ("gpt-6.2-sol", "openai_o200k"),
    ("gpt-6.3-astra", "openai_o200k"),
    ("openai/gpt-6.3-astra", "openai_o200k"),
    ("claude-fable-5-2", "anthropic_claude"),
    ("gemini-4-carbon", "google_gemini"),
    ("deepseek-r1", "deepseek_qwen"),
    ("qwen3", "deepseek_qwen"),
    ("grok-4", "unknown"),
])
def test_resolve_model_family(model, family):
    assert fingerprint.resolve_expected_tokenizer_family(model) == (family, fingerprint.FAMILY_LABELS[family])


def measurements(family, **overrides):
    values = {name: profile[1] for name, profile in fingerprint.FAMILY_PROFILES[family].items()}
    values.update(overrides)
    return [
        TokenizerDimensionMeasurement(
            dimension=name, char_count=1000, input_tokens=100 + round(ratio * 1000),
            delta_tokens=round(ratio * 1000), ratio=ratio,
        )
        for name, ratio in values.items()
    ]


@pytest.mark.parametrize("family", list(fingerprint.FAMILY_PROFILES))
def test_matching_family(family):
    status, detected, _, distances, _, _ = fingerprint.classify_tokenizer_measurements(family, measurements(family))
    assert (status, detected, distances[family]) == ("matched", family, 0)


@pytest.mark.parametrize(("expected", "actual", "overrides"), [
    ("openai_o200k", "deepseek_qwen", {}),
    ("openai_o200k", "anthropic_claude", {}),
    ("openai_o200k", "google_gemini", {}),
    ("anthropic_claude", "deepseek_qwen", {}),
    ("google_gemini", "deepseek_qwen", {"cjk": 0.60}),
])
def test_cross_family_mismatch(expected, actual, overrides):
    status, detected, confidence, *_ = fingerprint.classify_tokenizer_measurements(
        expected, measurements(actual, **overrides),
    )
    assert (status, detected) == ("mismatch", actual)
    assert confidence >= 0.78


def test_stream_detects_spoofed_usage():
    evidence = fingerprint.analyze_stream_digit_chunks(["preface", " ", *"0123456789"])
    assert evidence.digit_chunks == 10 and evidence.digit_mode == "single_digit"
    status, _, confidence, *_ = fingerprint.classify_tokenizer_measurements(
        "openai_o200k", measurements("openai_o200k"), evidence,
    )
    assert status == "spoofed_usage" and confidence >= 0.93
    status, _, confidence, *_ = fingerprint.classify_tokenizer_measurements(
        "openai_o200k", measurements("deepseek_qwen"), evidence,
    )
    assert status == "mismatch" and confidence >= 0.90


def test_grouped_stream_and_minimum_evidence():
    chunks = ["123", "567", "21", "234", "91", "084", "89", "345"]
    assert fingerprint.analyze_stream_digit_chunks(chunks).digit_mode == "grouped_digits"
    assert fingerprint.analyze_stream_digit_chunks(chunks[:7]).digit_mode == "unknown"


@pytest.mark.parametrize(("expected", "ratios"), [
    ("unknown", measurements("google_gemini")),
    ("openai_o200k", measurements("openai_o200k", cjk=0, whitespace_code=0, multilingual=0)),
])
def test_inconclusive_classification(expected, ratios):
    assert fingerprint.classify_tokenizer_measurements(expected, ratios)[0] == "inconclusive"


class FakeCLI:
    agent_id = "codex"
    cli_info = None
    display_name = "Codex"
    supports_reasoning_effort = True

    def __init__(self, family, *, baseline=100, available=True):
        self.family = family
        self.baseline = baseline
        self.available = available
        self.calls = []

    async def detect_cli(self):
        return SimpleNamespace(available=self.available)

    async def execute_turn(self, prompt, sandbox_dir, **options):
        assert list(sandbox_dir.iterdir()) == []
        assert options["sandbox_mode"] == "read-only"
        assert options["timeout_sec"] == 35
        assert options["reasoning_effort"] == "low"
        self.calls.append((prompt, sandbox_dir))
        suffix = prompt.removeprefix(fingerprint.BASELINE_PREFIX)
        delta = next(
            (round(len(suffix) * fingerprint.FAMILY_PROFILES[self.family][key][1])
             for key, payload in fingerprint.PROBE_PAYLOADS.items() if suffix == payload),
            0,
        )
        return CodexTurnOutput(input_tokens=self.baseline + delta, output_tokens=1, exit_code=0)


def test_cli_differential_input_tokens():
    runner = FakeCLI("openai_o200k")
    report = asyncio.run(fingerprint.TokenizerFingerprinter(runner).run("gpt-4o"))
    assert report.status == "matched"
    assert report.baseline_input_tokens == 100
    assert [item.dimension for item in report.measurements] == ["digits", "cjk"]
    assert [item.delta_tokens for item in report.measurements] == [80, 158]
    assert report.total_tokens == 541
    directories = {directory for _, directory in runner.calls}
    assert len(directories) == 3 and all(not directory.exists() for directory in directories)


@pytest.mark.parametrize("runner", [
    FakeCLI("openai_o200k", baseline=0),
    FakeCLI("openai_o200k", available=False),
])
def test_cli_missing_usage_or_unavailable(runner):
    report = asyncio.run(fingerprint.TokenizerFingerprinter(runner).run("gpt-4o"))
    assert report.status == "inconclusive"
    assert report.summary


def test_api_concurrent_usage_probes_and_sse(monkeypatch):
    active = peak = 0
    attempted = []

    async def respond(request):
        nonlocal active, peak
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer test-key"
        body = json.loads(request.content)
        assert "tools" not in body
        prompt = body["messages"][0]["content"]
        if body.get("stream"):
            assert prompt.endswith(fingerprint.STREAM_ECHO_DIGITS)
            chunks = ["preface", " ", *fingerprint.STREAM_ECHO_DIGITS]
            events = [{"choices": [{"delta": {"content": chunk}}]} for chunk in chunks]
            events.append({"usage": {"total_tokens": 82}, "choices": []})
            content = "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"
            return httpx.Response(200, text=content, headers={"Content-Type": "text/event-stream"})
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0)
        active -= 1
        attempted.append(body)
        suffix = prompt.removeprefix(fingerprint.BASELINE_PREFIX)
        if not suffix and "max_tokens" in body:
            return httpx.Response(400, json={"error": "use max_completion_tokens"})
        delta = next(
            (round(len(suffix) * fingerprint.FAMILY_PROFILES["openai_o200k"][key][1])
             for key, payload in fingerprint.PROBE_PAYLOADS.items() if suffix == payload),
            0,
        )
        return httpx.Response(200, json={"usage": {"prompt_tokens": 50 + delta, "completion_tokens": 1}})

    async def client(settings, key, *, timeout):
        return httpx.AsyncClient(
            base_url="https://example.test/v1/", transport=httpx.MockTransport(respond),
            headers={"Authorization": f"Bearer {key}"}, timeout=timeout,
        )

    monkeypatch.setattr(fingerprint, "api_client", client)
    runner = OpenAIAPIRunner(AppSettings(openai_api_key="test-key"))
    report = asyncio.run(fingerprint.TokenizerFingerprinter(runner).run("gpt-4o"))
    assert peak == 5
    assert [body.get("max_tokens") for body in attempted].count(1) == 5
    assert [body.get("max_completion_tokens") for body in attempted].count(16) == 1
    assert report.status == "spoofed_usage"
    assert report.baseline_input_tokens == 50 and len(report.measurements) == 4
    assert report.stream_evidence.digit_chunks == 60
    assert report.stream_evidence.digit_mode == "single_digit"
    assert report.total_tokens == 82 + 5 * 51 + sum(item.delta_tokens for item in report.measurements)
    assert "test-key" not in report.model_dump_json()


@pytest.fixture
def diagnostic_app(tmp_path, monkeypatch):
    def setup(family):
        runner = FakeCLI(family)
        services = routes.AppServices(tmp_path, runner, None)
        services.config.update({"notifications_enabled": False})
        monkeypatch.setattr(routes, "read_codex_config", lambda: None)
        suite = BenchmarkSuite(
            id="standard", name="Fingerprint handoff", description="Test suite", tier="standard",
            metadata={"estimated_tokens": 100, "estimated_duration_sec": 1, "detection_confidence": 0.9}, cases=[],
        )
        monkeypatch.setattr(services.suites, "get_suite", lambda suite_id: suite)
        benchmark_calls = []

        async def run_suite(self, selected_suite, run_id, **kwargs):
            benchmark_calls.append(run_id)
            return BenchmarkReport(
                suite_id=selected_suite.id, tier=selected_suite.tier, weighted_score=96,
                case_results=[CaseResult(case_id="one", title="One", category="format", status="passed", score=96)],
            )

        monkeypatch.setattr(routes.BenchmarkEngine, "run_suite", run_suite)
        events = []
        publish = services.event_bus.publish

        async def capture(event, payload, run_id=None):
            events.append((event, payload, run_id))
            return await publish(event, payload, run_id)

        monkeypatch.setattr(services.event_bus, "publish", capture)

        @asynccontextmanager
        async def lifespan(app):
            await services.storage.init_db()
            yield

        app = FastAPI(lifespan=lifespan)
        app.state.services = services
        app.include_router(routes.router)
        return app, benchmark_calls, events, services.storage.db_path

    return setup


def run_diagnostic(client, **options):
    response = client.post("/api/diagnostics/run", json={
        "codex_model": "gpt-4o", "run_network": False, "run_tokenizer_check": True, **options,
    })
    assert response.status_code == 202, response.text
    run_id = response.json()["run_id"]
    deadline = monotonic() + 5
    while monotonic() < deadline:
        response = client.get(f"/api/diagnostics/{run_id}")
        assert response.status_code == 200, response.text
        record = response.json()
        if record["status"] != "running":
            assert record["status"] == "completed", record
            return record
        sleep(0.02)
    pytest.fail("Diagnostic did not complete")


@pytest.mark.parametrize(("family", "abort", "aborted"), [
    ("deepseek_qwen", True, True),
    ("deepseek_qwen", False, False),
    ("openai_o200k", True, False),
])
def test_diagnostic_gate(diagnostic_app, family, abort, aborted):
    app, benchmark_calls, events, db_path = diagnostic_app(family)
    with TestClient(app) as client:
        record = run_diagnostic(client, abort_on_tokenizer_mismatch=abort)
    report = record["tokenizer_report"]
    score = record["sanity_result"]
    assert score["tokenizer_report"] == report
    assert report["aborted_benchmark"] is aborted
    assert (record["benchmark_report"] is None) is aborted
    assert benchmark_calls == ([] if aborted else [record["run_id"]])
    if family == "openai_o200k":
        assert report["status"] == "matched"
        assert score["attribution_code"] != "TOKENIZER_FAMILY_MISMATCH"
    else:
        assert report["status"] == "mismatch"
        assert score["sanity_score"] <= 35
        assert score["attribution_code"] == "TOKENIZER_FAMILY_MISMATCH"
    assert [event for event, _, _ in events if event.startswith("tokenizer.")] == [
        "tokenizer.started", "tokenizer.completed",
    ]
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT tokenizer_status FROM diagnostic_runs").fetchone() == (report["status"],)


def test_standalone_endpoint_and_tokenizer_only_run(diagnostic_app):
    app, benchmark_calls, _, _ = diagnostic_app("openai_o200k")
    with TestClient(app) as client:
        response = client.post("/api/probe/tokenizer", json={"codex_model": "gpt-4o"})
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "matched"
        record = run_diagnostic(client, suite_id=None)
    assert record["benchmark_report"] is None and not benchmark_calls
    assert record["sanity_result"]["sanity_score"] == 75.0
    assert record["tokenizer_report"]["status"] == "matched"

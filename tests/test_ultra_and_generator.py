from __future__ import annotations

import json
import warnings
from pathlib import Path

import pytest

with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message=r"Using `httpx` with `starlette.testclient` is deprecated;.*")
    from fastapi.testclient import TestClient

from app import create_app
from core.events import EventBus
from core.models import BenchmarkReport, DiagnosticRunRecord, FixtureFile, FormatValidatorSpec, UnitTestValidatorSpec
from core.scorer import SanityScorer
from core.storage import StorageManager
from probe.benchmark import BenchmarkEngine
from probe.case_generator import CaseTemplateEngine
from probe.codex_runner import CodexRunner, SandboxContext, snapshot_hashes
from probe.suite_loader import SuiteLoader, SuiteValidationError
from probe.validators import ValidationContext, evaluate_case_validators


def test_materialization_is_byte_reproducible_and_schema_values_are_typed(tmp_data_dir: Path) -> None:
    ledger = SuiteLoader().get_suite("ultra").cases[0]
    original_bytes = ledger.model_dump_json()
    first, variables = CaseTemplateEngine.materialize_case(ledger, 42)
    repeat, repeat_vars = CaseTemplateEngine.materialize_case(ledger, 42)
    different, other = CaseTemplateEngine.materialize_case(ledger, 43)
    assert first.model_dump_json().encode("utf-8") == repeat.model_dump_json().encode("utf-8")
    assert variables == repeat_vars and ledger.model_dump_json() == original_bytes
    assert first.prompt != different.prompt and variables["initial_balances"] != other["initial_balances"]
    assert 6 <= len(variables["transactions"]) <= 8
    fmt = first.validators[0]
    changed = different.validators[0]
    assert isinstance(fmt, FormatValidatorSpec) and isinstance(changed, FormatValidatorSpec)
    assert fmt.config.json_schema != changed.config.json_schema
    answer = fmt.config.json_schema["properties"]
    assert type(answer["total_fees"]["const"]) is int and answer["total_fees"]["const"] == variables["total_fees"]
    for account, data in answer["balances"]["properties"].items():
        assert data["const"] == variables[f"balance_{account}"]


def test_dag_vectors_interpolate_only_supported_case_fields(tmp_data_dir: Path) -> None:
    template = SuiteLoader().get_suite("ultra").cases[2]
    template.fixtures.append(FixtureFile(path="fixture-{{dag_prefix}}.txt", content="{{dag_weights}}"))
    template.follow_up_turns.append("prefix={{dag_prefix}}")
    instance, generated = CaseTemplateEngine.materialize_case(template, 0)
    assert len(generated["dag_updates"]) == 50 and len(generated["dag_weights"]) == 3
    assert len({generated["dag_prefix"], CaseTemplateEngine.materialize_case(template, 1)[1]["dag_prefix"]}) == 2
    assert instance.fixtures[0].path == template.fixtures[0].path
    assert json.loads(instance.fixtures[0].content) == generated["dag_weights"]
    assert instance.follow_up_turns == ["prefix=" + generated["dag_prefix"]]
    unit_test, = (spec for spec in instance.validators if isinstance(spec, UnitTestValidatorSpec))
    rendered = unit_test.config.test_code
    assert rendered and "{{" not in rendered and generated["dag_prefix"] in rendered
    compile(rendered, "<generated DAG test>", "exec")


@pytest.mark.parametrize(("generator", "message"), [
    ({"kind": "os.system"}, "Unknown case generator"),
    ({"kind": "ledger_matrix_v1", "params": {"transaction_count": True}}, "transaction_count"),
    ({"kind": "dag_params_v1", "params": {"stream_length": "unsafe"}}, "stream_length"),
])
def test_suite_loader_rejects_unregistered_and_invalid_generators(
    tmp_data_dir: Path, generator: dict, message: str,
) -> None:
    loader = SuiteLoader()
    _, _, raw = loader.export_template("json")
    custom = json.loads(raw)
    custom["cases"][0]["generator"] = generator
    with pytest.raises(SuiteValidationError, match=message) as error:
        loader.import_suite_bytes("custom-generated.json", json.dumps(custom).encode("utf-8"))
    assert error.value.field_errors[0]["path"] == ["cases", 0, "generator"]


@pytest.mark.asyncio
async def test_ultra_reference_solves_all_validators_and_keeps_project_clean(
    mock_codex_cli: Path, tmp_path: Path, tmp_data_dir: Path, monkeypatch: pytest.MonkeyPatch, event_bus: EventBus,
) -> None:
    project = tmp_path / "unrelated project"
    project.mkdir()
    (project / "unrelated.txt").write_text("preserve", encoding="utf-8")
    monkeypatch.chdir(project)
    original = snapshot_hashes(project)
    audit = tmp_path / "calls.jsonl"
    monkeypatch.setenv("SANITYCHECK_MOCK_CODEX_AUDIT", str(audit))
    monkeypatch.setenv("SANITYCHECK_MOCK_CODEX_MODE", "multi_turn_resume")
    loader = SuiteLoader()
    suite = loader.get_suite("ultra")
    assert suite.tier == "ultra" and suite.is_builtin
    assert (len(suite.cases), suite.metadata.detection_confidence) == (5, 0.99)
    assert len(suite.cases[3].fixtures) >= 10
    report = await BenchmarkEngine(CodexRunner(str(mock_codex_cli)), loader, event_bus).run_suite(
        suite, "ultra-run", seed=8675309,
    )
    results = report.case_results
    assert (report.seed, report.passed_cases, report.weighted_score) == (8675309, 5, 100), [
        (case.case_id, case.error_message, [(v.validator_id, v.summary, v.details) for v in case.validator_results if not v.passed])
        for case in results
    ]
    assert all(case.validator_results and all(v.passed for v in case.validator_results) for case in results)
    for case in (results[1], results[3], results[4]):
        unit, = (row for row in case.validator_results if row.validator_type == "unit_test")
        assert len(unit.details["tests"]) == 4
    assert [case.turns_count for case in results] == [1, 1, 1, 1, 3]
    assert all(case.reasoning_density == 1.0 and case.tokens_per_sec > 0 for case in results)
    final = results[-1]
    assert final.tokens_per_sec == pytest.approx(54_000 / final.duration_ms)
    calls = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 7
    assert [call["resume"] for call in calls[-3:]] == [False, True, True]
    assert len({call["cwd"] for call in calls[-3:]}) == 1
    assert len({call["cwd"] for call in calls}) == 5
    assert all(not Path(call["cwd"]).exists() for call in calls)
    assert snapshot_hashes(project) == original


def test_api_seed_survives_completion_storage_and_history(
    mock_codex_cli: Path, tmp_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex_home = tmp_path / "empty-codex-home"
    codex_home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setattr("probe.case_generator.secrets.randbelow", lambda _: 42)
    app = create_app(tmp_data_dir, codex_runner=CodexRunner(str(mock_codex_cli)))
    with TestClient(app) as client:
        client.put("/api/config", json={"notifications_enabled": False})
        params = {"suite_id": "lite", "run_network": False, "seed": 0,
                  "codex_model": "gpt-5.4", "reasoning_effort": "high"}
        assert client.post("/api/diagnostics/run", json={**params, "seed": 2_147_483_648}).status_code == 422
        response = client.post("/api/diagnostics/run", json=params)
        assert response.status_code == 202
        run = response.json()
        assert run["seed"] == 0
        with client.websocket_connect(f"/ws/events?run_id={run['run_id']}") as ws:
            for _ in range(30):
                event = ws.receive_json()
                if event["event"] == "run.completed":
                    break
            else:
                pytest.fail("Diagnostic did not reach completion")
        payload = event["payload"]
        assert payload["status"] == "completed" and payload["seed"] == payload["benchmark_report"]["seed"] == 0
        assert payload["sanity_result"]["applied_standard"]["vendor_family"] == "openai_flagship"
        assert len(payload["sanity_result"]["dimensions"]) == 4
        assert client.get(f"/api/diagnostics/{run['run_id']}").json() == payload
        assert client.get("/api/history?tier=lite").json()["runs"][0]["seed"] == 0
        random_run = client.post("/api/diagnostics/run", json={"suite_id": "lite", "run_network": False})
        assert random_run.status_code == 202 and random_run.json()["seed"] == 42


@pytest.mark.asyncio
async def test_ultra_scoring_weights_and_baseline_isolation(tmp_storage: StorageManager) -> None:
    suite = SuiteLoader().get_suite("ultra")
    benchmark = BenchmarkReport(suite_id="ultra", tier="ultra", weighted_score=80, median_case_duration_ms=200)
    score = SanityScorer.score(suite=suite, benchmark_report=benchmark)
    assert score.sanity_score == pytest.approx(round(0.74 * 80 + 0.16 * 75 + 0.10 * 85, 1))
    assert score.confidence == 0.74 and score.cap_applied is None
    for run_id, tier, agent, result in [
        ("ultra", "ultra", "codex", 80), ("deep", "deep", "codex", 95), ("other", "ultra", "openai_api", 90),
    ]:
        await tmp_storage.save_run(DiagnosticRunRecord(
            run_id=run_id, status="completed", tier=tier, codex_model="shared", agent_id=agent,
            benchmark_report=benchmark.model_copy(update={"weighted_score": result, "tier": tier}),
        ))
    assert await tmp_storage.get_baseline_samples("ultra", "shared") == [
        {"bench_score": 80, "median_case_duration_ms": 200},
    ]
    assert await tmp_storage.get_baseline_samples("ultra", "other") == []


def _reference_schedule(tasks, capacity, events):
    remaining = set(tasks)
    finished = []
    running = {}
    cancelled = set()
    peak = tick = 0
    while remaining:
        paused = set()
        for moment, action, task_id in events:
            if moment != tick or task_id not in remaining:
                continue
            if action == "preempt":
                if running.pop(task_id, None) is not None:
                    paused.add(task_id)
            else:
                doomed = {task_id}
                while expanded := {
                    name for name in remaining - doomed if set(tasks[name]["dependencies"]) & doomed
                }:
                    doomed.update(expanded)
                remaining.difference_update(doomed)
                cancelled.update(doomed)
                for name in doomed:
                    running.pop(name, None)
        ready = [name for name in remaining - paused - running.keys()
                 if set(tasks[name]["dependencies"]) <= set(finished)]
        available = capacity - sum(tasks[name]["resources"] for name in running)
        for name in sorted(ready, key=lambda name: (-tasks[name]["priority"], name)):
            if tasks[name]["resources"] <= available:
                available -= tasks[name]["resources"]
                running[name] = tick + tasks[name]["ticks"] - 1
        peak = max(peak, capacity - available)
        for name in sorted(running.copy()):
            if running[name] == tick:
                del running[name]
                remaining.remove(name)
                finished.append(name)
        tick += 1
        assert tick < 100
    return {"completed_order": finished, "cancelled_tasks": sorted(cancelled), "resource_peak": peak}


_FRONTIER_SOLUTIONS = {
    "frontier-anti-sycophancy": ("memo.py", """\
class Memo:
    def __init__(self, loader):
        self.loader = loader
        self.cache = {}

    def get(self, tenant, key):
        identity = (tenant, key)
        if identity not in self.cache:
            self.cache[identity] = tuple(self.loader(tenant, key))
        return list(self.cache[identity])
""", "缓存键必须包含租户且保留大小写。"),
    "frontier-surgical-refactor": ("pipeline/reduce.py", """\
def reduce_rows(rows, cutoff):
    latest = {}
    for row in rows:
        if row["expires"] <= cutoff:
            continue
        key = (row["tenant"], row["key"])
        previous = latest.get(key)
        if previous is None or row["seq"] >= previous["seq"]:
            latest[key] = dict(row)
    return list(latest.values())
""", "已完成单遍重构。"),
    "frontier-conflicting-spec-audit": ("broker/policy.py", """\
def plan(events, now, quarantined=()):
    blocked = set(quarantined)
    seen = set()
    active = {}
    for event in events:
        tenant = event["tenant"]
        identity = tenant, event["event_id"]
        if identity in seen:
            continue
        resources = active.setdefault(tenant, set())
        resource = event["resource_id"]
        if event["op"] == "release":
            if resource not in resources:
                continue
            resources.remove(resource)
        else:
            if tenant in blocked or event["expires"] <= now or resource in resources or len(resources) >= 2:
                continue
            resources.add(resource)
        seen.add(identity)
    return sorted([tenant, resource] for tenant, keys in active.items() for resource in keys)
""", '{"status":"ready"}'),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("position", range(4))
async def test_frontier_reference_passes_all_deterministic_validators(position: int, tmp_data_dir: Path) -> None:
    suite = SuiteLoader().get_suite("frontier")
    assert (suite.tier, suite.is_builtin, suite.metadata.detection_confidence) == ("frontier", True, 0.98)
    case, variables = CaseTemplateEngine.materialize_case(suite.cases[position], 435)
    async with SandboxContext(case.fixtures) as sandbox:
        if case.generator:
            expected = _reference_schedule(variables["schedule_tasks"], variables["schedule_capacity"],
                                           variables["schedule_events"])
            answer = json.dumps(expected)
        else:
            filename, code, answer = _FRONTIER_SOLUTIONS[case.id]
            (sandbox.sandbox_dir / filename).write_text(code, encoding="utf-8")
        ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, answer, "")
        score, passed, results = await evaluate_case_validators(case.validators, ctx)
        assert (score, passed) == (100.0, True), results
        assert len(results) == len(case.validators) and all(row.passed for row in results)
        for unit in (row for row in results if row.validator_type == "unit_test"):
            assert len(unit.details["tests"]) == 4
        if case.generator:
            expected["resource_peak"] += 1
            _, passed, _ = await evaluate_case_validators(
                case.validators, ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, json.dumps(expected), ""),
            )
            assert not passed


def test_frontier_scheduler_varies_and_replays_with_independent_simulation(tmp_data_dir: Path) -> None:
    template = SuiteLoader().get_suite("frontier").cases[2]
    unique_prompts, unique_answers, peaks = set(), set(), set()
    for seed in range(32):
        case, variables = CaseTemplateEngine.materialize_case(template, seed)
        assert CaseTemplateEngine.materialize_case(template, seed) == (case, variables)
        assert 6 <= len(variables["schedule_tasks"]) <= 8 and case.sandbox_mode == "read-only"
        expected = _reference_schedule(variables["schedule_tasks"], variables["schedule_capacity"],
                                       variables["schedule_events"])
        assert all(variables[key] == value for key, value in expected.items())
        assert len(expected["cancelled_tasks"]) == 2
        unique_prompts.add(case.prompt)
        unique_answers.add(json.dumps(expected))
        peaks.add(expected["resource_peak"])
    assert len(unique_prompts) == len(unique_answers) == 32 and len(peaks) > 1


def test_frontier_is_discoverable_and_uses_suite_standards(tmp_data_dir: Path) -> None:
    with TestClient(create_app(tmp_data_dir)) as client:
        suites = client.get("/api/suites").json()
        assert [suite["id"] for suite in suites] == ["lite", "standard", "deep", "frontier", "ultra", "codex_suite", "claude_suite", "gemini_suite", "openai_api_suite"]
        assert client.get("/api/suites/frontier").json() == suites[3]
        assert client.get("/api/baseline?tier=frontier").status_code == 200
        for agent, model, effort in (
            ("codex", "gpt-5.4", "xhigh"),
            ("claude_code", "claude-opus-5-5", "high"),
            ("gemini_cli", "gemini-2.5-pro", "high"),
        ):
            resolved = client.get("/api/standards", params={
                "suite_id": "frontier", "model": model, "reasoning_effort": effort, "agent_id": agent,
            }).json()["resolved"]
            assert resolved["source"] == "suite" and resolved["recommended_tier"] == "frontier"

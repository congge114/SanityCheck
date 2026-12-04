from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from time import perf_counter
from typing import Any
from unittest.mock import AsyncMock

import pytest
import yaml

from core.events import EventBus
from probe.benchmark import BenchmarkEngine, _codex_event_preview
from probe.codex_runner import CodexCLIInfo, CodexRunner, SandboxContext, snapshot_hashes
from probe.suite_loader import SuiteLoader, SuiteValidationError


def test_builtin_suites_and_template(tmp_data_dir: Path) -> None:
    loader = SuiteLoader()
    assert [(suite.id, len(suite.cases), suite.metadata.detection_confidence) for suite in loader.list_all_suites()] == [
        ("lite", 2, 0.78), ("standard", 4, 0.91), ("deep", 7, 0.97),
    ]
    for fmt in ("yaml", "json"):
        filename, media, content = loader.export_template(fmt)
        assert filename == f"template.{fmt}"
        assert media in {"application/yaml", "application/json"}
        assert yaml.safe_load(content)["tier"] == "custom"
        assert len(yaml.safe_load(content)["cases"][0]["validators"]) == 4


def custom_data(loader: SuiteLoader, suite_id: str) -> dict[str, Any]:
    _, _, content = loader.export_template("json")
    data = json.loads(content)
    data["id"] = suite_id
    del data["metadata"]["detection_confidence"]
    return data


def test_custom_yaml_json_import_and_delete(tmp_data_dir: Path) -> None:
    loader = SuiteLoader()
    first = loader.import_suite_bytes(
        "upload.yaml", yaml.safe_dump(custom_data(loader, "custom-yaml")).encode("utf-8"),
    )
    second = loader.import_suite_bytes(
        "upload.json", json.dumps(custom_data(loader, "custom-json")).encode("utf-8"),
    )
    assert first.metadata.detection_confidence == second.metadata.detection_confidence == 0.85
    assert loader.get_suite("custom-yaml") == first and loader.get_suite("custom-json") == second
    assert [suite.id for suite in loader.list_all_suites()][:3] == ["lite", "standard", "deep"]
    assert loader.import_suite_bytes(
        "same.yml", yaml.safe_dump(custom_data(loader, "custom-yaml")).encode("utf-8"),
    ) == first
    loader.delete_custom_suite("custom-yaml")
    with pytest.raises(KeyError):
        loader.get_suite("custom-yaml")
    with pytest.raises(PermissionError):
        loader.delete_custom_suite("deep")


def test_custom_rejects_unsafe_yaml_schema_paths_and_reserved_id(tmp_data_dir: Path) -> None:
    loader = SuiteLoader()
    with pytest.raises(SuiteValidationError) as schema_error:
        loader.import_suite_bytes("broken.json", b'{"id":"broken","name":3}')
    assert any(issue["path"] == ["name"] for issue in schema_error.value.field_errors)
    with pytest.raises(SuiteValidationError, match="Invalid .yaml input"):
        loader.import_suite_bytes("unsafe.yaml", b"!!python/object:builtins.object {}")
    with pytest.raises(SuiteValidationError, match="2 MB"):
        loader.import_suite_bytes("oversize.yaml", b" " * (2 * 1024 * 1024 + 1))
    data = custom_data(loader, "bad-path")
    data["cases"][0]["fixtures"][0]["path"] = "../escape.py"
    with pytest.raises(SuiteValidationError) as path_error:
        loader.import_suite_bytes("traversal.json", json.dumps(data).encode("utf-8"))
    assert path_error.value.field_errors[0]["path"] == ["cases", 0, "fixtures", 0, "path"]
    data = custom_data(loader, "bad-validator-path")
    data["cases"][0]["validators"][0]["config"]["target_file"] = r"C:\outside.py"
    with pytest.raises(SuiteValidationError, match="target_file"):
        loader.import_suite_bytes("traversal.json", json.dumps(data).encode("utf-8"))
    with pytest.raises(SuiteValidationError, match="unreserved ID"):
        loader.import_suite_bytes("collision.json", json.dumps(custom_data(loader, "LITE")).encode("utf-8"))
    with pytest.raises(SuiteValidationError, match="filename"):
        loader.import_suite_bytes("../upload.yml", b"{}")


def test_custom_suite_case_limit(tmp_data_dir: Path) -> None:
    loader = SuiteLoader()
    data = custom_data(loader, "case-limit")
    case = data["cases"][0]
    data["cases"] = [{**case, "id": f"case-{index}"} for index in range(20)]
    assert len(loader.import_suite_bytes("limit.json", json.dumps(data).encode("utf-8")).cases) == 20
    data["id"] = "too-many"
    data["cases"].append({**case, "id": "case-20"})
    with pytest.raises(SuiteValidationError) as error:
        loader.import_suite_bytes("too-many.json", json.dumps(data).encode("utf-8"))
    assert any(issue["path"] == ["cases"] for issue in error.value.field_errors)


@pytest.mark.asyncio
async def test_missing_cli_stops_before_starting_cases(
    tmp_data_dir: Path, monkeypatch: pytest.MonkeyPatch, event_bus: EventBus,
) -> None:
    loader = SuiteLoader()
    runner = CodexRunner()
    detect = AsyncMock(return_value=CodexCLIInfo(error="Codex CLI was not found"))
    execute = AsyncMock()
    monkeypatch.setattr(runner, "detect_cli", detect)
    monkeypatch.setattr(runner, "execute_turn", execute)
    report = await BenchmarkEngine(runner, loader, event_bus).run_suite(loader.get_suite("deep"), "missing-cli")
    detect.assert_awaited_once_with()
    execute.assert_not_awaited()
    assert report.suite_id == "deep" and report.total_cases == 0 and report.case_results == []
    stream = event_bus.subscribe("missing-cli")
    try:
        event = await asyncio.wait_for(anext(stream), timeout=1)
    finally:
        await stream.aclose()
    assert event.seq == 1 and event.event == "log.line"
    assert event.payload == {"level": "error", "module": "benchmark", "message": "Codex CLI was not found"}


def test_codex_event_preview_truncates_text_and_uses_command() -> None:
    assert _codex_event_preview({
        "type": "item.completed", "item": {"type": "agent_message", "text": "汉" * 201},
    }) == ("agent_message", "汉" * 200)
    assert _codex_event_preview({
        "type": "item.started", "item": {"type": "command_execution", "command": "python main.py"},
    }) == ("command_execution", "python main.py")
    assert _codex_event_preview({"type": "turn.completed"}) == ("turn.completed", "turn.completed")


def audit_calls(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.asyncio
async def test_deep_mock_run_aggregates_events_resume_and_preserves_cwd(
    mock_codex_cli: Path, tmp_path: Path, tmp_data_dir: Path, monkeypatch: pytest.MonkeyPatch, event_bus: EventBus,
) -> None:
    audit = tmp_path / "audit.jsonl"
    monkeypatch.setenv("SANITYCHECK_MOCK_CODEX_AUDIT", str(audit))
    monkeypatch.setenv("SANITYCHECK_MOCK_CODEX_MODE", "multi_turn_resume")
    project = tmp_path / "current project"
    project.mkdir()
    (project / "keep.py").write_text("print('untouched')\n", encoding="utf-8")
    before = snapshot_hashes(project)
    monkeypatch.chdir(project)
    loader = SuiteLoader()
    runner = CodexRunner(str(mock_codex_cli))
    suite = loader.get_suite("deep")
    report = await BenchmarkEngine(runner, loader, event_bus).run_suite(
        suite, "deep-run", codex_model="mock-model",
    )
    assert (report.total_cases, report.passed_cases, report.pass_rate, report.weighted_score) == (7, 7, 1, 100), (
        [(result.case_id, result.error_message, result.validator_results) for result in report.case_results]
    )
    assert report.total_tokens == 8 * (12 + 6)
    assert report.codex_version == "codex-cli mock-1.0"
    assert report.codex_model == "mock-model"
    assert 0 < report.median_case_duration_ms <= report.total_duration_ms
    assert (report.case_results[-1].input_tokens, report.case_results[-1].cached_input_tokens,
            report.case_results[-1].output_tokens, report.case_results[-1].reasoning_events_count) == (24, 8, 12, 2)
    calls = audit_calls(audit)
    assert len(calls) == 8 and sum(call["resume"] for call in calls) == 1
    assert calls[-1]["cwd"] == calls[-2]["cwd"] and "第 2 轮" in calls[-1]["prompt"]
    assert len({call["cwd"] for call in calls}) == 7
    assert all(not Path(call["cwd"]).exists() for call in calls)
    assert snapshot_hashes(project) == before
    async with asyncio.timeout(2):
        stream = event_bus.subscribe("deep-run")
        try:
            events = [await anext(stream) for _ in range(2 * 7 + 4 * 8)]
        finally:
            await stream.aclose()
    assert [event.payload for event in events if event.event == "benchmark.case_started"] == [
        {"index": index, "total": len(suite.cases), "case_id": case.id, "title": case.title,
         "category": case.category}
        for index, case in enumerate(suite.cases, start=1)
    ]
    assert events[-1].event == "benchmark.case_completed"
    assert any(event.event == "benchmark.codex_event" and event.payload["turn"] == 2
               and event.payload["event"]["type"] == "turn.completed"
               and event.payload["item_type"] == "turn.completed" for event in events)
    assert any(event.event == "benchmark.codex_event" and event.payload["item_type"] == "reasoning"
               and event.payload["preview"] == "mock"
               and event.payload["event"]["item"]["type"] == "reasoning" for event in events)


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "failed_case"), [("ast_violation", 1), ("bad_format", 0)])
async def test_mock_required_failures(
    mode: str, failed_case: int, mock_codex_cli: Path, tmp_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch, event_bus: EventBus,
) -> None:
    monkeypatch.setenv("SANITYCHECK_MOCK_CODEX_MODE", mode)
    loader = SuiteLoader()
    report = await BenchmarkEngine(CodexRunner(str(mock_codex_cli)), loader, event_bus).run_suite(
        loader.get_suite("lite"), mode,
    )
    assert report.total_cases == 2 and report.passed_cases == 1
    assert report.case_results[failed_case].status == "failed"
    assert report.case_results[failed_case].score <= 40


@pytest.mark.asyncio
async def test_runner_long_unicode_stdin_and_raw_fallback(
    mock_codex_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    audit = tmp_path / "stdin.jsonl"
    monkeypatch.setenv("SANITYCHECK_MOCK_CODEX_AUDIT", str(audit))
    monkeypatch.setenv("SANITYCHECK_MOCK_CODEX_MODE", "raw_stdout")
    prompt = "长输入 'quoted' \"quoted\" 🧪\n" * 1500
    runner = CodexRunner(str(mock_codex_cli))
    cli = await runner.detect_cli()
    assert cli.available and "--model" in cli.supported_flags
    async with SandboxContext() as sandbox:
        output = await runner.execute_turn(prompt, sandbox.sandbox_dir)
        assert output.exit_code == 0 and output.agent_message.splitlines() == ['{"status":"ready"}']
        assert output.agent_message.endswith("\n")
        assert output.input_tokens == 12 and output.output_tokens == 6 and output.reasoning_events_count == 0
    assert audit_calls(audit)[0]["prompt"] == prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [False, True])
async def test_timeout_and_cancel_kill_and_remove_sandbox(
    cancelled: bool, mock_codex_cli: Path, tmp_path: Path, tmp_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch, event_bus: EventBus,
) -> None:
    audit = tmp_path / "hang.jsonl"
    monkeypatch.setenv("SANITYCHECK_MOCK_CODEX_AUDIT", str(audit))
    monkeypatch.setenv("SANITYCHECK_MOCK_CODEX_MODE", "hang_timeout")
    loader = SuiteLoader()
    runner = CodexRunner(str(mock_codex_cli))
    assert (await runner.detect_cli()).available
    suite = loader.get_suite("lite")
    suite.cases[0].timeout_sec = 1 if not cancelled else 15
    cancel = asyncio.Event()

    async def trigger() -> None:
        async with asyncio.timeout(4):
            while not audit.exists():
                await asyncio.sleep(0.02)
        cancel.set()

    started = perf_counter()
    engine = BenchmarkEngine(runner, loader, event_bus)
    if cancelled:
        results = await asyncio.gather(engine.run_suite(suite, "cancel", cancel_event=cancel), trigger())
        report = results[0]
        assert report.total_cases == 1 and report.case_results[0].status == "cancelled"
    else:
        suite.cases = suite.cases[:1]
        report = await engine.run_suite(suite, "timeout")
        assert report.total_cases == 1 and report.case_results[0].status == "timeout"
    assert perf_counter() - started < 5
    call, = audit_calls(audit)
    assert not Path(call["cwd"]).exists()
    if os.name != "nt":
        async with asyncio.timeout(1):
            for pid in (call["pid"], call["child_pid"]):
                while True:
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        break
                    await asyncio.sleep(0.02)

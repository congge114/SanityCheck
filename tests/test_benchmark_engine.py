from __future__ import annotations

import asyncio
import json
import os
import sys
from itertools import cycle
from pathlib import Path
from time import perf_counter
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
import yaml

from core.events import EventBus
from core.models import CaseResult, FixtureFile, SandboxStateConfig, SandboxStateValidatorSpec, VisionCaptchaValidatorSpec
from probe import benchmark as benchmark_module, captcha_gen, codex_runner as runner_module
from probe.benchmark import BenchmarkEngine, _automatic_idle_timeout, _codex_event_preview, _effective_case_budgets
from probe.codex_runner import (
    CodexCLIInfo, CodexRunner, CodexTurnOutput, SandboxContext, _consume_event, run_cli_turn, snapshot_hashes,
)
from probe.suite_loader import SuiteLoader, SuiteValidationError


@pytest.mark.parametrize(("effort", "timeout", "turns", "multiplier", "expected"), [
    ("low", 100, 1, 1.0, (100, 100, 45)),
    ("minimal", 100, 1, 1.0, (100, 100, 45)),
    ("none", 100, 1, 1.0, (100, 100, 45)),
    (None, 100, 1, 1.0, (125, 125, 45)),
    ("medium", 100, 2, 1.0, (125, 218.75, 45)),
    ("high", 100, 2, 1.5, (240, 420, 45)),
    ("xhigh", 100, 3, 1.0, (200, 500, 45)),
    ("max", 100, 3, 0.5, (100, 250, 45)),
    ("ultra", 100, 3, 4.0, (600, 900, 45)),
    ("xhigh", 1, 2, 1.0, (1, 1.75, 5)),
    ("high", 5, 1, 2.0, (10, 10, 5)),
    ("medium", 9, 3, 1.0, (9, 22.5, 9)),
])
def test_effective_case_budgets(
    effort: str | None, timeout: int, turns: int, multiplier: float,
    expected: tuple[float, float, float], tmp_data_dir: Path,
) -> None:
    case = SuiteLoader().get_suite("lite").cases[0]
    case.timeout_sec = timeout
    case.follow_up_turns = ["继续"] * (turns - 1)
    assert _effective_case_budgets(case, effort, multiplier) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("second_times_out", [False, True])
@pytest.mark.parametrize("first_elapsed", [95, 125], ids=["nominal", "extended"])
async def test_follow_up_receives_remaining_independent_turn_budget(
    tmp_data_dir: Path, event_bus: EventBus, monkeypatch: pytest.MonkeyPatch, second_times_out: bool,
    first_elapsed: int,
) -> None:
    loader = SuiteLoader()
    suite = loader.get_suite("lite")
    suite.cases = suite.cases[:1]
    case = suite.cases[0]
    case.timeout_sec = 100
    case.follow_up_turns = ["续轮"]
    clock = 10.0
    limits = []

    async def execute(*args, timeout_sec: float, **kwargs) -> CodexTurnOutput:
        nonlocal clock
        limits.append(timeout_sec)
        if len(limits) == 1:
            clock += first_elapsed
        assert kwargs["active_grace_sec"] == 50
        return CodexTurnOutput(
            exit_code=0, thread_id="thread", input_tokens=12, reasoning_tokens=21,
            reasoning_duration_ms=200, timed_out=len(limits) == 2 and second_times_out, saw_stream_activity=True,
        )

    monkeypatch.setattr(benchmark_module, "perf_counter", lambda: clock)
    runner = CodexRunner()
    runner.cli_info = CodexCLIInfo(binary=Path("mock"))
    monkeypatch.setattr(runner, "execute_turn", execute)
    evaluate = AsyncMock(return_value=(100.0, True, []))
    monkeypatch.setattr(benchmark_module, "evaluate_case_validators", evaluate)
    report = await BenchmarkEngine(runner, loader, event_bus).run_suite(suite, "multiturn", reasoning_effort="low")
    result, = report.case_results
    remaining = 175 - min(100, first_elapsed)
    assert limits == [100, remaining] and result.turns_count == 2
    assert (result.input_tokens, result.reasoning_tokens, result.reasoning_duration_ms) == (24, 42, 400)
    if second_times_out:
        assert result.status == "timeout" and f"第 2/2 轮模型响应超时（上限 {remaining}s" in result.error_message
        evaluate.assert_not_awaited()
    else:
        assert result.status == "passed"
        evaluate.assert_awaited_once()


@pytest.mark.asyncio
async def test_model_timeout_message_at_single_turn_hard_cap(
    tmp_data_dir: Path, event_bus: EventBus, monkeypatch: pytest.MonkeyPatch,
) -> None:
    loader = SuiteLoader()
    suite = loader.get_suite("lite")
    suite.cases = suite.cases[:1]
    suite.cases[0].timeout_sec = 120
    runner = CodexRunner()
    runner.cli_info = CodexCLIInfo(binary=Path("mock"))
    execute = AsyncMock(return_value=CodexTurnOutput(timed_out=True, saw_stream_activity=True))
    monkeypatch.setattr(runner, "execute_turn", execute)
    monkeypatch.setattr(benchmark_module, "perf_counter", lambda: 10.0)

    report = await BenchmarkEngine(runner, loader, event_bus, timeout_multiplier=4.0).run_suite(suite, "hard-cap")

    execute.assert_awaited_once()
    assert execute.await_args.kwargs["timeout_sec"] == 600
    result, = report.case_results
    assert result.status == "timeout"
    assert "已达单轮硬上限 600s" in result.error_message
    assert "调大超时倍率" not in result.error_message


@pytest.mark.asyncio
async def test_local_validation_outlives_case_model_budget(
    tmp_data_dir: Path, event_bus: EventBus, monkeypatch: pytest.MonkeyPatch,
) -> None:
    loader = SuiteLoader()
    suite = loader.get_suite("lite")
    suite.cases = suite.cases[:1]
    suite.cases[0].timeout_sec = 1
    runner = CodexRunner()
    runner.cli_info = CodexCLIInfo(binary=Path("mock"))
    monkeypatch.setattr(runner, "execute_turn", AsyncMock(return_value=CodexTurnOutput(exit_code=0, output_tokens=9)))

    async def evaluate(specs, ctx):
        assert ctx.judge_deadline - perf_counter() == pytest.approx(5, abs=0.1)
        await asyncio.sleep(1.1)
        return 100.0, True, []

    monkeypatch.setattr(benchmark_module, "evaluate_case_validators", evaluate)
    report = await BenchmarkEngine(runner, loader, event_bus).run_suite(suite, "validation", reasoning_effort="xhigh")
    case, = report.case_results
    assert case.status == "passed" and case.output_tokens == 9 and case.duration_ms >= 1000


def test_builtin_suites_and_template(tmp_data_dir: Path) -> None:
    loader = SuiteLoader()
    suites = loader.list_all_suites()
    assert [(suite.id, len(suite.cases), suite.metadata.detection_confidence) for suite in suites] == [
        ("lite", 3, 0.78), ("standard", 5, 0.91), ("deep", 9, 0.97), ("frontier", 4, 0.98), ("ultra", 5, 0.99),
        ("codex_suite", 4, 0.98), ("claude_suite", 4, 0.98),
        ("gemini_suite", 4, 0.98), ("openai_api_suite", 4, 0.96),
    ]
    gemini_cases = {case.id: case for case in loader.get_suite("gemini_suite").cases}
    assert gemini_cases["gemini-iterative-dag-engine"].timeout_sec == 150
    last_case = gemini_cases["gemini-two-turn-query-patch"]
    assert last_case.timeout_sec == 180
    assert last_case.prompt.endswith("直接编辑 expr_eval.py，无需运行命令行自测或做冗长重复检查。")
    assert last_case.follow_up_turns[0].endswith("直接增量修改 expr_eval.py，无需运行命令行测试。")
    for suite in suites[:3]:
        case, = (case for case in suite.cases if case.id == "state-aliasing-micro")
        assert (case.category, case.sandbox_mode, case.weight) == ("reasoning", "read-only", 0.8)
        validator, = case.validators
        assert validator.type == "format_check" and validator.required
        assert validator.config.forbid_markdown_fences
        assert validator.config.must_match_regex == [r"^\s*406\s*$"]
        assert (validator.config.max_lines, validator.config.max_chars) == (1, 10)
    vision = suites[2].cases[-1]
    assert vision.weight == 0.4
    assert (vision.id, vision.category, vision.sandbox_mode) == ("vision-captcha-probe", "multimodal", "read-only")
    captcha, = vision.validators
    assert captcha.config.noise_lines == 1
    assert isinstance(captcha, VisionCaptchaValidatorSpec)
    assert captcha.required and captcha.id == "captcha-match" and captcha.config.image_path == "captcha.png"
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


@pytest.mark.parametrize("image_path", ["../escape.png", r"C:\escape.png", "_sanitycheck_secret.png", "solution.py"])
def test_vision_captcha_config_rejects_unsafe_or_overlapping_paths(tmp_data_dir: Path, image_path: str) -> None:
    loader = SuiteLoader()
    data = custom_data(loader, "vision")
    case = data["cases"][0]
    case["fixtures"] = [{"path": "solution.py", "content": ""}]
    case["validators"] = [{"type": "vision_captcha", "id": "captcha", "required": True,
                           "config": {"image_path": image_path}}]
    with pytest.raises(SuiteValidationError) as error:
        loader.import_suite_bytes("vision.json", json.dumps(data).encode("utf-8"))
    assert error.value.field_errors[0]["path"] == ["cases", 0, "validators", 0, "config", "image_path"]
    del case["validators"][0]["config"]
    suite = loader.import_suite_bytes("vision.json", json.dumps(data).encode("utf-8"))
    assert suite.cases[0].validators[0].config.image_path == "captcha.png"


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
    assert _codex_event_preview({
        "type": "result", "result": {"status": "ERROR", "error": {"message": "Eligibility check failed"}},
    }) == ("result", "Eligibility check failed")
    assert _codex_event_preview({
        "type": "step_update", "step_update": {"text_delta": "新进度"},
    }) == ("text_delta", "新进度")


@pytest.mark.parametrize(("step", "expected"), [
    ({"tool_name": "read_file", "state": "RUNNING", "tool_info": {"parameters": {"Path": r"dir\answer.py"}}},
     ("tool", "read_file · RUNNING · answer.py")),
    ({"tool_name": "run_command", "tool_info": {"parameters": {"CommandLine": "x" * 250}}},
     ("tool", ("run_command · " + "x" * 250)[:200])),
    ({"step_type": "agent_response", "usage": {"output_tokens": 8, "thinking_tokens": 13}},
     ("agent_response", "思考/回复完成（out 8 / think 13）")),
    ({"step_type": "agent_response", "state": "RUNNING"}, ("agent_response", "agent_response · RUNNING")),
    ({"step_type": "system_message", "state": "DONE"}, ("system_message", "system_message · DONE")),
    ({"tool_name": "read_file", "text_delta": "partial", "error_details": {"message": "unexpected EOF"}},
     ("error", "unexpected EOF")),
    ({"delta": {"text": "x" * 250}, "tool_name": "read_file"}, ("text_delta", "x" * 200)),
])
def test_codex_event_preview_formats_step_updates(step: dict[str, Any], expected: tuple[str, str]) -> None:
    assert _codex_event_preview({"type": "step_update", "step_update": step}) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("message", "tokens", "stops"), [
    ("Eligibility check failed", 0, True), ("Authentication required", 0, True),
    ("Eligibility check failed", 2, False), ("Temporary service error", 0, False),
])
async def test_benchmark_short_circuits_only_fatal_zero_token_cli_errors(
    message, tokens, stops, tmp_data_dir, event_bus, monkeypatch,
) -> None:
    loader = SuiteLoader()
    suite = loader.get_suite("lite")
    suite.cases = suite.cases[:2]
    runner = CodexRunner()
    runner.agent_id = "gemini_cli"
    runner.cli_info = CodexCLIInfo(binary=Path("mock"))
    secret = "http://user:synthetic@proxy.test:8080"

    async def turn(*args, on_event, **kwargs):
        await on_event({"type": "result", "result": {"status": "ERROR", "error": f"{message} {secret}"}})
        return CodexTurnOutput(exit_code=1, input_tokens=tokens)

    execute = AsyncMock(side_effect=turn)
    monkeypatch.setattr(runner, "execute_turn", execute)
    report = await BenchmarkEngine(runner, loader, event_bus, secrets=(secret,)).run_suite(suite, "fatal")
    assert execute.await_count == report.total_cases == (1 if stops else 2)
    assert report.case_results[0].error_message == f"{message} [redacted]"
    stream = event_bus.subscribe("fatal")
    async with asyncio.timeout(2):
        try:
            frames = [await anext(stream) for _ in range(4 if stops else 6)]
        finally:
            await stream.aclose()
    for frame in frames:
        assert secret not in frame.model_dump_json()
        if frame.event == "benchmark.codex_event":
            assert frame.payload["agent_id"] == "gemini_cli"
    logs = [frame.payload for frame in frames if frame.event == "log.line"]
    assert len(logs) == int(stops)
    if stops:
        assert logs[0]["level"] == "error" and logs[0]["module"] == "benchmark"
        assert "中止剩余 1 题" in logs[0]["message"]


def audit_calls(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def micro_probe_cli(mock_codex_cli: Path) -> Path:
    script = mock_codex_cli.with_name("codex.py")
    source = script.read_text(encoding="utf-8")
    source = source.replace(
        'if "subtotal_cents" in prompt:',
        'if "c.append(a.pop())" in prompt:\n    message = "406"\nelif "subtotal_cents" in prompt:',
        1,
    )
    script.write_text(source, encoding="utf-8")
    return mock_codex_cli


@pytest.fixture
def vision_probe_cli(micro_probe_cli: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    chars = cycle("AB27")
    monkeypatch.setattr(captcha_gen.secrets, "choice", lambda _: next(chars))
    script = micro_probe_cli.with_name("codex.py")
    source = script.read_text(encoding="utf-8").replace("--ignore-rules", "--ignore-rules --image", 1)
    vision_branch = '''if "captcha.png" in prompt:
    import struct
    import zlib

    image = Path(args[args.index("--image") + 1])
    assert image.is_absolute() and image == root / "captcha.png"
    assert args[args.index("--sandbox") + 1] == "read-only"
    png = image.read_bytes()
    assert png[:8] == bytes.fromhex("89504e470d0a1a0a") and len(png) < 3000
    length, kind = struct.unpack_from(">I4s", png, 33)
    assert kind == b"IDAT"
    rows = zlib.decompress(png[41:41 + length])
    glyphs = {
        (14, 17, 17, 31, 17, 17, 17): "A",
        (30, 17, 17, 30, 17, 17, 30): "B",
        (14, 17, 1, 2, 4, 8, 31): "2",
        (31, 1, 2, 4, 8, 8, 8): "7",
    }
    def dark(x, y):
        offset = y * 481
        assert rows[offset] == 1
        return sum(rows[offset + 1:offset + 2 + 3 * x:3]) % 256 < 100

    message = "".join(glyphs[tuple(
        sum(int(dark(22 + 30 * index + 5 * column, 14 + 5 * row)) << (4 - column)
            for column in range(5))
        for row in range(7)
    )] for index in range(4))
    assert list(root.iterdir()) == [image]
    assert message.encode() not in png
elif "c.append(a.pop())" in prompt:'''
    source = source.replace('if "c.append(a.pop())" in prompt:', vision_branch, 1)
    script.write_text(source, encoding="utf-8")
    return micro_probe_cli


@pytest.mark.asyncio
async def test_deep_mock_run_aggregates_events_resume_and_preserves_cwd(
    vision_probe_cli: Path, tmp_path: Path, tmp_data_dir: Path, monkeypatch: pytest.MonkeyPatch, event_bus: EventBus,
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
    runner = CodexRunner(str(vision_probe_cli))
    suite = loader.get_suite("deep")
    report = await BenchmarkEngine(runner, loader, event_bus).run_suite(
        suite, "deep-run", codex_model="mock-model",
    )
    assert (report.total_cases, report.passed_cases, report.pass_rate, report.weighted_score) == (9, 9, 1, 100), (
        [(result.case_id, result.error_message, result.validator_results) for result in report.case_results]
    )
    assert report.total_tokens == 10 * (12 + 6)
    assert report.codex_version == "codex-cli mock-1.0"
    assert report.codex_model == "mock-model"
    assert 0 < report.median_case_duration_ms <= report.total_duration_ms
    multi_turn = report.case_results[-3]
    assert (multi_turn.input_tokens, multi_turn.cached_input_tokens,
            multi_turn.output_tokens, multi_turn.reasoning_events_count, multi_turn.reasoning_chars) == (24, 8, 12, 2, 8)
    calls = audit_calls(audit)
    assert len(calls) == 10 and sum(call["resume"] for call in calls) == 1
    assert all("--ignore-rules" in call["args"] and "--ignore-user-config" not in call["args"] for call in calls)
    assert calls[-3]["cwd"] == calls[-4]["cwd"] and "第 2 轮" in calls[-3]["prompt"]
    assert "--image" in calls[-1]["args"] and all("--image" not in call["args"] for call in calls[:-1])
    assert len({call["cwd"] for call in calls}) == 9
    assert all(not Path(call["cwd"]).exists() for call in calls)
    assert snapshot_hashes(project) == before
    async with asyncio.timeout(2):
        stream = event_bus.subscribe("deep-run")
        try:
            events = [await anext(stream) for _ in range(2 * 9 + 4 * 10)]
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
    assert "AB27" not in report.model_dump_json()
    assert all("AB27" not in event.model_dump_json() for event in events)
    assert report.case_results[-1].validator_results[0].details == {
        "expected": "[redacted]", "actual": "[redacted]", "matched": True,
    }


@pytest.mark.asyncio
async def test_vision_captcha_is_part_of_initial_sandbox_state(
    vision_probe_cli: Path, tmp_data_dir: Path, event_bus: EventBus,
) -> None:
    loader = SuiteLoader()
    suite = loader.get_suite("deep")
    suite.cases = [suite.cases[-1]]
    case = suite.cases[0]
    case.sandbox_mode = "workspace-write"
    case.validators.append(SandboxStateValidatorSpec(
        type="sandbox_state", id="untouched", required=True,
        config=SandboxStateConfig(files_must_be_unchanged=["captcha.png"], max_modified_files=0),
    ))
    report = await BenchmarkEngine(CodexRunner(str(vision_probe_cli)), loader, event_bus).run_suite(suite, "vision")
    result, = report.case_results
    assert result.status == "passed"
    assert all(validation.passed for validation in result.validator_results)


@pytest.mark.parametrize("flag", ["--image", "-i", None])
def test_captcha_cli_image_parameter_depends_on_supported_flags(tmp_path: Path, flag: str | None) -> None:
    image = tmp_path / "captcha image.png"
    flags = {"--json", "--cd", "--sandbox", "--skip-git-repo-check"}
    if flag:
        flags.add(flag)
    cli = CodexCLIInfo(supported_flags=frozenset(flags))
    args = CodexRunner()._arguments(cli, tmp_path, "read-only", None, None, image_paths=[image])
    assert args[-1] == "-"
    if flag:
        assert args[-3:-1] == [flag, str(image)]
    else:
        assert str(image) not in args


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "failed_case", "passed"), [("ast_violation", 1, 2), ("bad_format", 0, 1)])
async def test_mock_required_failures(
    mode: str, failed_case: int, passed: int, micro_probe_cli: Path, tmp_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch, event_bus: EventBus,
) -> None:
    monkeypatch.setenv("SANITYCHECK_MOCK_CODEX_MODE", mode)
    loader = SuiteLoader()
    report = await BenchmarkEngine(CodexRunner(str(micro_probe_cli)), loader, event_bus).run_suite(
        loader.get_suite("lite"), mode,
    )
    assert report.total_cases == 3 and report.passed_cases == passed
    assert report.case_results[failed_case].status == "failed"
    assert report.case_results[failed_case].score <= 40


@pytest.mark.parametrize(("usage", "expected"), [
    ({"reasoning_tokens": 0, "output_tokens_details": {"reasoning_tokens": 9}}, 0),
    ({"reasoning_tokens": True, "output_tokens_details": {"reasoning_tokens": 9}}, 9),
    ({"reasoning_output_tokens": 312}, 312),
    ({"thoughts_token_count": 128}, 128),
    ({"output_tokens_details": {"reasoning_output_tokens": 45}}, 45),
    ({"output_tokens_details": {"reasoning_tokens": -1},
      "completion_tokens_details": {"reasoning_tokens": 7}}, 7),
    ({"output_tokens_details": []}, 0),
])
def test_reasoning_usage_precedence(usage: dict[str, Any], expected: int) -> None:
    output = CodexTurnOutput()
    _consume_event({"type": "turn.completed", "usage": usage}, output)
    assert output.reasoning_tokens == expected


def test_reasoning_item_extracts_content_when_text_and_summary_missing() -> None:
    output = CodexTurnOutput()
    _consume_event({"type": "item.completed", "item": {"type": "reasoning", "content": [{"text": "step 1"}, "step 2"]}}, output)
    assert (output.reasoning_events_count, output.reasoning_chars) == (1, 12)


@pytest.mark.asyncio
async def test_reasoning_telemetry_reaches_case_and_report(
    micro_probe_cli: Path, tmp_data_dir: Path, event_bus: EventBus,
) -> None:
    script = micro_probe_cli.with_name("codex.py")
    source = script.read_text(encoding="utf-8").replace(
        '    event("item.completed", item={"type": "reasoning", "text": "mock"})',
        '''    event("item.started", item={"type": "reasoning", "id": "a"})
    time.sleep(0.03)
    event("item.updated", item={"type": "reasoning", "id": "a"})
    event("item.completed", item={"type": "reasoning", "id": "a",
                                  "summary": [{"text": "推理"}, "more"]})
    event("item.updated", item={"type": "reasoning", "id": "b"})
    time.sleep(0.03)
    event("item.completed", item={"type": "reasoning", "id": "b", "text": "second"})
    time.sleep(0.03)
    event("item.completed", item={"type": "reasoning", "id": "c", "summary": "fallback"})''',
        1,
    ).replace('"output_tokens": 6})', '"output_tokens": 6, "output_tokens_details": {"reasoning_tokens": 4}})')
    script.write_text(source, encoding="utf-8")
    loader = SuiteLoader()
    suite = loader.get_suite("lite")
    suite.cases = [suite.cases[-1]]
    report = await BenchmarkEngine(CodexRunner(str(micro_probe_cli)), loader, event_bus).run_suite(
        suite, "reasoning", reasoning_effort="high",
    )
    result, = report.case_results
    assert result.status == "passed"
    assert (result.reasoning_tokens, result.reasoning_events_count, result.reasoning_chars) == (4, 3, 20)
    assert result.reasoning_duration_ms >= 60
    assert report.reasoning_effort == "high" and report.total_reasoning_tokens == 4
    assert report.median_reasoning_duration_ms == result.reasoning_duration_ms
    assert report.total_tokens == 18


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
        assert report.total_cases == 1 and report.case_results[0].status == "timeout", [
            (case.status, case.error_message) for case in report.case_results
        ]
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


@pytest.mark.asyncio
async def test_cli_watchdog_ignores_bootstrap_events_and_preserves_redacted_stderr(tmp_path: Path) -> None:
    program = """
import json, sys, time
print('429 Too Many Requests synthetic-secret', file=sys.stderr, flush=True)
for kind in ('thread.started', 'turn.started'):
    print(json.dumps(dict(type=kind, thread_id='starter')), flush=True)
while True:
    print(' ', flush=True)
    time.sleep(0.03)
"""
    events = Mock()
    started = perf_counter()
    output = await run_cli_turn(
        Path(sys.executable), ["-u", "-c", program], "hello", tmp_path, CodexTurnOutput(), started,
        5.0, None, events, _consume_event, idle_timeout_sec=0.15, secrets=("synthetic-secret",),
    )
    assert perf_counter() - started < 2.5
    assert [call.args[0]["type"] for call in events.call_args_list] == ["thread.started", "turn.started"]
    assert output.timed_out and output.stalled and not output.cancelled
    assert output.exit_code is not None
    assert "429 Too Many Requests [redacted]" in output.stderr
    assert "synthetic-secret" not in output.stderr


@pytest.mark.asyncio
async def test_process_group_cleanup_reaps_when_final_signal_is_temporarily_denied(monkeypatch) -> None:
    process = Mock(pid=123, returncode=None)
    close_job = Mock()

    async def reap():
        process.returncode = -15
        return process.returncode

    process.wait = AsyncMock(side_effect=reap)
    terminate = AsyncMock()
    kill_group = Mock(side_effect=PermissionError)
    monkeypatch.setattr(runner_module, "is_windows", lambda: False)
    monkeypatch.setattr(runner_module, "terminate_process_tree", terminate)
    monkeypatch.setattr(runner_module.os, "killpg", kill_group, raising=False)
    kill_signal = getattr(runner_module.signal, "SIGKILL", 9)
    monkeypatch.setattr(runner_module.signal, "SIGKILL", kill_signal, raising=False)
    await runner_module.finish_child(process, close_job, stop=True)
    terminate.assert_awaited_once_with(process, grace_sec=0.2)
    kill_group.assert_called_once_with(123, kill_signal)
    close_job.assert_called_once()
    process.kill.assert_not_called()
    assert process.returncode == -15


@pytest.mark.asyncio
@pytest.mark.parametrize("structured", [True, False], ids=["json-events", "plain-text"])
async def test_cli_watchdog_resets_on_active_output(tmp_path: Path, structured: bool) -> None:
    program = f"""
import json, time
for _ in range(5):
    if {structured!r}:
        print(json.dumps(dict(type='item.updated')), flush=True)
    else:
        print('working', flush=True)
    time.sleep(.055)
"""
    output = await run_cli_turn(
        Path(sys.executable), ["-u", "-c", program], "hello", tmp_path, CodexTurnOutput(),
        perf_counter(), 5.0, None, None, _consume_event, idle_timeout_sec=0.15,
    )
    assert output.exit_code == 0 and not output.timed_out and not output.stalled
    assert output.duration_ms >= 250
    assert output.raw_stdout.count("item.updated" if structured else "working") == 5


@pytest.mark.asyncio
async def test_cli_active_output_still_respects_total_turn_deadline(tmp_path: Path) -> None:
    program = """
import time
while True:
    print('working', flush=True)
    time.sleep(0.03)
"""
    output = await run_cli_turn(
        Path(sys.executable), ["-u", "-c", program], "hello", tmp_path, CodexTurnOutput(),
        perf_counter(), 0.35, None, None, _consume_event, idle_timeout_sec=0.2,
    )
    assert output.timed_out and not output.stalled and "working" in output.raw_stdout


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["finishes", "silent", "hard-cap"])
async def test_cli_active_grace_requires_stream_activity_and_has_a_hard_cap(tmp_path: Path, mode: str) -> None:
    timeout, grace = 0.5, 2.0
    program = f"""
import json, time
mode = {mode!r}
if mode == 'silent':
    time.sleep(5)
else:
    deadline = time.monotonic() + (0.85 if mode == 'finishes' else 5.0)
    while time.monotonic() < deadline:
        print(json.dumps(dict(type='item.updated')), flush=True)
        time.sleep(.04)
"""
    output = await run_cli_turn(
        Path(sys.executable), ["-u", "-c", program], "hello", tmp_path, CodexTurnOutput(),
        perf_counter(), timeout, None, None, _consume_event, active_grace_sec=grace,
    )
    if mode == "silent":
        assert output.timed_out and not output.saw_stream_activity
        assert timeout <= output.duration_ms / 1000 < timeout + grace
    elif mode == "finishes":
        assert output.exit_code == 0 and output.saw_stream_activity and not output.timed_out
        assert output.duration_ms / 1000 > timeout
    else:
        assert output.timed_out and output.saw_stream_activity and not output.stalled
        assert timeout + grace <= output.duration_ms / 1000 < timeout + grace + 1.5


@pytest.mark.parametrize(("per_turn", "effort", "expected"), [
    (59.9, "xhigh", None), (60, "low", 36), (100, None, 60), (150, "medium", 75),
    (100, "high", 65), (190, "max", 105),
])
def test_automatic_idle_timeout_scales_with_effort(per_turn, effort, expected) -> None:
    assert _automatic_idle_timeout(per_turn, effort) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "second-stall", "refused", "tokens", "answer", "activity", "follow-up"])
async def test_retry_only_initial_empty_timeout_in_a_fresh_sandbox(
    outcome: str, tmp_data_dir: Path, event_bus: EventBus, monkeypatch: pytest.MonkeyPatch,
) -> None:
    loader = SuiteLoader()
    suite = loader.get_suite("lite")
    case = suite.cases[0]
    suite.cases = [case]
    case.timeout_sec = 2
    case.fixtures = [FixtureFile(path="seed.txt", content="original")]
    if outcome == "follow-up":
        case.follow_up_turns = ["续轮"]
    runner = CodexRunner()
    runner.cli_info = CodexCLIInfo(binary=Path("mock"))
    calls = []
    close_session = Mock()
    monkeypatch.setattr(runner, "close_session", close_session)
    answer = '{"subtotal_cents":795,"discount_cents":60,"shipping_cents":0,"total_cents":735}'

    async def execute(prompt, sandbox_dir, mode, *, idle_timeout_sec=None, thread_id=None, **kwargs):
        calls.append((sandbox_dir, thread_id))
        assert idle_timeout_sec == 0.001
        if outcome == "follow-up":
            if len(calls) == 1:
                return CodexTurnOutput(exit_code=0, agent_message=answer, thread_id="first", output_tokens=20)
        else:
            assert (sandbox_dir / "seed.txt").read_text(encoding="utf-8") == "original"
            if len(calls) == 2:
                assert calls[0][0] != sandbox_dir and not calls[0][0].exists()
                close_session.assert_called_once_with("first")
                assert thread_id is None and not (sandbox_dir / "attempt.txt").exists()
                if outcome == "success":
                    return CodexTurnOutput(exit_code=0, agent_message=answer, thread_id="second", output_tokens=20)
            (sandbox_dir / "seed.txt").write_text("modified", encoding="utf-8")
            (sandbox_dir / "attempt.txt").touch()
        return CodexTurnOutput(
            exit_code=1, thread_id="first" if len(calls) == 1 or thread_id else "second",
            timed_out=outcome != "refused", stalled=outcome != "refused", input_tokens=1 if outcome == "tokens" else 0,
            agent_message="partial text" if outcome == "answer" else "",
            saw_stream_activity=outcome == "activity",
            stderr="old-line " * 60 + "\n  429   rate limit\t secret-value   ",
        )

    monkeypatch.setattr(runner, "execute_turn", execute)
    report = await BenchmarkEngine(runner, loader, event_bus, idle_timeout_sec=0.001,
                                   secrets=("secret-value",)).run_suite(suite, "retry")
    result, = report.case_results
    retry_expected = outcome in {"success", "second-stall"}
    assert len(calls) == (2 if retry_expected or outcome == "follow-up" else 1)
    assert all(not directory.exists() for directory, _ in calls)
    if outcome == "success":
        assert (result.status, result.score, result.output_tokens, result.turns_count) == ("passed", 100, 20, 1)
        assert result.error_message is None
    elif outcome == "refused":
        assert result.status == "error"
    else:
        assert result.status == "timeout"
        summary = result.error_message.split(" · stderr: ", 1)[1]
        assert len(summary) <= 240 and summary.endswith("429 rate limit [redacted]")
        assert "secret-value" not in result.error_message
        if outcome == "follow-up":
            assert result.error_message.startswith("第 2/2 轮") and calls[1][1] == "first"
    messages = []
    async with asyncio.timeout(1):
        async for frame in event_bus.subscribe("retry"):
            if frame.event == "benchmark.case_completed":
                break
            if frame.event == "log.line":
                messages.append(frame.payload["message"])
    assert all("secret-value" not in message for message in messages)
    assert any("自动重试" in message for message in messages) is retry_expected
    if outcome != "refused":
        assert any("stderr:" in message and "429" in message for message in messages)


@pytest.mark.asyncio
@pytest.mark.parametrize(("duration_ms", "cancel_during", "expected_cases", "waits"), [
    (1999, False, 2, 0), (2000, False, 2, 1), (3000, True, 1, 1),
])
async def test_case_cooldown_only_between_slow_cases_and_is_interruptible(
    duration_ms, cancel_during, expected_cases, waits, tmp_data_dir, event_bus, monkeypatch,
) -> None:
    loader = SuiteLoader()
    suite = loader.get_suite("lite")
    suite.cases = suite.cases[:2]
    runner = CodexRunner()
    runner.cli_info = CodexCLIInfo(binary=Path("mock"))
    engine = BenchmarkEngine(runner, loader, event_bus, case_cooldown_sec=30)
    cancel, entered = asyncio.Event(), asyncio.Event()
    wait_or_cancel = benchmark_module._wait_or_cancel
    calls = []

    async def pause(seconds, event):
        calls.append(seconds)
        entered.set()
        return await wait_or_cancel(seconds, event) if cancel_during else False

    async def outcome(case, *_args):
        return CaseResult(case_id=case.id, title=case.title, category=case.category, status="passed",
                          score=100, duration_ms=duration_ms)

    monkeypatch.setattr(engine, "_run_case", outcome)
    monkeypatch.setattr(benchmark_module, "_wait_or_cancel", pause)
    async with asyncio.timeout(2):
        task = asyncio.create_task(engine.run_suite(suite, "cooldown", cancel_event=cancel))
        if cancel_during:
            await entered.wait()
            cancel.set()
        assert (await task).total_cases == expected_cases
    assert calls == [30] * waits


@pytest.mark.asyncio
async def test_cancel_during_default_retry_backoff_stops_before_new_sandbox(
    tmp_data_dir: Path, event_bus: EventBus, monkeypatch: pytest.MonkeyPatch,
) -> None:
    loader = SuiteLoader()
    suite = loader.get_suite("lite")
    suite.cases = suite.cases[:1]
    runner = CodexRunner()
    runner.cli_info = CodexCLIInfo(binary=Path("mock"))
    execute = AsyncMock(return_value=CodexTurnOutput(timed_out=True, thread_id="stale", stderr="502"))
    close_session = Mock()
    monkeypatch.setattr(runner, "execute_turn", execute)
    monkeypatch.setattr(runner, "close_session", close_session)
    cancel, entered = asyncio.Event(), asyncio.Event()
    wait_or_cancel = benchmark_module._wait_or_cancel

    async def pause(seconds, event):
        assert seconds == 3.0 and event is cancel
        sandbox = execute.await_args.args[1]
        assert not sandbox.exists()
        close_session.assert_called_once_with("stale")
        entered.set()
        return await wait_or_cancel(seconds, event)

    monkeypatch.setattr(benchmark_module, "_wait_or_cancel", pause)
    engine = BenchmarkEngine(runner, loader, event_bus)
    async with asyncio.timeout(1):
        task = asyncio.create_task(engine.run_suite(suite, "cancel-retry", cancel_event=cancel))
        await entered.wait()
        cancel.set()
        report = await task
    execute.assert_awaited_once()
    assert report.case_results[0].status == "cancelled" and report.case_results[0].error_message is None


@pytest.mark.asyncio
async def test_slug_effort_sets_case_budget_and_idle_timeout(
    tmp_data_dir: Path, event_bus: EventBus, monkeypatch: pytest.MonkeyPatch,
) -> None:
    loader = SuiteLoader()
    case = loader.get_suite('lite').cases[0]
    case.timeout_sec = 100
    runner = CodexRunner()
    runner.cli_info = CodexCLIInfo(binary=Path('mock'))
    captured = {}

    async def execute(*args, **kwargs):
        captured.update(kwargs)
        return CodexTurnOutput(exit_code=0, agent_message='done')

    monkeypatch.setattr(runner, 'execute_turn', execute)
    monkeypatch.setattr(benchmark_module, 'evaluate_case_validators', AsyncMock(return_value=(100.0, True, [])))
    await BenchmarkEngine(runner, loader, event_bus)._run_case(case, 'slug-budget', 'gemini-4-neon-xhigh', None)
    assert captured['timeout_sec'] == pytest.approx(200, abs=0.1)
    assert captured['idle_timeout_sec'] == 105
    assert captured['active_grace_sec'] == 100
    assert 'reasoning_effort' not in captured


@pytest.mark.asyncio
async def test_windows_sandbox_grants_inheritable_current_user_full_control() -> None:
    if sys.platform != "win32":
        pytest.skip("Windows NTFS ACL check only")
    import subprocess

    account = subprocess.check_output(["whoami"], text=True, encoding="utf-8", errors="replace").strip().casefold()
    async with SandboxContext() as sandbox:
        root_acl = subprocess.check_output(
            ["icacls", str(sandbox.sandbox_dir)], text=True, encoding="utf-8", errors="replace",
        ).casefold()
        assert f"{account}:(oi)(ci)(f)" in root_acl
        assert "(i)" not in root_acl
        nested = sandbox.sandbox_dir / "nested"
        nested.mkdir()
        nested_acl = subprocess.check_output(
            ["icacls", str(nested)], text=True, encoding="utf-8", errors="replace",
        ).casefold()
        assert f"{account}:(i)(oi)(ci)(f)" in nested_acl


@pytest.mark.asyncio
async def test_sandbox_cleanup_permission_error_preserves_passed_case_result(
    tmp_data_dir: Path, event_bus: EventBus, monkeypatch: pytest.MonkeyPatch,
) -> None:
    loader = SuiteLoader()
    suite = loader.get_suite("lite")
    case = next(entry for entry in suite.cases if entry.validators)
    suite.cases = [case]
    runner = CodexRunner()
    runner.cli_info = CodexCLIInfo(binary=Path("mock"))
    monkeypatch.setattr(
        runner, "execute_turn",
        AsyncMock(return_value=CodexTurnOutput(exit_code=0, agent_message="ok")),
    )
    monkeypatch.setattr(
        benchmark_module, "evaluate_case_validators",
        AsyncMock(return_value=(100.0, True, [])),
    )
    original_aexit = SandboxContext.__aexit__

    async def failing_aexit(self: SandboxContext, *exc_info: object) -> None:
        await original_aexit(self, *exc_info)
        raise PermissionError("[WinError 5] Access is denied: '__pycache__'")

    monkeypatch.setattr(SandboxContext, "__aexit__", failing_aexit)
    engine = BenchmarkEngine(runner, loader, event_bus)
    report = await engine.run_suite(suite, "cleanup-warn")
    assert len(report.case_results) == 1
    case_result = report.case_results[0]
    assert case_result.status == "passed"
    assert case_result.score == 100.0
    assert case_result.error_message is None
    warnings = [
        env.payload["message"]
        for env in event_bus._run_events["cleanup-warn"]
        if env.event == "log.line" and env.payload.get("level") == "warn"
    ]
    assert any("临时沙盒清理失败" in message and "__pycache__" in message for message in warnings)


@pytest.mark.asyncio
async def test_transient_eligibility_eof_retries_and_does_not_abort_suite(
    tmp_data_dir: Path, event_bus: EventBus, monkeypatch: pytest.MonkeyPatch,
) -> None:
    eof_error = 'Eligibility check failed: Post "https://daily-cloudcode-pa.googleapis.com/v1internal:loadCodeAssist": EOF'
    assert benchmark_module._is_transient_transport_error(eof_error)
    assert not benchmark_module._is_fatal_cli_error(eof_error)
    assert benchmark_module._is_fatal_cli_error("Eligibility check failed: account not eligible in your region")
    assert benchmark_module._is_fatal_cli_error("Eligibility check failed")

    loader = SuiteLoader()
    suite = loader.get_suite("lite")
    suite.cases = suite.cases[:2]
    for case in suite.cases:
        case.timeout_sec = 30
    runner = CodexRunner()
    runner.agent_id = "gemini_cli"
    runner.cli_info = CodexCLIInfo(binary=Path("mock"))
    calls: list[tuple[Path, str | None]] = []

    async def execute(prompt, sandbox_dir, mode, *, on_event, thread_id=None, **kwargs):
        calls.append((sandbox_dir, thread_id))
        if len(calls) in (1, 2):
            await on_event({"type": "result", "result": {"status": "error", "error": eof_error}})
            return CodexTurnOutput(exit_code=1, failed=True, stderr=f"error: {eof_error}")
        if len(calls) == 3:
            await on_event({"type": "result", "result": {"status": "error", "error": eof_error}})
            return CodexTurnOutput(exit_code=1, failed=True, stderr=f"error: {eof_error}")
        return CodexTurnOutput(exit_code=0, agent_message="ok", output_tokens=12)

    monkeypatch.setattr(runner, "execute_turn", execute)
    monkeypatch.setattr(benchmark_module, "evaluate_case_validators", AsyncMock(return_value=(100.0, True, [])))
    engine = BenchmarkEngine(runner, loader, event_bus, idle_timeout_sec=0.001, case_cooldown_sec=0.0)
    report = await engine.run_suite(suite, "eof-retry")

    # Case 1 fails twice with EOF -> error (does NOT abort suite!); Case 2 fails once then recovers on retry -> passed.
    assert len(calls) == 4
    assert calls[0][0] != calls[1][0] and calls[2][0] != calls[3][0]
    assert [c.status for c in report.case_results] == ["error", "passed"]
    assert report.case_results[1].score == 100.0 and report.case_results[1].error_message is None
    warnings = [
        env.payload["message"]
        for env in event_bus._run_events["eof-retry"]
        if env.event == "log.line" and env.payload.get("level") == "warn"
    ]
    assert sum("启动阶段网络瞬断" in msg and "自动重试" in msg for msg in warnings) == 2
    errors = [
        env.payload["message"]
        for env in event_bus._run_events["eof-retry"]
        if env.event == "log.line" and env.payload.get("level") == "error"
    ]
    assert not any("已中止剩余" in msg for msg in errors)


@pytest.mark.asyncio
async def test_transient_eof_does_not_retry_after_stream_activity(
    tmp_data_dir: Path, event_bus: EventBus, monkeypatch: pytest.MonkeyPatch,
) -> None:
    loader = SuiteLoader()
    suite = loader.get_suite("lite")
    suite.cases = suite.cases[:1]
    suite.cases[0].timeout_sec = 30
    runner = CodexRunner()
    runner.cli_info = CodexCLIInfo(binary=Path("mock"))
    execute = AsyncMock(return_value=CodexTurnOutput(
        exit_code=1, failed=True, saw_stream_activity=True,
        stderr="stream reading error: unexpected EOF",
    ))
    monkeypatch.setattr(runner, "execute_turn", execute)
    engine = BenchmarkEngine(runner, loader, event_bus, idle_timeout_sec=0.001, case_cooldown_sec=0.0)
    report = await engine.run_suite(suite, "eof-after-activity")
    execute.assert_awaited_once()
    assert report.case_results[0].status == "error"

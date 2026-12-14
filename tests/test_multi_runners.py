from __future__ import annotations

import asyncio
import json
import shlex
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from time import perf_counter
from typing import Any
from unittest.mock import AsyncMock

import aiosqlite
import httpx
import pytest
import respx

from core.config import AppSettings
from core.models import (
    AgentId, BenchmarkReport, DataSourceType, DiagnosticRunRecord, DualChannelComparison, GatewayStatus,
    IPPureInfo, ProxyDetectResult, RoutingMode,
)
from core.platform import is_windows
from core.storage import StorageManager, _SCHEMA
from probe import agent_models
from probe.agent_models import _local_models, _parse_agy_models, clear_agent_models_cache, discover_agent_models
from probe.codex_runner import CodexCLIInfo, SandboxContext
from probe.network import (
    ANTHROPIC_URL, CHATGPT_URL, CLAUDE_WEB_URL, DEEPSEEK_MODELS_URL, GEMINI_MODELS_URL, OPENAI_MODELS_URL, NetworkProbe,
)
from probe.runners import create_runner
from probe.runners.gemini_cli import GeminiCLIRunner
from probe.runners.openai_api import OpenAIAPIRunner

_CLI = r'''
import json
import os
from pathlib import Path
import sys
import time

agent, *args = sys.argv[1:]
if args == ["--version"]:
    print(agent + " 1.2.3")
    raise SystemExit
if args == ["--help"]:
    print("--permission-mode --approval-mode --output-format --model --resume")
    raise SystemExit
assert args[args.index("--output-format") + 1] == "stream-json"
prompt = sys.stdin.buffer.read().decode("utf-8")
assert prompt not in args
if "--resume" in args:
    assert args[args.index("--resume") + 1] == "mock-session"
if prompt == "hang":
    time.sleep(30)
    raise SystemExit
def emit(kind, **payload):
    print(json.dumps({"type": kind, **payload}, ensure_ascii=False), flush=True)
assert Path.cwd().name.startswith("sanitycheck_sbx_")
flag = "--permission-mode" if agent == "claude" else "--approval-mode"
mode = args[args.index(flag) + 1]
if prompt.startswith("写入"):
    assert mode == ("acceptEdits" if agent == "claude" else "auto_edit")
    Path("answer.txt").write_text(prompt, encoding="utf-8")
else:
    assert mode == "plan"
    assert Path("answer.txt").read_text(encoding="utf-8") == "写入 首轮"
if agent == "claude":
    assert "-p" in args and "--verbose" in args
    emit("system", session_id="mock-session")
    emit("assistant", message={"content": [{"type": "thinking", "thinking": "考虑"},
                                        {"type": "text", "text": prompt[:2]},
                                        {"type": "text", "text": prompt[2:]}]})
    emit("result", result=prompt, usage={"input_tokens": 7, "cache_read_input_tokens": 2, "output_tokens": 3})
else:
    emit("init", session_id="mock-session")
    emit("message", role="assistant", content="考虑", thought=True)
    emit("message", role="assistant", content="obsolete")
    emit("message", role="assistant", content=prompt[:2])
    emit("message", role="assistant", content=prompt[2:], delta=True)
    emit("tool_use", tool_name="read_file")
    emit("tool_result", status="success")
    emit("result", status="success", stats={"input_tokens": 7, "cached": 2, "output_tokens": 3})
'''


@pytest.fixture
def make_vendor_cli(tmp_path: Path):
    def create(name: str, source: str = _CLI) -> Path:
        folder = tmp_path / f"{name} test"
        folder.mkdir()
        script = folder / "mock.py"
        script.write_text(source, encoding="utf-8")
        if is_windows():
            entry = folder / f"{name}.cmd"
            entry.write_text(f'@echo off\n"{sys.executable}" "%~dp0mock.py" {name} %*\n', encoding="utf-8")
        else:
            entry = folder / name
            entry.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(script))} {name} \"$@\"\n",
                             encoding="utf-8")
            entry.chmod(0o700)
        return entry
    return create


@pytest.mark.asyncio
@pytest.mark.parametrize(("agent_id", "binary"), [("claude_code", "claude"), ("gemini_cli", "gemini")])
async def test_vendor_cli_stream_resume_and_timeout(agent_id: AgentId, binary: str, make_vendor_cli) -> None:
    entry = str(make_vendor_cli(binary))
    runner = create_runner(agent_id, AppSettings(claude_binary=entry, gemini_binary=entry))
    info = await runner.detect_cli()
    assert info.available and info.version == f"{binary} 1.2.3"
    assert runner.supports_multi_turn
    events = []
    async with SandboxContext() as box:
        root = box.sandbox_dir
        first = await runner.execute_turn("写入 首轮", root, codex_model="test-model", on_event=events.append)
        assert first.exit_code == 0 and first.agent_message == "写入 首轮"
        assert (first.input_tokens, first.cached_input_tokens, first.output_tokens) == (7, 2, 3)
        assert first.reasoning_events_count == 1 and first.reasoning_chars == 2
        second = await runner.execute_turn("读取 中文 🧪", root, "read-only", thread_id=first.thread_id)
        assert second.exit_code == 0 and second.agent_message == "读取 中文 🧪"
        assert second.thread_id == "mock-session"
        assert (root / "answer.txt").read_text(encoding="utf-8") == "写入 首轮"
        started = perf_counter()
        timed = await runner.execute_turn("hang", root, timeout_sec=0.2)
        assert timed.timed_out and timed.exit_code is not None and perf_counter() - started < 5
        cancel = asyncio.Event()
        awaitable = asyncio.create_task(runner.execute_turn("hang", root, cancel_event=cancel))
        await asyncio.sleep(0.15)
        cancel.set()
        assert (await awaitable).cancelled
    assert not root.exists()
    assert "result" in [event["type"] for event in events]
    if agent_id == "gemini_cli":
        assert {"tool_use", "tool_result"} <= {event["type"] for event in events}


def _reply(text: str = "", *, tool: str | None = None, arguments: dict[str, str] | None = None) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": text}
    if tool is not None:
        message["tool_calls"] = [{"id": "test-call", "type": "function",
                                  "function": {"name": tool, "arguments": json.dumps(arguments)}}]
    return {"choices": [{"message": message}], "usage": {
        "prompt_tokens": 5, "completion_tokens": 3, "completion_tokens_details": {"reasoning_tokens": 2},
    }}


@asynccontextmanager
async def _compatible_server() -> AsyncIterator[str]:
    key = "synthetic-compatible-key"

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            lines = (await reader.readuntil(b"\r\n\r\n")).decode("ascii").split("\r\n")
            headers = {name.lower(): value.strip() for line in lines[1:] if ":" in line
                       for name, value in [line.split(":", 1)]}
            assert headers["authorization"] == f"Bearer {key}"
            if lines[0].startswith("GET /v1/models "):
                result = {"data": [{"id": "local-model"}, {"id": key}]}
            else:
                assert lines[0].startswith("POST /v1/chat/completions ")
                data = json.loads(await reader.readexactly(int(headers["content-length"])))
                assert key not in json.dumps(data) and data["model"] == "local-model"
                exposed = {item["function"]["name"] for item in data["tools"]}
                messages = data["messages"]
                request = next(item["content"] for item in reversed(messages) if item["role"] == "user")
                results = [item["content"] for item in messages if item["role"] == "tool"]
                if request == "single":
                    assert exposed == {"read_file", "list_files"}
                    result = _reply(f"answer {key}")
                    result["choices"][0]["message"]["reasoning_content"] = "internal"
                elif request == "write solution":
                    assert exposed == {"read_file", "list_files", "write_file"}
                    if not results:
                        result = _reply(tool="write_file", arguments={"path": "../evil.py", "content": "no"})
                    elif len(results) == 1:
                        assert results[-1].startswith("Tool refused")
                        result = _reply(tool="write_file", arguments={"path": "answer.py", "content": "VALUE = 42"})
                    elif len(results) == 2:
                        assert results[-1] == "File written"
                        result = _reply(tool="read_file", arguments={"path": "answer.py"})
                    else:
                        assert results[-1] == "VALUE = 42"
                        result = _reply("done")
                elif request == "read only":
                    assert "write_file" not in exposed
                    result = _reply(
                        tool="write_file", arguments={"path": "blocked.py", "content": "no"},
                    ) if not results else _reply(results[-1])
                else:
                    assert request == "remember"
                    assert any(item.get("content") == "done" for item in messages if item["role"] == "assistant")
                    result = _reply("42")
            body = json.dumps(result).encode()
            writer.write(f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(handle, "127.0.0.1", 0) as server:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"


@pytest.mark.asyncio
async def test_compatible_runner_tools_context_and_key_redaction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("probe.runners.openai_api.ProxyDetector.detect", lambda *_: ProxyDetectResult(routing_mode=RoutingMode.DIRECT))
    monkeypatch.setenv("SANITYCHECK_FAKE_API_KEY", "unused-env-key")
    root = tmp_path / "sandbox"
    root.mkdir()
    async with _compatible_server() as url:
        settings = AppSettings(openai_api_base_url=url, openai_api_key="synthetic-compatible-key",
                               openai_api_key_env="SANITYCHECK_FAKE_API_KEY")
        runner = OpenAIAPIRunner(settings)
        assert (await runner.detect_cli()).available
        catalog = await discover_agent_models("openai_api", settings)
        assert [model.slug for model in catalog.models] == ["local-model"]
        events = []
        single = await runner.execute_turn("single", root, "read-only", codex_model="local-model", on_event=events.append)
        assert single.agent_message == "answer [redacted]" and single.reasoning_events_count == 1
        assert single.reasoning_chars == 8 and single.reasoning_tokens == 2
        assert "synthetic-compatible-key" not in single.raw_stdout + json.dumps(events)
        written = await runner.execute_turn("write solution", root, codex_model="local-model")
        assert written.exit_code == 0 and (written.input_tokens, written.reasoning_tokens) == (20, 8)
        assert (root / "answer.py").read_text(encoding="utf-8") == "VALUE = 42"
        assert not (tmp_path / "evil.py").exists()
        resumed = await runner.execute_turn("remember", root, codex_model="local-model", thread_id=written.thread_id)
        assert resumed.agent_message == "42" and resumed.thread_id == written.thread_id
        denied = await runner.execute_turn("read only", root, "read-only", codex_model="local-model")
        assert denied.agent_message.startswith("Tool refused") and not (root / "blocked.py").exists()
        assert written.thread_id is not None
        runner.close_session(written.thread_id)
        with pytest.raises(ValueError, match="Session is unavailable"):
            await runner.execute_turn("remember", root, codex_model="local-model", thread_id=written.thread_id)


@pytest.mark.asyncio
@pytest.mark.parametrize(("agent", "url", "status", "body", "expected"), [
    ("deepseek_harness", DEEPSEEK_MODELS_URL, 400, {}, GatewayStatus.CLEAN),
    ("deepseek_harness", DEEPSEEK_MODELS_URL, 401, {}, GatewayStatus.CLEAN),
    ("claude_code", ANTHROPIC_URL, 400, {}, GatewayStatus.CLEAN),
    ("claude_code", ANTHROPIC_URL, 401, {}, GatewayStatus.CLEAN),
    ("gemini_cli", GEMINI_MODELS_URL, 403, {"error": {"message": "User location is not supported"}}, GatewayStatus.GEO_RESTRICTED),
    ("gemini_cli", GEMINI_MODELS_URL, 403, {"error": {"message": "Permission denied"}}, GatewayStatus.HTTP_ERROR),
    ("openai_api", "https://compatible.example/v1/models", 429, {}, GatewayStatus.RATE_LIMITED),
])
@respx.mock
async def test_vendor_gateway_is_used_for_the_network_score(
    agent: AgentId, url: str, status: int, body: dict, expected: GatewayStatus, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("probe.network.ProxyDetector.detect", lambda *_: ProxyDetectResult(routing_mode=RoutingMode.DIRECT))
    probe = NetworkProbe()
    probe.probe_ippure = AsyncMock(return_value=IPPureInfo(
        ip="203.0.113.5", fraud_score=10, purity_score=90, risk_level="safe", data_source=DataSourceType.IPPURE_API,
    ))
    probe.probe_dual_channel = AsyncMock(return_value=DualChannelComparison())
    respx.get(OPENAI_MODELS_URL).respond(401)
    respx.head(CHATGPT_URL).respond(200)
    route = respx.get(url).respond(status, json=body)
    if agent == "claude_code":
        respx.head(CLAUDE_WEB_URL).respond(403, headers={"cf-mitigated": "challenge"})
    report = await probe.run_full_probe(target_agent=agent, custom_base_url="https://compatible.example/v1/")
    assert report.target_agent == agent and report.scoring_gateway.status is expected
    assert report.vendor_gateway is not None and report.api_gateway.status is GatewayStatus.CLEAN
    assert "authorization" not in route.calls.last.request.headers
    if agent == "claude_code":
        assert report.vendor_web_gateway.status is GatewayStatus.CF_CHALLENGED
    expected_score = {GatewayStatus.GEO_RESTRICTED: 50, GatewayStatus.RATE_LIMITED: 75}.get(expected, 90)
    assert report.ip_composite_score == expected_score


@pytest.mark.asyncio
async def test_agent_storage_isolates_agents_and_migrates_legacy_rows(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    legacy = {"run_id": "legacy", "tier": "lite", "status": "completed", "codex_model": "shared"}
    async with aiosqlite.connect(path) as db:
        await db.executescript(_SCHEMA)
        await db.execute("""
            INSERT INTO diagnostic_runs (run_id, tier, status, codex_model, bench_score, payload_json)
            VALUES ('legacy', 'lite', 'completed', 'shared', 91, ?)
        """, (json.dumps(legacy),))
        await db.commit()
    storage = StorageManager(path)
    await storage.init_db()
    await storage.init_db()
    assert (await storage.get_run("legacy")).agent_id == "codex"
    await storage.save_run(DiagnosticRunRecord(
        run_id="new", tier="lite", status="completed", codex_model="shared", agent_id="claude_code",
        benchmark_report=BenchmarkReport(suite_id="lite", tier="lite", agent_id="claude_code", weighted_score=70),
    ))
    rows, total = await storage.list_runs(model="shared", agent_id="claude_code")
    assert total == 1 and rows[0]["agent_id"] == "claude_code"
    assert [row["bench_score"] for row in await storage.get_baseline_samples("lite", "shared")] == [91]
    assert [row["bench_score"] for row in await storage.get_baseline_samples("lite", "shared", agent_id="claude_code")] == [70]


_AGY = r'''
import json
from pathlib import Path
import sys
import time

name, *args = sys.argv[1:]
native = NATIVE
if args == ["--version"]:
    print("Antigravity 1.0-test")
    raise SystemExit
if args == ["--help"]:
    print("-p --print --output-format --mode --sandbox --disable-slash-commands --effort --conversation --model"
          + (" --input-format" if native else ""))
    raise SystemExit
assert args[:5] == ["-p=" if native else "-p", "--output-format", "stream-json", "--mode",
                   "plan" if "--conversation" in args else "accept-edits"], args
assert "--sandbox" in args and "--disable-slash-commands" in args
model = args[args.index("--model") + 1] if "--model" in args else None
if model and model.rsplit("-", 1)[-1] in {"low", "medium", "high", "xhigh", "max"}:
    assert "--effort" not in args
else:
    assert args[args.index("--effort") + 1] == "high"
if "--conversation" in args:
    assert args[args.index("--conversation") + 1] == "agy-session"
assert Path.cwd().name.startswith("sanitycheck_sbx_")
wire = sys.stdin.buffer.read().decode("utf-8")
if native:
    assert args[args.index("--input-format") + 1] == "stream-json"
    request = json.loads(wire)
    assert request["event"] == "user"
    prompt = request["message"]["content"]
else:
    prompt = wire
assert prompt not in args and prompt.startswith("中文")
def emit(kind, **data):
    print(json.dumps({"event" if native else "type": kind, **data}, ensure_ascii=False), flush=True)
emit("init", conversation_id="agy-session")
usage = {"input_tokens": 31, "output_tokens": 10, "thinking_tokens": 7, "cached_input_tokens": 3}
if native:
    emit("step_update", step_update={"conversation_id": "agy-session", "text_delta": prompt[:2]})
    if prompt == "中文首轮":
        deadline = time.monotonic() + 5
        while not Path("callback-ready").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert Path("callback-ready").exists(), "step_update callback was not awaited during streaming"
    emit("step_update", step_update={"text_delta": prompt[2:]})
    emit("result", result={"status": "SUCCESS", "conversation_id": "agy-session", "usage": usage})
else:
    emit("message", message={"role": "assistant", "content": [
        {"type": "thinking", "thinking": "思考细节"}, {"type": "text", "text": prompt[:2]},
    ]})
    emit("text_delta", text=prompt[2:])
    if "--conversation" in args:
        emit("result", status="success", result=prompt, usage=usage)
    else:
        emit("result", result={"status": "success", "usage": usage})
'''


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [False, True], ids=["type-envelope", "event-envelope"])
async def test_antigravity_discovery_effort_resume_and_stream_events(
    native: bool, make_vendor_cli, monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = make_vendor_cli("agy", _AGY.replace("NATIVE", repr(native), 1))
    monkeypatch.setattr("core.platform.build_augmented_env", lambda: {"PATH": str(entry.parent)})
    runner = GeminiCLIRunner()
    cli = await runner.detect_cli()
    assert cli.available and cli.binary == entry and cli.version == "Antigravity 1.0-test"
    assert runner.supports_multi_turn and runner.supports_reasoning_effort
    assert runner.resume_flag(cli.supported_flags) == "--conversation"
    async with SandboxContext() as box:
        events = []

        async def on_event(event: dict[str, Any]) -> None:
            events.append(event)
            if native and event["type"] == "step_update" and len(events) == 2:
                await asyncio.sleep(0)
                (box.sandbox_dir / "callback-ready").touch()

        output = await runner.execute_turn(
            "中文首轮", box.sandbox_dir, codex_model="gemini-test", reasoning_effort="high", on_event=on_event,
        )
        assert output.exit_code == 0 and not output.failed, output.stderr
        assert output.thread_id == "agy-session" and output.agent_message == "中文首轮"
        assert output.saw_stream_activity and output.streamed_event_count == len(events) == 4
        assert (output.input_tokens, output.output_tokens, output.reasoning_tokens, output.cached_input_tokens) == (31, 10, 7, 3)
        if not native:
            assert output.reasoning_events_count == 1 and output.reasoning_chars == 4
        assert [event["type"] for event in events] == (
            ["init", "step_update", "step_update", "result"] if native else ["init", "message", "text_delta", "result"]
        )
        resumed = await runner.execute_turn(
            "中文续轮", box.sandbox_dir, "read-only", thread_id=output.thread_id, reasoning_effort="high",
        )
        assert resumed.exit_code == 0 and resumed.agent_message == "中文续轮"
        with pytest.raises(ValueError, match="Invalid reasoning effort"):
            await runner.execute_turn("中文", box.sandbox_dir, reasoning_effort="high;invalid")


@pytest.fixture
def agy_step_runner(make_vendor_cli) -> GeminiCLIRunner:
    entry = make_vendor_cli("agy", '''
import json
import sys
import time

request = json.loads(sys.stdin.buffer.read())
stream = json.loads(request["message"]["content"])
for event in stream["events"]:
    print(json.dumps(event), flush=True)
if stream.get("hang"):
    print("process stderr", file=sys.stderr, flush=True)
    time.sleep(30)
''')
    runner = GeminiCLIRunner()
    runner.cli_info = CodexCLIInfo(binary=entry, supported_flags=frozenset({
        "-p", "--mode", "--output-format", "--input-format",
    }))
    return runner


@pytest.mark.asyncio
@pytest.mark.parametrize("step_type", [None, "tool", "agent_response"])
async def test_antigravity_handshake_does_not_count_as_activity(
    agy_step_runner: GeminiCLIRunner, tmp_path: Path, step_type: str | None,
) -> None:
    events = [{"event": "init", "conversation_id": "session"}]
    events.extend({"event": "step_update", "step_update": {"step_type": kind, "state": "DONE"}}
                  for kind in ("user_input", "system_message"))
    if step_type is not None:
        events.append({"event": "step_update", "step_update": {"step_type": step_type}})

    output = await agy_step_runner.execute_turn(json.dumps({"events": events}), tmp_path)

    assert output.exit_code == 0 and output.thread_id == "session"
    assert output.streamed_event_count == len(events)
    assert output.saw_stream_activity is (step_type is not None)
    assert output.input_tokens == output.output_tokens == 0 and output.agent_message == ""


@pytest.mark.asyncio
async def test_antigravity_startup_error_result_does_not_count_as_activity(
    agy_step_runner: GeminiCLIRunner, tmp_path: Path,
) -> None:
    eof = 'Eligibility check failed: Post "https://daily-cloudcode-pa.googleapis.com/v1internal:loadCodeAssist": EOF'
    events = [
        {"event": "init", "conversation_id": "session"},
        {"event": "result", "result": {"status": "error", "error": eof}},
    ]
    output = await agy_step_runner.execute_turn(json.dumps({"events": events}), tmp_path)
    assert output.failed is True
    assert output.saw_stream_activity is False
    assert output.input_tokens == output.output_tokens == 0 and output.agent_message == ""

    error_events = [
        {"event": "init", "conversation_id": "session"},
        {"event": "error", "error": {"message": eof}},
    ]
    error_output = await agy_step_runner.execute_turn(json.dumps({"events": error_events}), tmp_path)
    assert error_output.failed is True
    assert error_output.saw_stream_activity is False
    assert error_output.agent_message == "" and eof in error_output.stderr


@pytest.mark.asyncio
@pytest.mark.parametrize("hang", [False, True], ids=["final-usage", "timeout"])
async def test_antigravity_step_usage_and_errors_survive_streaming(
    agy_step_runner: GeminiCLIRunner, tmp_path: Path, hang: bool,
) -> None:
    eof = "stream reading error: unexpected EOF"
    events = [
        {"event": "step_update", "step_update": {
            "step_type": "agent_response", "state": "RUNNING", "usage": {"input_tokens": 1000},
        }},
        {"event": "step_update", "step_update": {
            "step_type": "agent_response", "state": "done",
            "usage": {"input_tokens": 10, "output_tokens": 2, "thinking_tokens": 5, "cache_read_tokens": 4},
        }},
        {"event": "step_update", "step_update": {
            "step_type": "agent_response", "state": "DONE",
            "usage": {"input_tokens": 7, "output_tokens": 3, "reasoning_tokens": 6, "cached_input_tokens": 1},
        }},
        {"event": "step_update", "step_update": {
            "tool_info": {"error_details": {"message": "stream reading error:\n unexpected EOF"}},
        }},
        {"event": "step_update", "step_update": {"error_message": eof, "error": "x" * 400}},
    ]
    if not hang:
        events.append({"event": "result", "result": {
            "status": "SUCCESS",
            "usage": {"input_tokens": 21, "output_tokens": 8, "reasoning_tokens": 12, "cached_input_tokens": 6},
        }})

    output = await agy_step_runner.execute_turn(
        json.dumps({"events": events, "hang": hang}), tmp_path, timeout_sec=5.0, idle_timeout_sec=0.01,
    )

    assert output.timed_out is hang and not output.stalled
    assert output.saw_stream_activity and output.streamed_event_count == len(events)
    assert (output.input_tokens, output.output_tokens, output.reasoning_tokens, output.cached_input_tokens) == (
        (17, 5, 11, 5) if hang else (21, 8, 12, 6)
    )
    stderr_lines = output.stderr.splitlines()
    assert stderr_lines == (["process stderr"] if hang else []) + [eof, "x" * 300]


def test_antigravity_diagnostics_for_unknown_protocol_and_error_usage() -> None:
    from probe.codex_runner import CodexTurnOutput

    runner = GeminiCLIRunner()
    reasons = runner.missing_flags(frozenset({"--output-format", "--mode"}))
    assert any("--approval-mode" in reason and "--print" in reason for reason in reasons)
    output = CodexTurnOutput()
    runner.consume_event({
        "type": "result", "result": {"is_error": True, "usage": {"thoughts_token_count": 9, "cached": 4}},
    }, output)
    assert output.failed and (output.reasoning_tokens, output.cached_input_tokens) == (9, 4)


def test_gemini_model_discovery_falls_back_to_antigravity_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    gemini = tmp_path / ".gemini"
    agy = gemini / "antigravity-cli"
    agy.mkdir(parents=True)
    (gemini / "settings.json").write_text('{"model":{"name":null}}', encoding="utf-8")
    (agy / "settings.json").write_text('{"model":"gemini-hydrogen","api_key":"secret-ignored"}', encoding="utf-8")
    models = _local_models("gemini_cli")
    assert models.source_available and models.current_model == "gemini-hydrogen"
    assert models.models[0].slug == "gemini-hydrogen" and models.models[0].is_current
    assert any(model.slug == "gemini-2.5-pro" for model in models.models)
    assert "secret-ignored" not in models.model_dump_json()
    (gemini / "settings.json").write_text('{"model":{"name":"gemini-preferred"}}', encoding="utf-8")
    assert _local_models("gemini_cli").current_model == "gemini-preferred"


@pytest.mark.asyncio
async def test_antigravity_execute_turn_omits_effort_for_model_variants(make_vendor_cli) -> None:
    runner = GeminiCLIRunner(str(make_vendor_cli("agy", _AGY.replace("NATIVE", "False", 1))))
    assert (await runner.detect_cli()).available
    flags = runner.cli_info.supported_flags
    async with SandboxContext() as box:
        for effort in ("low", "medium", "high", "xhigh", "max"):
            slug = f"gemini-4-neon-{effort}"
            assert runner.effort_args(flags, "low", slug) == []
            output = await runner.execute_turn("中文请求", box.sandbox_dir, codex_model=slug, reasoning_effort="high")
            assert output.exit_code == 0, output.stderr
    assert runner.effort_args(flags, "high", "Google/GEMINI_4_NEON_MAX") == []
    for model in ("gemini-4-neon", "gemini-test", None):
        assert runner.effort_args(flags, "high", model) == ["--effort", "high"]


def test_parse_agy_models_strips_terminal_noise_and_secrets() -> None:
    raw = (
        "\x1b[?25l⠋ Loading...\r⠙ Fetching...\r\x1b[32mModel\tName\x1b[0m\n"
        "\x1b]0;catalog\x07⠹ Loading...\r⠸ gemini-4-neon-high\tGemini \x00 4 Neon\n"
        "\x1b7gemini-4-neon-high  Duplicate\n"
        "vendor/claude-opus-low  Claude  fake-key\n"
        "gemini-4-carbon-low\nLoading...\nFetching...\nError:\nNote:  ignored\nmy-fake-key-model\tHidden\n"
        f"vendor/long-label\t{'x' * 140}\n"
    )
    assert _parse_agy_models(raw, ("fake-key",)) == (
        ("gemini-4-neon-high", "Gemini 4 Neon"),
        ("vendor/claude-opus-low", "Claude [redacted]"),
        ("gemini-4-carbon-low", "gemini-4-carbon-low"),
        ("vendor/long-label", "x" * 128),
    )


def test_agy_binary_detection_uses_platform_suffixes_and_resolved_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_models, "is_windows", lambda: True)
    assert all(agent_models._is_agy_binary(Path(name)) for name in ("agy", "AGY.EXE", "agy.cmd", "agy.bat"))
    monkeypatch.setattr(agent_models, "is_windows", lambda: False)
    monkeypatch.setattr(Path, "resolve", lambda self: Path("/installed/agy"))
    assert agent_models._is_agy_binary(Path("antigravity-alias"))


_CATALOG_CLI = r'''
import json
import os
from pathlib import Path
import sys
import time

assert sys.argv[2:] == ["models"]
assert sys.stdin.read() == ""
assert not list(Path.cwd().iterdir())
with Path(os.environ["T11_CATALOG_AUDIT"]).open("a", encoding="utf-8") as audit:
    audit.write(json.dumps({
        "cwd": os.getcwd(),
        "proxy": [os.environ.get(key) for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")],
    }) + "\n")
mode = os.environ.get("T11_CATALOG_MODE")
if mode == "timeout":
    time.sleep(30)
if mode == "oversized":
    while True:
        sys.stdout.write("x" * 65536)
        sys.stdout.flush()
if mode == "failure":
    print("gemini-unusable")
    raise SystemExit(1)
if mode == "empty":
    raise SystemExit(0)
print("gemini-4-neon-high\tGemini 4 Neon")
print("gemini-4-carbon-low  Gemini Carbon")
print("unsafe-canary-api-key\tThis row should not appear")
print("gemini-pro-orchestrator\tProxy " + os.environ.get("HTTPS_PROXY", "") + " canary-api-key")
'''


@pytest.fixture
def agy_catalog(make_vendor_cli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "home"
    config = home / ".gemini" / "antigravity-cli" / "settings.json"
    config.parent.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    audit = tmp_path / "catalog-audit.jsonl"
    monkeypatch.setenv("T11_CATALOG_AUDIT", str(audit))
    monkeypatch.setenv("T11_CATALOG_KEY", "canary-api-key")
    monkeypatch.delenv("T11_CATALOG_MODE", raising=False)
    for variable in agent_models._PROXY_KEYS:
        monkeypatch.delenv(variable, raising=False)
        monkeypatch.delenv(variable.lower(), raising=False)
    binary = make_vendor_cli("agy", _CATALOG_CLI)
    monkeypatch.setattr(agent_models, "find_cli_binary", lambda names, override: binary)
    system_proxy = "http://system.proxy.test:7890"

    def detect(self, override):
        return ProxyDetectResult(
            routing_mode=RoutingMode.MANUAL_PROXY if override else RoutingMode.SYSTEM_PROXY,
            proxy_url=override or system_proxy,
        )

    monkeypatch.setattr(agent_models.ProxyDetector, "detect", detect)
    clear_agent_models_cache()
    yield config, audit, system_proxy
    clear_agent_models_cache()


@pytest.mark.asyncio
async def test_dynamic_agy_models_merge_cache_proxy_and_redaction(agy_catalog, monkeypatch: pytest.MonkeyPatch) -> None:
    config, audit, system_proxy = agy_catalog
    config.write_text('{"model":"gemini-4-neon-high"}', encoding="utf-8")
    clock = [100.0]
    monkeypatch.setattr(agent_models, "monotonic", lambda: clock[0])
    settings = AppSettings(openai_api_key_env="T11_CATALOG_KEY")

    def calls():
        return [json.loads(row) for row in audit.read_text(encoding="utf-8").splitlines()]

    first, concurrent = await asyncio.gather(*(discover_agent_models("gemini_cli", settings) for _ in range(2)))
    assert first == concurrent and first.source_available
    assert len(calls()) == 1 and calls()[0]["proxy"] == [system_proxy] * 3
    assert first.current_model == "gemini-4-neon-high"
    assert [(row.slug, row.display_name, row.default_reasoning_level, row.is_current) for row in first.models] == [
        ("gemini-4-neon-high", "Gemini 4 Neon", "high", True),
        ("gemini-4-carbon-low", "Gemini Carbon", "low", False),
        ("gemini-pro-orchestrator", "Proxy [redacted] [redacted]", None, False),
    ]
    config.write_text('{"model":"vendor/missing-xhigh"}', encoding="utf-8")
    clock[0] += 59.99
    hit = await discover_agent_models("gemini_cli", settings)
    assert len(calls()) == 1
    assert hit.current_model == hit.models[0].slug == "vendor/missing-xhigh"
    assert hit.models[0].is_current and hit.models[0].default_reasoning_level == "xhigh"
    clock[0] += 0.02
    await discover_agent_models("gemini_cli", settings)
    assert len(calls()) == 2
    clear_agent_models_cache()
    await discover_agent_models("gemini_cli", settings)
    assert len(calls()) == 3

    proxy = "http://user:proxy-canary@proxy.test:8080"
    monkeypatch.setenv("HTTPS_PROXY", "http://inherited.proxy.test")
    manual = await discover_agent_models("gemini_cli", settings.model_copy(update={"proxy_override": proxy}))
    assert len(calls()) == 4 and calls()[-1]["proxy"] == [proxy] * 3
    assert "proxy-canary" not in manual.model_dump_json() and "canary-api-key" not in manual.model_dump_json()
    assert all(not Path(call["cwd"]).exists() for call in calls())


@pytest.mark.asyncio
async def test_agy_catalog_does_not_replace_an_inherited_proxy(agy_catalog, monkeypatch: pytest.MonkeyPatch) -> None:
    _, audit, _ = agy_catalog
    inherited = "http://inherited.proxy.test"
    monkeypatch.setenv("HTTPS_PROXY", inherited)
    await discover_agent_models("gemini_cli", AppSettings())
    assert json.loads(audit.read_text(encoding="utf-8"))["proxy"] == [None, inherited, None]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["failure", "empty", "timeout", "oversized", "gemini"])
async def test_agy_catalog_failure_falls_back_and_is_never_cached(
    mode: str, agy_catalog, make_vendor_cli, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, audit, _ = agy_catalog
    if mode == "gemini":
        binary = make_vendor_cli("gemini", _CATALOG_CLI)
        monkeypatch.setattr(agent_models, "find_cli_binary", lambda *args: binary)
    elif mode == "timeout":
        monkeypatch.setattr(agent_models, "_AGY_TIMEOUT", 1.0)
    elif mode == "oversized":
        monkeypatch.setattr(agent_models, "_AGY_OUTPUT_LIMIT", 1024)
    monkeypatch.setenv("T11_CATALOG_MODE", mode)
    async with asyncio.timeout(4):
        for _ in range(2):
            result = await discover_agent_models("gemini_cli", AppSettings())
            assert result == _local_models("gemini_cli") and not result.source_available
    if mode == "gemini":
        assert not audit.exists()
    else:
        calls = [json.loads(row) for row in audit.read_text(encoding="utf-8").splitlines()]
        assert len(calls) == 2 and all(not Path(call["cwd"]).exists() for call in calls)


@pytest.mark.asyncio
async def test_cancelling_agy_catalog_stops_and_reaps_child(agy_catalog, monkeypatch: pytest.MonkeyPatch) -> None:
    _, audit, _ = agy_catalog
    monkeypatch.setenv("T11_CATALOG_MODE", "timeout")
    finish = AsyncMock(wraps=agent_models.finish_child)
    monkeypatch.setattr(agent_models, "finish_child", finish)
    async with asyncio.timeout(4):
        task = asyncio.create_task(discover_agent_models("gemini_cli", AppSettings()))
        while not audit.exists() or not audit.stat().st_size:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finish.assert_awaited_once()
    assert finish.await_args.kwargs["stop"] is True and finish.await_args.args[0].returncode is not None
    assert not Path(json.loads(audit.read_text(encoding="utf-8"))["cwd"]).exists()


_PROXY_CLI = r'''
import json
import os
import sys

runner, *args = sys.argv[1:]
assert sys.stdin.buffer.read()
actual = [os.environ.get(key) for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")]
expected = json.loads(os.environ["T12_EXPECTED_PROXY"])
assert actual == expected
value = next((item for item in actual if item), "direct")
print(value, file=sys.stderr, flush=True)
if runner == "codex":
    event = {"type": "item.completed", "item": {"type": "agent_message", "text": value}}
else:
    event = {"type": "message", "role": "assistant", "content": value}
print(json.dumps(event), flush=True)
'''


@pytest.mark.asyncio
@pytest.mark.parametrize("runner_type", ["codex", "gemini_cli"])
@pytest.mark.parametrize("routing", ["manual", "system", "inherited", "invalid"])
async def test_cli_turn_proxies_and_redacts_all_output(
    runner_type: AgentId, routing: str, make_vendor_cli, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from probe.codex_runner import CodexCLIInfo

    for key in agent_models._PROXY_KEYS:
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(key.lower(), raising=False)
    proxy = "http://user:synthetic-secret@proxy.test:8080"
    discovered = "http://system-user:synthetic-other@proxy.test:3128"
    inherited = "http://env-user:synthetic-env@proxy.test:1080"
    override = proxy if routing == "manual" else proxy + "\r\n\x00" if routing == "invalid" else None
    if routing in {"manual", "inherited"}:
        monkeypatch.setenv("HTTPS_PROXY", inherited)
    monkeypatch.setattr(agent_models.ProxyDetector, "detect", lambda self, override: ProxyDetectResult(
        routing_mode=RoutingMode.SYSTEM_PROXY, proxy_url=override or discovered,
    ))
    values = {
        "manual": [proxy] * 3, "system": [discovered] * 3,
        "inherited": [None, inherited, None], "invalid": [None] * 3,
    }[routing]
    monkeypatch.setenv("T12_EXPECTED_PROXY", json.dumps(values))
    binary = make_vendor_cli("codex" if runner_type == "codex" else "gemini", _PROXY_CLI)
    settings = AppSettings(codex_binary=str(binary), gemini_binary=str(binary), proxy_override=override)
    runner = create_runner(runner_type, settings)
    flags = {"--json", "--cd", "--sandbox", "--skip-git-repo-check", "-a"} if runner_type == "codex" else {
        "--approval-mode", "--output-format",
    }
    runner.cli_info = CodexCLIInfo(binary=binary, supported_flags=frozenset(flags))
    events = []
    async with SandboxContext() as box:
        output = await runner.execute_turn("test", box.sandbox_dir, on_event=events.append)
    assert output.exit_code == 0, output.stderr
    visible = "direct" if routing == "invalid" else "[redacted]"
    assert output.agent_message == visible and output.stderr.strip() == visible
    assert visible in output.raw_stdout and visible in json.dumps(events)
    assert all("synthetic-" not in value for value in (output.raw_stdout, output.stderr, json.dumps(events)))


@pytest.mark.parametrize("control", ["\r", "\n", "\x00"])
def test_cli_proxy_rejects_control_characters_without_injecting(control: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from probe.runners import base

    override = f"http://user:synthetic{control}@proxy.test:8080"
    monkeypatch.setattr(base, "build_augmented_env", lambda: {"PATH": "mock"})
    monkeypatch.setattr(base.ProxyDetector, "detect", lambda self, value: ProxyDetectResult(
        routing_mode=RoutingMode.MANUAL_PROXY, proxy_url=value,
    ))
    env, detected, secrets = base.build_cli_proxy_env(override)
    assert env == {"PATH": "mock"}
    assert detected == override and secrets == (override,)


@pytest.mark.parametrize("windows", [True, False])
def test_cli_proxy_sets_platform_specific_environment_keys(windows: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    from probe.runners import base

    inherited = "http://user:old@proxy.test:8080"
    override = "http://user:new@proxy.test:8081"
    monkeypatch.setattr(base, "is_windows", lambda: windows)
    monkeypatch.setattr(base, "build_augmented_env", lambda: {"HTTPS_PROXY": inherited})
    monkeypatch.setattr(base.ProxyDetector, "detect", lambda self, value: ProxyDetectResult(
        routing_mode=RoutingMode.MANUAL_PROXY, proxy_url=value,
    ))
    env, detected, secrets = base.build_cli_proxy_env(f" {override} ")
    keys = set(agent_models._PROXY_KEYS)
    if not windows:
        keys.update(key.lower() for key in agent_models._PROXY_KEYS)
    assert env == dict.fromkeys(keys, override)
    assert detected == override and set(secrets) == {override, inherited}


def test_antigravity_sandbox_approval_and_denied_actions() -> None:
    from probe.codex_runner import CodexTurnOutput

    runner = GeminiCLIRunner()
    flags = frozenset({'-p', '--output-format', '--mode', '--sandbox', '--dangerously-skip-permissions'})
    args = runner.arguments(flags, 'workspace-write')
    assert args.index('--dangerously-skip-permissions') == args.index('--sandbox') + 1
    assert '--dangerously-skip-permissions' not in runner.arguments(flags, 'read-only')
    assert '--dangerously-skip-permissions' not in runner.arguments(flags - {'--sandbox'}, 'workspace-write')
    result = CodexTurnOutput()
    runner.consume_event({'type': 'result', 'result': {'status': 'SUCCESS', 'denied_actions': [
        {'display_name': 'run_command'}, {'action': 'mcp'}]}}, result)
    assert result.failed and 'run_command' in result.stderr and 'mcp' in result.stderr


_DSH = r'''
import json, os, sys
args = sys.argv[2:]
if args == ["--version"]:
    print("dsh 1.0")
elif args == ["--help"]:
    print("--profile --model")
elif args == ["--profile", "headless", "--help"]:
    print("--json --jsonl --resume --session-id --mode")
else:
    prompt = sys.stdin.read().strip()
    assert args[:4] == ["--profile", "headless", "--jsonl", "--mode"]
    if prompt == "first":
        assert args[4:] == ["workspace-write", "--model", "deepseek-v4-pro"]
    else:
        assert args[4:] == ["read-only", "--session-id", "session-1"]
    print(json.dumps(dict(type="session", sessionId="session-1")))
    print(json.dumps(dict(type="thinking", delta="abc")))
    print(json.dumps(dict(type="text", content=prompt)))
    print(json.dumps(dict(type="usage", usage=dict(prompt_tokens=10, completion_tokens=4))))
    print(json.dumps(dict(type="final", usage=dict(reasoning_output_tokens=3, cache_read_input_tokens=2))))
    print(os.environ["DEEPSEEK_API_KEY"], file=sys.stderr)
'''


@pytest.mark.asyncio
async def test_dsh_headless_turns(make_vendor_cli, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake-dsh-secret")
    runner = create_runner("deepseek_harness", AppSettings(dsh_binary=str(make_vendor_cli("dsh", _DSH))))
    info = await runner.detect_cli()
    assert info.available and runner.supports_multi_turn
    async with SandboxContext() as box:
        first = await runner.execute_turn("first", box.sandbox_dir, "workspace-write", codex_model="deepseek-v4-pro")
        assert first.exit_code == 0 and first.thread_id == "session-1" and first.agent_message == "first"
        assert (first.reasoning_events_count, first.reasoning_chars) == (1, 3)
        assert (first.input_tokens, first.output_tokens, first.reasoning_tokens, first.cached_input_tokens) == (10, 4, 3, 2)
        assert "[redacted]" in first.stderr and "fake-dsh-secret" not in first.stderr
        second = await runner.execute_turn("second", box.sandbox_dir, "read-only", thread_id=first.thread_id)
        assert second.exit_code == 0 and second.agent_message == "second"


@pytest.mark.asyncio
@pytest.mark.parametrize("help_flags", ["--json --resume", "--model"])
async def test_dsh_top_level_detection(make_vendor_cli, help_flags):
    from probe.runners.deepseek_harness import DeepSeekHarnessRunner

    runner = DeepSeekHarnessRunner(str(make_vendor_cli("dsh", _DSH.replace("--profile --model", help_flags))))
    info = await runner.detect_cli()
    if "--json" in help_flags:
        assert info.available and runner.arguments(info.supported_flags, "read-only") == ["--json"]
        assert runner.resume_flag(info.supported_flags) == "--resume"
    else:
        assert not info.available and "--jsonl or --json" in info.error


def test_dsh_errors():
    from probe.codex_runner import CodexTurnOutput
    from probe.runners.deepseek_harness import DeepSeekHarnessRunner

    runner = DeepSeekHarnessRunner()
    for failure in ({"reason": {"kind": "aborted"}}, {"is_error": True}, {"status": "failed"}):
        output = CodexTurnOutput()
        runner.consume_event({"type": "result", "result": "partial", "session_id": "s", **failure}, output)
        assert output.failed and output.agent_message == "partial" and output.thread_id == "s"
    output = CodexTurnOutput()
    runner.consume_event({"type": "error", "message": "bad input"}, output)
    assert output.failed and output.stderr == "bad input"
    normalized = runner.normalize_event({"event": "text", "text": "streamed"})
    assert normalized is not None and normalized["type"] == "text"
    streamed = CodexTurnOutput()
    runner.consume_event(normalized, streamed)
    runner.consume_event({"type": "final", "text": ""}, streamed)
    assert streamed.agent_message == "streamed"


_DSH_V03 = r'''
import json, pathlib, sys
args = sys.argv[2:]
if args == ["--version"]:
    print("0.3.0-rc.2")
elif args == ["--help"]:
    print("Options:\n  -V, --version\n  --profile <name>\n  --patch <path>")
elif args == ["--profile", "headless", "--help"]:
    print("Options:\n  --json\n  --session-id <id>\n  --permission-mode <preset>\n  --approval-policy <policy>")
else:
    prompt = sys.stdin.read().strip()
    assert args[:2] == ["--profile", "headless"]
    idx = 2
    patches = []
    while idx + 1 < len(args) and args[idx] == "--patch":
        patches.append(pathlib.Path(args[idx + 1]).read_text(encoding="utf-8"))
        idx += 2
    assert any("id: credentials" in text and "id: deepseek-account" in text for text in patches)
    if prompt == "patched":
        assert any("provider:" in text and "deepseek-v4-pro" in text for text in patches)
    assert args[idx:idx + 5] == ["--json", "--permission-mode", "workspace-write", "--approval-policy", "never"]
    print(json.dumps({"type": "session", "sessionId": "session-v03"}))
    print(json.dumps({"type": "thinking", "text": "plan"}))
    print(json.dumps({"type": "status", "phase": "step_end", "usage": {"inputTokens": 11, "outputTokens": 5, "reasoningTokens": 4, "cacheReadTokens": 2}}))
    print(json.dumps({"type": "status", "phase": "step_end", "usage": {"inputTokens": 7, "outputTokens": 3, "reasoningTokens": 2, "cacheReadTokens": 1}}))
    print(json.dumps({"type": "final", "sessionId": "session-v03", "reason": None, "text": "done:" + prompt}))
'''


@pytest.mark.asyncio
async def test_dsh_v03_patch_permission_and_step_usage(make_vendor_cli, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    runner = create_runner("deepseek_harness", AppSettings(dsh_binary=str(make_vendor_cli("dsh", _DSH_V03))))
    info = await runner.detect_cli()
    assert info.available and info.version == "0.3.0-rc.2" and runner.supports_multi_turn
    async with SandboxContext() as box:
        out = await runner.execute_turn("patched", box.sandbox_dir, "workspace-write", codex_model="deepseek-v4-pro")
        assert out.exit_code == 0 and out.thread_id == "session-v03" and out.agent_message == "done:patched"
        assert (out.input_tokens, out.output_tokens, out.reasoning_tokens, out.cached_input_tokens) == (18, 8, 6, 3)
        assert (out.reasoning_events_count, out.reasoning_chars) == (1, 4)


@pytest.mark.asyncio
async def test_dsh_model_discovery(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / ".dsh"
    desktop = root / "profiles" / "desktop"
    desktop.mkdir(parents=True)
    (root / ".credentials.yaml").write_text("model: private", encoding="utf-8")
    original = agent_models._read_local_file

    def checked_read(path, **kwargs):
        assert path == desktop / "cordis.patch.yml"
        return original(path, **kwargs)

    monkeypatch.setattr(agent_models, "_read_local_file", checked_read)
    if not is_windows():
        (root / "cordis.patch.yml").symlink_to(root / ".credentials.yaml")
    fallback = await discover_agent_models("deepseek_harness", AppSettings())
    assert not fallback.source_available and fallback.current_model is None
    (desktop / "cordis.patch.yml").write_text("model: deepseek-v4.1", encoding="utf-8")
    models = await discover_agent_models("deepseek_harness", AppSettings())
    assert models.source_available and models.current_model == "deepseek-v4.1"
    assert {"deepseek-v4-pro", "deepseek-v4.1", "deepseek-r1"} <= {model.slug for model in models.models}


def test_dsh_vendor_and_family():
    from core.profiles import detect_model_vendor

    default = detect_model_vendor(None, "deepseek_harness")
    assert (default.vendor_id, default.matched_by) == ("deepseek", "agent_default")
    pro = detect_model_vendor("deepseek-v4-pro", "deepseek_harness")
    assert (pro.model_family, pro.capability_band, pro.model_track) == ("deepseek_reasoning", "balanced", "deepseek_v4_pro")
    flash = detect_model_vendor("deepseek-flash", "deepseek_harness")
    assert (flash.capability_band, flash.model_track) == ("fast", "deepseek_v4_1_flash")

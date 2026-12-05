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
from probe.agent_models import _local_models, discover_agent_models
from probe.codex_runner import SandboxContext
from probe.network import (
    ANTHROPIC_URL, CHATGPT_URL, CLAUDE_WEB_URL, GEMINI_MODELS_URL, OPENAI_MODELS_URL, NetworkProbe,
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
assert args[args.index("--effort") + 1] == "high"
if "--conversation" in args:
    assert args[args.index("--conversation") + 1] == "agy-session"
else:
    assert args[args.index("--model") + 1] == "gemini-test"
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
        output = await runner.execute_turn(
            "中文首轮", box.sandbox_dir, codex_model="gemini-test", reasoning_effort="high", on_event=events.append,
        )
        assert output.exit_code == 0 and not output.failed, output.stderr
        assert output.thread_id == "agy-session" and output.agent_message == "中文首轮"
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

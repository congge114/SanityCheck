from __future__ import annotations

import asyncio
import base64
import inspect
import json
import os
import stat
from pathlib import Path
from time import perf_counter
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from core.config import AppSettings
from core.proxy_detect import ProxyDetector
from probe.codex_runner import (
    CodexCLIInfo, CodexTurnOutput, EventCallback, SandboxMode, _consume_event,
    case_path_parts, safe_resolve_under_sandbox,
)
from probe.network import _proxy_for_httpx
from probe.runners.base import BaseAgentRunner, redact_secrets

_FILE_LIMIT = 128 * 1024
_TOOL_ROUNDS = 8


def api_key(settings: AppSettings) -> str | None:
    value = settings.openai_api_key or os.environ.get(settings.openai_api_key_env)
    if value and value.isascii() and all(33 <= ord(char) <= 126 for char in value):
        return value
    return None


def api_secrets(settings: AppSettings) -> tuple[str, ...]:
    return tuple(sorted({
        value for value in (settings.openai_api_key, os.environ.get(settings.openai_api_key_env),
                            os.environ.get("OPENAI_API_KEY")) if value
    }, key=len, reverse=True))


def valid_api_model(model: str) -> bool:
    return 1 <= len(model) <= 256 and model == model.strip() and model.isprintable()


async def api_client(settings: AppSettings, key: str, *, timeout: float) -> httpx.AsyncClient:
    hostname = urlsplit(settings.openai_api_base_url).hostname
    proxy_url = None
    if hostname not in {"localhost", "127.0.0.1", "::1"}:
        proxy = await asyncio.to_thread(ProxyDetector().detect, settings.proxy_override)
        proxy_url = _proxy_for_httpx(proxy.proxy_url)
    return httpx.AsyncClient(
        base_url=settings.openai_api_base_url + "/", headers={"Authorization": f"Bearer {key}"},
        proxy=proxy_url, trust_env=False, follow_redirects=False, timeout=timeout,
    )


def _tool(name: str, description: str, **properties: str) -> dict[str, Any]:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": {
            key: {"type": "string", "description": help_text} for key, help_text in properties.items()
        }, "required": list(properties), "additionalProperties": False},
    }}


_READ_TOOLS = (
    _tool("read_file", "Read a UTF-8 workspace file.", path="Relative file path"),
    _tool("list_files", "List a workspace directory.", path="Relative directory path, or . for the root"),
)
_WRITE_TOOL = _tool("write_file", "Write a UTF-8 workspace file.", path="Relative file path", content="File text")


def _workspace_file(root: Path, relative: str) -> Path:
    case_path_parts(relative)
    return safe_resolve_under_sandbox(root, relative)


def _run_tool(root: Path, function: dict[str, Any], mode: SandboxMode, secrets: tuple[str, ...]) -> str:
    try:
        name = function.get("name")
        args = json.loads(function.get("arguments", ""))
        if (not isinstance(args, dict) or not isinstance(relative := args.get("path"), str)
                or redact_secrets(relative, secrets) != relative):
            raise ValueError
        if name == "list_files":
            directory = root if relative == "." else _workspace_file(root, relative)
            entries = []
            for item in sorted(directory.iterdir()):
                try:
                    checked = _workspace_file(root, item.relative_to(root).as_posix())
                except ValueError:
                    continue
                entries.append(item.name + ("/" if checked.is_dir() else ""))
                if len(entries) >= 256:
                    break
            return json.dumps(redact_secrets(entries, secrets), ensure_ascii=False)
        if name == "read_file":
            path = _workspace_file(root, relative)
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > _FILE_LIMIT:
                raise ValueError
            with path.open("r", encoding="utf-8") as stream:
                return redact_secrets(stream.read(_FILE_LIMIT), secrets)
        if name == "write_file" and mode == "workspace-write" and isinstance(content := args.get("content"), str):
            path = _workspace_file(root, relative)
            if len(content.encode("utf-8")) > _FILE_LIMIT or redact_secrets(content, secrets) != content:
                raise ValueError
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            return "File written"
    except (OSError, ValueError, TypeError, RecursionError):
        pass
    return "Tool refused: invalid arguments, file, workspace path, or permissions"


class OpenAIAPIRunner(BaseAgentRunner):
    agent_id = "openai_api"
    display_name = "OpenAI API"
    supports_reasoning_effort = True

    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings
        self.cli_info = None
        self._sessions: dict[str, tuple[Path, list[dict[str, Any]]]] = {}

    async def detect_cli(self, override: str | None = None) -> CodexCLIInfo:
        self.cli_info = CodexCLIInfo(
            usable_without_binary=True, error=None if api_key(self.settings) else "OpenAI-compatible API key is not set",
        )
        return self.cli_info

    def close_session(self, thread_id: str) -> None:
        self._sessions.pop(thread_id, None)

    async def execute_turn(
        self, prompt: str, sandbox_dir: Path, sandbox_mode: SandboxMode = "workspace-write",
        *, codex_model: str | None = None, thread_id: str | None = None,
        reasoning_effort: str | None = None, timeout_sec: float = 90,
        cancel_event: asyncio.Event | None = None, on_event: EventCallback | None = None,
        image_paths: list[Path] | None = None,
    ) -> CodexTurnOutput:
        started = perf_counter()
        result = CodexTurnOutput(thread_id=thread_id)
        if cancel_event is not None and cancel_event.is_set():
            result.cancelled = True
            return result
        key = api_key(self.settings)
        if not key:
            result.stderr = "OpenAI-compatible API key is not set"
            return result
        secrets = api_secrets(self.settings)
        if sandbox_mode not in {"read-only", "workspace-write"}:
            raise ValueError("Unsupported sandbox mode")
        model = codex_model or "gpt-4o"
        if not valid_api_model(model) or redact_secrets(model, secrets) != model:
            raise ValueError("Invalid model ID")
        root = sandbox_dir.resolve(strict=True)
        if thread_id is not None:
            previous = self._sessions.get(thread_id)
            if previous is None or previous[0] != root:
                raise ValueError("Session is unavailable in this sandbox")
            messages = list(previous[1])
        else:
            messages = [{"role": "system", "content": (
                "Complete the benchmark in the current workspace using only the supplied file tools. "
                "Follow the user's output format exactly."
            )}]
            thread_id = str(uuid4())

        content: str | list[dict[str, Any]] = redact_secrets(prompt, secrets)
        if image_paths:
            content = [{"type": "text", "text": content}]
            for image_path in image_paths:
                image = _workspace_file(root, image_path.relative_to(root).as_posix())
                if not image.is_file() or image.stat().st_size > _FILE_LIMIT:
                    raise ValueError("Invalid workspace image")
                encoded = base64.b64encode(image.read_bytes()).decode("ascii")
                content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}})
        messages.append({"role": "user", "content": content})
        tools = list(_READ_TOOLS)
        if sandbox_mode == "workspace-write":
            tools.append(_WRITE_TOOL)
        events: list[str] = []

        async def emit(event: dict[str, Any]) -> None:
            event = redact_secrets(event, secrets)
            events.append(json.dumps(event, ensure_ascii=False) + "\n")
            if on_event is not None:
                pending = on_event(event)
                if inspect.isawaitable(pending):
                    await pending

        async def interact() -> None:
            await emit({"type": "thread.started", "thread_id": thread_id})
            async with await api_client(self.settings, key, timeout=max(0.1, timeout_sec)) as client:
                for round_index in range(_TOOL_ROUNDS + 1):
                    body: dict[str, Any] = {"model": model, "messages": messages, "tools": tools,
                                            "tool_choice": "none" if round_index == _TOOL_ROUNDS else "auto"}
                    if reasoning_effort:
                        body["reasoning_effort"] = reasoning_effort
                    response = await client.post("chat/completions", json=body)
                    response.raise_for_status()
                    data = response.json()
                    message = data["choices"][0]["message"]
                    text = message.get("content")
                    thinking = message.get("reasoning_content")
                    if isinstance(thinking, str) and thinking:
                        result.reasoning_events_count += 1
                        result.reasoning_chars += len(thinking)
                    usage = data.get("usage") or {}
                    details = usage.get("prompt_tokens_details") or {}
                    normalized = usage | {
                        "input_tokens": usage.get("prompt_tokens", usage.get("input_tokens")),
                        "output_tokens": usage.get("completion_tokens", usage.get("output_tokens")),
                        "cached_input_tokens": details.get("cached_tokens", usage.get("cached_input_tokens")),
                    }
                    _consume_event({"type": "turn.completed", "usage": normalized}, result)
                    calls = message.get("tool_calls")
                    if not calls:
                        result.agent_message = redact_secrets(text, secrets) if isinstance(text, str) else ""
                        messages.append({"role": "assistant", "content": result.agent_message})
                        await emit({"type": "item.completed", "item": {"type": "agent_message",
                                                                      "text": result.agent_message}})
                        await emit({"type": "turn.completed", "usage": normalized})
                        result.thread_id = thread_id
                        result.exit_code = 0
                        return
                    if round_index == _TOOL_ROUNDS or not isinstance(calls, list) or len(calls) > 32:
                        result.stderr = "OpenAI-compatible API exceeded the tool budget"
                        break
                    assistant = {"role": "assistant", "content": text, "tool_calls": calls}
                    if isinstance(thinking, str) and thinking:
                        assistant["reasoning_content"] = thinking
                    messages.append(redact_secrets(assistant, secrets))
                    for call in calls:
                        function = call["function"]
                        call_id = redact_secrets(call["id"], secrets)
                        await emit({"type": "tool_use", "item": {"type": "tool_call", "name": function.get("name")}})
                        outcome = _run_tool(root, function, sandbox_mode, secrets)
                        messages.append({"role": "tool", "tool_call_id": call_id, "content": outcome})
                        await emit({"type": "tool_result", "item": {"type": "tool_result"}})
            result.failed = True
            result.exit_code = 1

        task = asyncio.create_task(interact())
        stop = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
        try:
            done, _ = await asyncio.wait({task, stop} if stop else {task}, timeout=max(0, timeout_sec),
                                         return_when=asyncio.FIRST_COMPLETED)
            if task in done:
                await task
            elif stop is not None and stop in done:
                result.cancelled = True
            else:
                result.timed_out = True
        except httpx.HTTPStatusError as exc:
            result.failed, result.exit_code = True, 1
            result.stderr = f"OpenAI-compatible API returned HTTP {exc.response.status_code}"
        except (httpx.TimeoutException, TimeoutError):
            result.timed_out = True
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, IndexError, TypeError, AttributeError):
            result.failed, result.exit_code = True, 1
            result.stderr = "Invalid or unavailable OpenAI-compatible API response"
        finally:
            tasks = (task, stop) if stop else (task,)
            for pending in tasks:
                if not pending.done():
                    pending.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            result.duration_ms = (perf_counter() - started) * 1000
            result.raw_stdout = "".join(events)
        if result.exit_code == 0:
            self._sessions[thread_id] = (root, messages)
        return result

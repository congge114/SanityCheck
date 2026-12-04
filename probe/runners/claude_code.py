from __future__ import annotations

from pathlib import Path
from typing import Any

from probe.codex_runner import CodexTurnOutput, SandboxMode
from probe.runners.base import JSONLCLIRunner


class ClaudeCodeRunner(JSONLCLIRunner):
    agent_id = "claude_code"
    display_name = "Claude Code"
    executable = "claude"
    required_flags = frozenset({"--output-format"})

    def arguments(self, flags: frozenset[str], mode: SandboxMode) -> list[str]:
        args = ["-p", "--output-format", "stream-json", "--verbose"]
        read_only = mode == "read-only"
        if "--permission-mode" in flags:
            args.extend(["--permission-mode", "plan" if read_only else "acceptEdits"])
        else:
            allowed = next((flag for flag in ("--allowedTools", "--allowed-tools") if flag in flags), None)
            if not read_only or allowed is None:
                raise ValueError("Claude Code CLI lacks sandbox permission options")
            args.extend([allowed, "Read,Glob,Grep"])
        if "--restricted" in flags:
            args.append("--restricted")
        elif "--safe-mode" in flags:
            args.append("--safe-mode")
        if "--tools" in flags:
            args.extend(["--tools", "Read,Glob,Grep" if read_only else "Read,Glob,Grep,Edit,Write"])
        return args

    def configure(self, args: list[str], flags: frozenset[str], directory: Path) -> None:
        if {"--strict-mcp-config", "--mcp-config"} <= flags:
            args.extend(["--strict-mcp-config", "--mcp-config", "{}"])
        if "--settings" in flags and "--restricted" not in args and "--safe-mode" not in args:
            settings = directory / "settings.json"
            settings.write_text('{"disableAllHooks":true}', encoding="utf-8")
            args.extend(["--settings", str(settings)])

    def consume_event(self, event: dict[str, Any], result: CodexTurnOutput) -> None:
        kind = event["type"]
        if kind == "system" and isinstance(event.get("session_id"), str):
            result.thread_id = event["session_id"]
        elif kind == "assistant" and isinstance(message := event.get("message"), dict):
            blocks = message.get("content")
            if isinstance(blocks, list):
                for block in blocks:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "thinking":
                        result.reasoning_events_count += 1
                        if isinstance(text := block.get("thinking"), str):
                            result.reasoning_chars += len(text)
                    elif block.get("type") == "text" and isinstance(text := block.get("text"), str):
                        result.agent_message += text
        elif kind == "result":
            if isinstance(event.get("result"), str):
                result.agent_message = event["result"]
            result.failed = event.get("is_error") is True
            usage = event.get("usage")
            if isinstance(usage, dict):
                for key, field in (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens"),
                                   ("cache_read_input_tokens", "cached_input_tokens")):
                    if type(value := usage.get(key)) is int and value >= 0:
                        setattr(result, field, value)

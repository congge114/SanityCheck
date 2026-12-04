from __future__ import annotations

from pathlib import Path
from typing import Any

from probe.codex_runner import CodexTurnOutput, SandboxMode
from probe.runners.base import JSONLCLIRunner


class GeminiCLIRunner(JSONLCLIRunner):
    agent_id = "gemini_cli"
    display_name = "Gemini CLI"
    executable = "gemini"
    required_flags = frozenset({"--output-format", "--approval-mode"})

    def arguments(self, flags: frozenset[str], mode: SandboxMode) -> list[str]:
        args = ["--output-format", "stream-json", "--approval-mode", "plan" if mode == "read-only" else "auto_edit"]
        if "--extensions" in flags:
            args.extend(["--extensions", "none"])
        return args

    def configure(self, args: list[str], flags: frozenset[str], directory: Path) -> None:
        policy_flag = next((flag for flag in ("--admin-policy", "--policy") if flag in flags), None)
        if policy_flag:
            policy = directory / "benchmark.toml"
            policy.write_text(
                '[[rule]]\ntoolName = ["run_shell_command", "web_fetch", "google_web_search"]\n'
                'decision = "deny"\npriority = 999\n\n'
                '[[rule]]\nmcpName = "*"\ndecision = "deny"\npriority = 999\n',
                encoding="utf-8",
            )
            args.extend([policy_flag, str(policy)])

    def consume_event(self, event: dict[str, Any], result: CodexTurnOutput) -> None:
        kind = event["type"]
        if kind == "init" and isinstance(event.get("session_id"), str):
            result.thread_id = event["session_id"]
        elif kind == "message" and event.get("role") == "assistant":
            content = event.get("content")
            if isinstance(content, str):
                if event.get("thought") is True or event.get("is_thought") is True:
                    result.reasoning_events_count += 1
                    result.reasoning_chars += len(content)
                elif event.get("delta") is True:
                    result.agent_message += content
                else:
                    result.agent_message = content
        elif kind == "result":
            result.failed = event.get("status") == "error" or bool(event.get("error"))
            stats = event.get("stats")
            if isinstance(stats, dict):
                for key, field in (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens"),
                                   ("cached", "cached_input_tokens"), ("cached_input_tokens", "cached_input_tokens"),
                                   ("thoughts", "reasoning_tokens")):
                    if type(value := stats.get(key)) is int and value >= 0:
                        setattr(result, field, value)

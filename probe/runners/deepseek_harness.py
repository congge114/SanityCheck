from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from probe.runners.base import JSONLCLIRunner

if TYPE_CHECKING:
    from probe.codex_runner import CodexCLIInfo, CodexTurnOutput, SandboxMode

_USAGE_KEYS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("input_tokens", ("inputTokens", "input_tokens", "prompt_tokens")),
    ("output_tokens", ("outputTokens", "output_tokens", "completion_tokens")),
    ("reasoning_tokens", ("reasoningTokens", "reasoning_tokens", "reasoning_output_tokens")),
    ("cached_input_tokens", ("cacheReadTokens", "cached_input_tokens", "cache_read_input_tokens")),
)


_DSH_AUTH_PATCH = (
    "- id: credentials\n  disabled: false\n"
    "- id: authorization\n  disabled: false\n"
    "- id: deepseek-account\n  disabled: false\n"
)


class DeepSeekHarnessRunner(JSONLCLIRunner):
    agent_id = "deepseek_harness"
    display_name = "DeepSeek Harness"
    executable = "dsh"
    executables = ("dsh", "deepseek-harness")
    required_flags = frozenset()

    async def detect_cli(self, override: str | None = None) -> CodexCLIInfo:
        from probe.codex_runner import CodexCLIInfo, SandboxContext, _flags, _inspect_cli

        info = await super().detect_cli(override)
        flags = info.supported_flags
        formats = {"--jsonl", "--json"}
        if not info.available or info.binary is None:
            return info
        needs_headless_help = "--profile" in flags and (
            not formats.intersection(flags)
            or not {"--permission-mode", "--mode", "--session-id"}.intersection(flags)
        )
        if needs_headless_help:
            try:
                async with SandboxContext() as sandbox:
                    code, help_text = await _inspect_cli(
                        info.binary, ["--profile", "headless", "--help"], sandbox.sandbox_dir,
                    )
                if not code:
                    flags = flags | _flags(help_text)
            except (OSError, ValueError, TimeoutError):
                if not formats.intersection(flags):
                    self.cli_info = CodexCLIInfo(
                        binary=info.binary, error="Could not inspect DeepSeek Harness headless profile",
                    )
                    return self.cli_info
        if not formats.intersection(flags):
            self.cli_info = CodexCLIInfo(binary=info.binary, error="Missing CLI flags: --jsonl or --json required")
        else:
            self.cli_info = CodexCLIInfo(binary=info.binary, version=info.version, supported_flags=flags)
        self.supports_multi_turn = self.cli_info.available and self.resume_flag(flags) is not None
        return self.cli_info

    def normalize_event(self, event: dict[str, Any]) -> dict[str, Any] | None:
        if isinstance(event.get("type"), str):
            return event
        if isinstance(event.get("event"), str):
            return {**event, "type": event["event"]}
        return None

    def resume_flag(self, flags: frozenset[str]) -> str | None:
        return "--session-id" if "--session-id" in flags else super().resume_flag(flags)

    def arguments(self, flags: frozenset[str], mode: SandboxMode) -> list[str]:
        args = ["--profile", "headless"] if "--profile" in flags else []
        args.append("--jsonl" if "--jsonl" in flags else "--json")
        preset = "read-only" if mode == "read-only" else "workspace-write"
        if "--permission-mode" in flags:
            args.extend(["--permission-mode", preset])
        elif "--mode" in flags:
            args.extend(["--mode", preset])
        if "--approval-policy" in flags:
            args.extend(["--approval-policy", "never"])
        return args

    def _insert_patch(self, args: list[str], patch_path: Path) -> None:
        insert_at = 2 if args[:2] == ["--profile", "headless"] else 0
        args[insert_at:insert_at] = ["--patch", str(patch_path)]

    def configure(self, args: list[str], flags: frozenset[str], directory: Path) -> None:
        if "--patch" in flags and "--profile" in flags:
            patch_path = directory / "dsh-auth.patch.yml"
            patch_path.write_text(_DSH_AUTH_PATCH, encoding="utf-8")
            self._insert_patch(args, patch_path)

    def apply_model(self, args: list[str], flags: frozenset[str], model: str, directory: Path) -> None:
        if "--model" in flags:
            args.extend(["--model", model])
            return
        if "--patch" not in flags:
            raise ValueError("CLI lacks --model or --patch")
        from probe.agent_models import read_dsh_default_model_config

        _, detected_provider, _ = read_dsh_default_model_config()
        provider = detected_provider or "deepseek-official"
        patch_path = directory / "dsh-model.patch.yml"
        patch_path.write_text(
            f"- id: agent-default-model\n  config:\n    provider: {json.dumps(provider)}\n    model: {json.dumps(model)}\n",
            encoding="utf-8",
        )
        self._insert_patch(args, patch_path)

    def consume_event(self, event: dict[str, Any], result: CodexTurnOutput) -> None:
        kind = event.get("type") or event.get("event")
        if kind in ("session", "init", "final", "result"):
            session = event.get("sessionId") or event.get("session_id")
            if isinstance(session, str) and session:
                result.thread_id = session
        if kind in ("thinking", "reasoning", "text"):
            text = event.get("text") or event.get("delta") or event.get("content") or ""
            if kind == "text":
                if isinstance(text, str):
                    result.agent_message += text
            else:
                result.reasoning_events_count += 1
                if isinstance(text, str):
                    result.reasoning_chars += len(text)
        elif kind in ("final", "result"):
            text = event.get("text")
            if not isinstance(text, str):
                text = event.get("result")
            if isinstance(text, str) and (text or not result.agent_message):
                result.agent_message = text
            reason = event.get("reason")
            if (event.get("is_error") is True or event.get("status") in ("error", "failed")
                    or isinstance(reason, dict) and reason.get("kind") in ("error", "aborted", "failed")):
                result.failed = True
        elif kind == "error":
            result.failed = True
            error = event.get("message") or event.get("error")
            if isinstance(error, dict):
                error = error.get("message")
            if not result.stderr:
                result.stderr = error if isinstance(error, str) else "DeepSeek Harness error"

        if kind in ("status", "usage", "final", "result"):
            usage = event.get("usage", event)
            if isinstance(usage, dict):
                accumulate = kind == "status" and event.get("phase") == "step_end"
                for field, aliases in _USAGE_KEYS:
                    for key in aliases:
                        value = usage.get(key)
                        if type(value) is int and value >= 0:
                            setattr(result, field, (getattr(result, field) + value) if accumulate else value)
                            break

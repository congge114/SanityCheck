from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

from core.profiles import _model_slug, infer_effort_from_slug
from probe.codex_runner import CodexTurnOutput, EventCallback, SandboxMode, _error_text, _step_update_errors
from probe.runners.base import JSONLCLIRunner


class GeminiCLIRunner(JSONLCLIRunner):
    agent_id = "gemini_cli"
    display_name = "Gemini / Antigravity CLI"
    executable = "gemini"
    executables = ("gemini", "agy")
    required_flags = frozenset({"--output-format", "--approval-mode"})

    def _is_antigravity(self, flags: frozenset[str]) -> bool:
        return not self.required_flags <= flags and {"--output-format", "--mode"} <= flags and bool(
            {"--print", "-p"} & flags
        )

    def missing_flags(self, flags: frozenset[str]) -> set[str]:
        if self.required_flags <= flags or self._is_antigravity(flags):
            return set()
        return {"--approval-mode (Gemini) or --mode with --print/-p (Antigravity)"} | (
            {"--output-format"} - flags
        )

    def resume_flag(self, flags: frozenset[str]) -> str | None:
        if self._is_antigravity(flags):
            return "--conversation" if "--conversation" in flags else None
        return super().resume_flag(flags)

    def effort_args(
        self, flags: frozenset[str], reasoning_effort: str | None, model: str | None = None,
    ) -> list[str]:
        if reasoning_effort and self._is_antigravity(flags) and "--effort" in flags:
            slug = _model_slug(model)
            if infer_effort_from_slug(model) or (slug.endswith("-max") and len(slug) > 4):
                return []
            return ["--effort", reasoning_effort]
        return []

    def arguments(self, flags: frozenset[str], mode: SandboxMode) -> list[str]:
        if self._is_antigravity(flags):
            print_flag = "-p" if "-p" in flags else "--print"
            args = [print_flag, "--output-format", "stream-json", "--mode",
                    "plan" if mode == "read-only" else "accept-edits"]
            if "--sandbox" in flags:
                args.append("--sandbox")
                if mode == "workspace-write" and "--dangerously-skip-permissions" in flags:
                    args.append("--dangerously-skip-permissions")
            if "--disable-slash-commands" in flags:
                args.append("--disable-slash-commands")
            return args
        args = ["--output-format", "stream-json", "--approval-mode", "plan" if mode == "read-only" else "auto_edit"]
        if "--extensions" in flags:
            args.extend(["--extensions", "none"])
        return args

    def configure(self, args: list[str], flags: frozenset[str], directory: Path) -> None:
        if self._is_antigravity(flags):
            return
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

    def prompt_payload(self, args: list[str], flags: frozenset[str], prompt: str) -> str:
        if self._is_antigravity(flags) and "--input-format" in flags:
            # Modern agy consumes an argument after a bare -p. In stream input
            # mode the actual prompt belongs in a user envelope on stdin.
            args[0] += "="
            args.extend(["--input-format", "stream-json"])
            return json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
        return prompt

    def normalize_event(self, event: dict[str, Any]) -> dict[str, Any] | None:
        if isinstance(event.get("type"), str):
            return event
        if "type" not in event and isinstance(event.get("event"), str):
            return {**event, "type": event["event"]}
        return None

    async def complete_output(
        self, flags: frozenset[str], output: CodexTurnOutput, on_event: EventCallback | None,
    ) -> None:
        if output.streamed_event_count > 0 or not self._is_antigravity(flags):
            return
        native_events = []
        for line in output.raw_stdout.splitlines():
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(event, dict) and "type" not in event and isinstance(event.get("event"), str):
                native_events.append({**event, "type": event["event"]})
        if not native_events:
            return
        output.agent_message = ""
        for event in native_events:
            self.consume_event(event, output)
            if on_event is not None:
                pending = on_event(event)
                if inspect.isawaitable(pending):
                    await pending

    def consume_event(self, event: dict[str, Any], result: CodexTurnOutput) -> None:
        kind = event["type"]
        raw_payload = event.get(kind)
        payload = raw_payload if isinstance(raw_payload, dict) else event
        for row in (event, payload):
            session = row.get("conversation_id") or row.get("session_id")
            if isinstance(session, str) and session:
                result.thread_id = session

        if kind in {"message", "assistant"}:
            role = payload.get("role", event.get("role", "assistant"))
            if role == "assistant":
                if payload.get("thought") is True or payload.get("is_thought") is True:
                    _record_thought(result, payload.get("content"))
                else:
                    text = _message_text(payload.get("content"), result)
                    if text:
                        if event.get("delta") is True or payload.get("delta") is True:
                            result.agent_message += text
                        else:
                            result.agent_message = text
        elif kind in {"text_delta", "step_update"}:
            delta = payload.get("text_delta") or payload.get("delta") or payload.get("text") or payload.get("content")
            if isinstance(delta, dict):
                delta = delta.get("text")
            if isinstance(delta, str):
                result.agent_message += delta
            if kind == "step_update":
                usage = payload.get("usage")
                if isinstance(usage, dict) and str(payload.get("state", "DONE")).upper() == "DONE":
                    _record_usage(result, usage, accumulate=True)
                for error in _step_update_errors(payload):
                    line = " ".join(error.split())[:300]
                    if line not in result.stderr:
                        result.stderr = "\n".join(part for part in (result.stderr.rstrip(), line) if part)
        elif kind in {"result", "error"}:
            result.failed |= kind == "error" or any(
                str(row.get("status", "")).casefold() == "error" or row.get("is_error") is True or bool(row.get("error"))
                for row in (event, payload)
            )
            if kind == "error":
                for row in (payload, event) if payload is not event else (event,):
                    for key in ("error", "error_message", "error_details", "message"):
                        if err := _error_text(row.get(key)):
                            line = " ".join(err.split())[:300]
                            if line not in result.stderr:
                                result.stderr = "\n".join(part for part in (result.stderr.rstrip(), line) if part)
                            break
            else:
                answer = raw_payload if isinstance(raw_payload, str) else (
                    payload.get("response") or payload.get("text") or payload.get("content") or payload.get("message")
                    or payload.get("result")
                )
                if isinstance(answer, dict):
                    answer = answer.get("content")
                if text := _message_text(answer, result):
                    result.agent_message = text
            denied = payload.get("denied_actions") or event.get("denied_actions")
            if isinstance(denied, list) and denied and not result.agent_message.strip():
                result.failed = True
                if not result.stderr.strip():
                    names = [str(item.get("display_name") or item.get("action") or item)
                             if isinstance(item, dict) else str(item) for item in denied]
                    result.stderr = "Antigravity CLI denied tool permissions in headless mode: " + ", ".join(names)
            for row in (event, payload) if payload is not event else (event,):
                for key in ("stats", "usage"):
                    if isinstance(usage := row.get(key), dict):
                        _record_usage(result, usage)


def _record_thought(result: CodexTurnOutput, text: Any) -> None:
    if isinstance(text, str):
        result.reasoning_events_count += 1
        result.reasoning_chars += len(text)


def _message_text(content: Any, result: CodexTurnOutput) -> str:
    if isinstance(content, str):
        return content
    texts = []
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and isinstance(text := block.get("text"), str):
                texts.append(text)
            elif block.get("type") == "thinking":
                _record_thought(result, block.get("thinking", block.get("text")))
    return "".join(texts)


def _record_usage(result: CodexTurnOutput, usage: dict[str, Any], *, accumulate: bool = False) -> None:
    for field, aliases in (
        ("input_tokens", ("input_tokens",)),
        ("output_tokens", ("output_tokens",)),
        ("cached_input_tokens", ("cached_input_tokens", "cache_read_tokens", "cached")),
        ("reasoning_tokens", ("reasoning_tokens", "thinking_tokens", "thoughts_token_count",
                              "reasoning_output_tokens", "thoughts")),
    ):
        for key in aliases:
            if type(value := usage.get(key)) is int and value >= 0:
                setattr(result, field, getattr(result, field) + value if accumulate else value)
                break

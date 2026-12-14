from __future__ import annotations

import asyncio
import os
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Any

from core.models import AgentId
from core.platform import build_augmented_env, find_cli_binary, is_windows
from core.proxy_detect import ProxyDetector

if TYPE_CHECKING:
    from core.config import AppSettings
    from probe.codex_runner import CodexCLIInfo, CodexTurnOutput, EventCallback, SandboxMode


class BaseAgentRunner(ABC):
    agent_id: AgentId
    display_name: str
    supports_reasoning_effort = False
    supports_multi_turn = True
    cli_info: CodexCLIInfo | None = None

    @abstractmethod
    async def detect_cli(self, override: str | None = None) -> CodexCLIInfo: ...

    @abstractmethod
    async def execute_turn(
        self, prompt: str, sandbox_dir: Path, sandbox_mode: SandboxMode = "workspace-write",
        *, codex_model: str | None = None, thread_id: str | None = None,
        reasoning_effort: str | None = None, timeout_sec: float = 90,
        cancel_event: asyncio.Event | None = None, on_event: EventCallback | None = None,
        image_paths: list[Path] | None = None,
    ) -> CodexTurnOutput: ...

    def close_session(self, thread_id: str) -> None:
        """Release adapter-owned conversation state after a benchmark case."""


def redact_secrets(value: Any, secrets: tuple[str, ...]) -> Any:
    if not secrets:
        return value
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[redacted]")
        return value
    if isinstance(value, dict):
        return {redact_secrets(key, secrets): redact_secrets(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_secrets(item, secrets) for item in value]
    return value


def cli_secrets(*additional_names: str) -> tuple[str, ...]:
    names = ("OPENAI_API_KEY", "CODEX_API_KEY", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN",
             "GEMINI_API_KEY", "GOOGLE_API_KEY", "DEEPSEEK_API_KEY", *additional_names)
    return tuple(sorted({value for name in names if (value := os.environ.get(name))}, key=len, reverse=True))


_PROXY_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")


def build_cli_proxy_env(proxy_override: str | None = None) -> tuple[dict[str, str], str, tuple[str, ...]]:
    env = build_augmented_env()
    override = (proxy_override or "").strip()
    proxy = ProxyDetector().detect(proxy_override)
    detected_proxy = (proxy.proxy_url or "").strip()
    keys = (*_PROXY_KEYS, *(key.lower() for key in _PROXY_KEYS))
    secrets = tuple(sorted({
        value for value in (override, detected_proxy, *(env.get(key, "").strip() for key in keys)) if value
    }, key=len, reverse=True))
    invalid = any(char in value for value in (proxy_override or "", proxy.proxy_url or "") for char in "\r\n\x00")
    if detected_proxy and not invalid and (override or not any(env.get(key, "").strip() for key in keys)):
        env.update(dict.fromkeys(_PROXY_KEYS if is_windows() else keys, detected_proxy))
    return env, detected_proxy, secrets


class JSONLCLIRunner(BaseAgentRunner):
    executable: str
    executables: tuple[str, ...] | None = None
    required_flags: frozenset[str]

    def __init__(
        self, override: str | None = None, *, secret_env: str = "OPENAI_API_KEY",
        proxy_override: str | None = None,
    ) -> None:
        self.override = override
        self.cli_info = None
        self.secret_env = secret_env
        self.proxy_override = proxy_override

    async def detect_cli(self, override: str | None = None) -> CodexCLIInfo:
        from probe.codex_runner import CodexCLIInfo, SandboxContext, _flags, _inspect_cli

        binary = find_cli_binary(self.executables or (self.executable,), override if override is not None else self.override)
        if binary is None:
            self.cli_info = CodexCLIInfo(error=f"{self.display_name} was not found")
            return self.cli_info
        try:
            async with SandboxContext() as sandbox:
                inspected = await asyncio.gather(*(
                    _inspect_cli(binary, [flag], sandbox.sandbox_dir) for flag in ("--version", "--help")
                ), return_exceptions=True)
            if any(isinstance(entry, BaseException) for entry in inspected):
                raise ValueError("CLI inspection failed")
            (version_code, version), (help_code, help_text) = inspected
            flags = _flags(help_text)
            missing = self.missing_flags(flags)
            if version_code or help_code or missing:
                message = f"Missing CLI flags: {', '.join(sorted(missing))}" if missing else "CLI inspection failed"
                self.cli_info = CodexCLIInfo(binary=binary, error=message)
            else:
                secrets = self._secrets()
                self.cli_info = CodexCLIInfo(
                    binary=binary, version=redact_secrets(version.strip()[:200], secrets),
                    supported_flags=flags,
                )
                self.supports_multi_turn = self.resume_flag(flags) is not None
                self.supports_reasoning_effort = bool(self.effort_args(flags, "high"))
        except (OSError, ValueError):
            self.cli_info = CodexCLIInfo(binary=binary, error=f"Could not inspect {self.display_name}")
        return self.cli_info

    def _secrets(self) -> tuple[str, ...]:
        return cli_secrets(self.secret_env)

    def missing_flags(self, flags: frozenset[str]) -> set[str]:
        return set(self.required_flags - flags)

    def resume_flag(self, flags: frozenset[str]) -> str | None:
        return "--resume" if "--resume" in flags else None

    def effort_args(
        self, flags: frozenset[str], reasoning_effort: str | None, model: str | None = None,
    ) -> list[str]:
        return []

    @abstractmethod
    def arguments(self, flags: frozenset[str], mode: SandboxMode) -> list[str]: ...

    @abstractmethod
    def consume_event(self, event: dict[str, Any], result: CodexTurnOutput) -> None: ...

    def normalize_event(self, event: dict[str, Any]) -> dict[str, Any] | None:
        return event if isinstance(event.get("type"), str) else None

    async def execute_turn(
        self, prompt: str, sandbox_dir: Path, sandbox_mode: SandboxMode = "workspace-write",
        *, codex_model: str | None = None, thread_id: str | None = None,
        reasoning_effort: str | None = None, timeout_sec: float = 90,
        cancel_event: asyncio.Event | None = None, on_event: EventCallback | None = None,
        image_paths: list[Path] | None = None,
        idle_timeout_sec: float | None = None,
        active_grace_sec: float = 0.0,
    ) -> CodexTurnOutput:
        from probe.codex_models import MODEL_ID_PATTERN, REASONING_EFFORT_PATTERN
        from probe.codex_runner import CodexTurnOutput, SandboxContext, run_cli_turn

        started = perf_counter()
        result = CodexTurnOutput(thread_id=thread_id)
        if cancel_event is not None and cancel_event.is_set():
            result.cancelled = True
            return result
        cli = self.cli_info or await self.detect_cli()
        if not cli.available or cli.binary is None:
            result.stderr = cli.error or f"{self.display_name} unavailable"
            return result
        if sandbox_mode not in {"read-only", "workspace-write"}:
            raise ValueError("Unsupported sandbox mode")
        if codex_model is not None and not MODEL_ID_PATTERN.fullmatch(codex_model):
            raise ValueError("Invalid model ID")
        resume_flag = self.resume_flag(cli.supported_flags)
        if thread_id is not None and (not MODEL_ID_PATTERN.fullmatch(thread_id) or resume_flag is None):
            raise ValueError("Unsupported session ID or resume option")
        if reasoning_effort and not REASONING_EFFORT_PATTERN.fullmatch(reasoning_effort):
            raise ValueError("Invalid reasoning effort")
        args = self.arguments(cli.supported_flags, sandbox_mode)
        async with SandboxContext() as controls:
            if codex_model is not None:
                self.apply_model(args, cli.supported_flags, codex_model, controls.sandbox_dir)
            if thread_id is not None:
                assert resume_flag is not None
                args.extend([resume_flag, thread_id])
            args.extend(self.effort_args(cli.supported_flags, reasoning_effort, codex_model))
            wire_prompt = self.prompt_payload(args, cli.supported_flags, prompt)
            custom_stream = wire_prompt != prompt
            self.configure(args, cli.supported_flags, controls.sandbox_dir)
            output = await run_cli_turn(
                cli.binary, args, wire_prompt, sandbox_dir.resolve(strict=True), result,
                started, timeout_sec, cancel_event, on_event, self.consume_event, secrets=self._secrets(),
                idle_timeout_sec=None if custom_stream else idle_timeout_sec,
                active_grace_sec=active_grace_sec,
                proxy_override=self.proxy_override, normalize_event=self.normalize_event,
            )
        await self.complete_output(cli.supported_flags, output, on_event)
        return output

    def apply_model(self, args: list[str], flags: frozenset[str], model: str, directory: Path) -> None:
        if "--model" not in flags:
            raise ValueError("CLI lacks --model")
        args.extend(["--model", model])

    def prompt_payload(self, args: list[str], flags: frozenset[str], prompt: str) -> str:
        return prompt

    async def complete_output(
        self, flags: frozenset[str], output: CodexTurnOutput, on_event: EventCallback | None,
    ) -> None:
        """Process vendor event envelopes that the shared CLI transport does not dispatch."""

    def configure(self, args: list[str], flags: frozenset[str], directory: Path) -> None:
        """Add optional vendor policy flags and files in a separate temporary directory."""


def _codex(settings: AppSettings) -> BaseAgentRunner:
    from probe.codex_runner import CodexRunner
    return CodexRunner(settings.codex_binary, proxy_override=settings.proxy_override)


def _claude(settings: AppSettings) -> BaseAgentRunner:
    from probe.runners.claude_code import ClaudeCodeRunner
    return ClaudeCodeRunner(settings.claude_binary, secret_env=settings.openai_api_key_env,
                            proxy_override=settings.proxy_override)


def _gemini(settings: AppSettings) -> BaseAgentRunner:
    from probe.runners.gemini_cli import GeminiCLIRunner
    return GeminiCLIRunner(settings.gemini_binary, secret_env=settings.openai_api_key_env,
                           proxy_override=settings.proxy_override)


def _deepseek_harness(settings: AppSettings) -> BaseAgentRunner:
    from probe.runners.deepseek_harness import DeepSeekHarnessRunner
    return DeepSeekHarnessRunner(settings.dsh_binary, secret_env=settings.openai_api_key_env,
                                 proxy_override=settings.proxy_override)


def _compatible(settings: AppSettings) -> BaseAgentRunner:
    from probe.runners.openai_api import OpenAIAPIRunner
    return OpenAIAPIRunner(settings)


RUNNER_REGISTRY: dict[AgentId, Callable[[AppSettings], BaseAgentRunner]] = {
    "codex": _codex, "claude_code": _claude, "gemini_cli": _gemini,
    "deepseek_harness": _deepseek_harness, "openai_api": _compatible,
}


def create_runner(agent_id: AgentId, settings: AppSettings) -> BaseAgentRunner:
    return RUNNER_REGISTRY[agent_id](settings)

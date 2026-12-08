from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Any, Literal
from unicodedata import category
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, ValidationError, field_validator

from core.models import AgentId
from core.paths import get_settings_path

logger = logging.getLogger(__name__)


JudgeProvider = Literal[
    "openai_api",
    "anthropic_api",
    "gemini_api",
    "deepseek_api",
    "openrouter_api",
    "xai_api",
    "siliconflow_api",
    "dashscope_api",
    "moonshot_api",
    "zhipu_api",
    "ollama_api",
    "codex_cli",
    "claude_cli",
    "agy_cli",
    "gemini_cli",
]


class AppSettings(BaseModel):
    proxy_override: str | None = None
    codex_binary: str | None = None
    codex_model: str | None = None
    notifications_enabled: bool = True
    auto_check_updates: bool = True
    launch_at_login: bool = False
    ignored_update_version: str | None = None
    theme: Literal["light", "dark", "system"] = "light"
    companion_mode: Literal["pet", "floating", "off"] = "pet"
    pet_character: Literal["codex", "gemini", "claude"] = "codex"
    pet_follow_agent: bool = False
    pet_size: Literal["sm", "md", "lg"] = "md"
    companion_on_top: bool = True
    companion_hide_taskbar: bool = True
    companion_surface: Literal["glass", "solid", "high_contrast"] = "glass"
    pet_edge_cling_enabled: bool = True
    pet_edge_cling_delay_sec: int = Field(default=35, ge=10, le=600)
    case_timeout_multiplier: float = Field(default=1.0, ge=0.5, le=4.0)
    tokenizer_fingerprint_enabled: bool = True
    tokenizer_abort_on_mismatch: bool = True
    sniffer_upstream_url: str = "https://api.openai.com/v1"
    sniffer_port: int = Field(default=18921, ge=1, le=65535)
    default_agent: AgentId = "codex"
    claude_binary: str | None = None
    gemini_binary: str | None = None
    agy_binary: str | None = None
    openai_api_base_url: str = "https://api.openai.com/v1"
    openai_api_key_env: str = Field(default="OPENAI_API_KEY", pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    openai_api_key: str | None = Field(default=None, repr=False)
    judge_enabled: bool = False
    judge_provider: JudgeProvider = "openai_api"
    judge_base_url: str = "https://api.openai.com/v1"
    judge_model: str | None = None
    judge_api_key_env: str = Field(default="SANITYCHECK_JUDGE_API_KEY", pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    judge_api_key: str | None = Field(default=None, repr=False)

    @field_validator("ignored_update_version")
    @classmethod
    def validate_ignored_update_version(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if len(value) > 64 or any(char.isspace() or category(char).startswith("C") for char in value):
            raise ValueError("Invalid ignored update version")
        return value or None

    @field_validator("openai_api_base_url", "judge_base_url")
    @classmethod
    def validate_compatible_base(cls, value: str) -> str:
        parsed = urlsplit(value.strip())
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
                or parsed.query or parsed.fragment or any(char.isspace() for char in value)):
            raise ValueError("Expected an HTTP(S) API base URL without credentials, query, or fragment")
        _ = parsed.port
        return value.rstrip("/")

    @field_validator("openai_api_key", "judge_api_key")
    @classmethod
    def validate_compatible_key(cls, value: str | None) -> str | None:
        if value and (not value.isascii() or not value.isprintable() or any(char.isspace() for char in value)):
            raise ValueError("Invalid API key format")
        return value or None


class ConfigManager:
    _lock = RLock()

    def __init__(self, path: Path | None = None) -> None:
        self.path = path if path is not None else get_settings_path()

    def _backup_corrupt_file(self) -> Path | None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        for idx in range(100):
            suffix = f".corrupt.{stamp}" if idx == 0 else f".corrupt.{stamp}.{idx}"
            candidate = self.path.with_name(self.path.name + suffix)
            if not candidate.exists():
                try:
                    os.replace(self.path, candidate)
                    return candidate
                except OSError:
                    return None
        return None

    def load(self) -> AppSettings:
        with self._lock:
            try:
                raw = self.path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return AppSettings()
            except UnicodeDecodeError as exc:
                backup = self._backup_corrupt_file()
                logger.warning("Corrupt settings file %s backed up to %s (%s); using defaults", self.path, backup, exc)
                return AppSettings()
            try:
                return AppSettings.model_validate_json(raw)
            except (ValidationError, ValueError) as exc:
                backup = self._backup_corrupt_file()
                logger.warning("Invalid settings file %s backed up to %s (%s); using defaults", self.path, backup, exc)
                return AppSettings()

    def save(self, settings: AppSettings) -> AppSettings:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path: Path | None = None
            try:
                with NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.path.parent, delete=False
                ) as temporary:
                    temporary_path = Path(temporary.name)
                    temporary.write(settings.model_dump_json(indent=2) + "\n")
                    temporary.flush()
                    os.fsync(temporary.fileno())
                os.replace(temporary_path, self.path)
            finally:
                if temporary_path is not None:
                    temporary_path.unlink(missing_ok=True)
        return settings

    def preview_update(self, patch: dict[str, Any]) -> AppSettings:
        with self._lock:
            filtered = {key: value for key, value in patch.items()
                        if key not in {"openai_api_key", "judge_api_key"} or value is not None}
            merged = self.load().model_dump() | filtered
            return AppSettings.model_validate(merged)

    def update(self, patch: dict[str, Any]) -> AppSettings:
        with self._lock:
            return self.save(self.preview_update(patch))

    @staticmethod
    def public_dump(settings: AppSettings) -> dict[str, Any]:
        return settings.model_dump(exclude={"openai_api_key", "judge_api_key"}) | {
            "openai_api_key_set": bool(settings.openai_api_key),
            "judge_api_key_set": bool(settings.judge_api_key or os.environ.get(settings.judge_api_key_env)),
        }

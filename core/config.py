from __future__ import annotations

import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Any

from pydantic import BaseModel, Field

from core.paths import get_settings_path


class AppSettings(BaseModel):
    proxy_override: str | None = None
    codex_binary: str | None = None
    codex_model: str | None = None
    notifications_enabled: bool = True
    sniffer_upstream_url: str = "https://api.openai.com/v1"
    sniffer_port: int = Field(default=18921, ge=1, le=65535)


class ConfigManager:
    _lock = RLock()

    def __init__(self, path: Path | None = None) -> None:
        self.path = path if path is not None else get_settings_path()

    def load(self) -> AppSettings:
        try:
            return AppSettings.model_validate_json(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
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

    def update(self, patch: dict[str, Any]) -> AppSettings:
        with self._lock:
            merged = self.load().model_dump() | patch
            return self.save(AppSettings.model_validate(merged))

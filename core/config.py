from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import logging
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from threading import RLock
import time
from typing import Any, Literal
from unicodedata import category
from urllib.parse import urlsplit

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore[assignment]

from pydantic import BaseModel, Field, ValidationError, field_validator

from core.models import AgentId
from core.paths import get_settings_path

logger = logging.getLogger(__name__)

_WINDOWS_TRANSIENT_REPLACE_ERRORS = frozenset({5, 32, 33})
_REPLACE_RETRY_DELAYS = (0.03, 0.08, 0.16)


def _atomic_replace(src: Path, dst: Path) -> None:
    """Atomically replace dst with src, retrying briefly on Windows transient sharing locks."""
    for delay in _REPLACE_RETRY_DELAYS:
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            if sys.platform != "win32" or getattr(exc, "winerror", None) not in _WINDOWS_TRANSIENT_REPLACE_ERRORS:
                raise
            time.sleep(delay)
    os.replace(src, dst)


class ConfigIOError(RuntimeError):
    """Actionable configuration I/O error that preserves existing data on disk."""

    def __init__(self, message: str, path: Path) -> None:
        super().__init__(message)
        self.path = path


def lock_path_for(target: Path) -> Path:
    """Derive a stable lock file beside the canonical target path (independent of TMPDIR)."""
    resolved = target.resolve(strict=False)
    return resolved.with_name(f".{resolved.name}.lock")


@contextmanager
def process_file_lock(lock_path: Path, timeout_sec: float = 15.0) -> Iterator[None]:
    """Cross-process advisory exclusive file lock (POSIX flock / Windows msvcrt)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+b") as handle:
        if fcntl is not None:
            deadline = time.monotonic() + timeout_sec
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if exc.errno not in {errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK}:
                        raise
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for file lock: {lock_path}") from None
                    time.sleep(0.002)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        elif msvcrt is not None:  # pragma: no cover - Windows
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            deadline = time.monotonic() + timeout_sec
            while True:
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLOCK}:
                        raise
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for file lock: {lock_path}") from None
                    time.sleep(0.002)
            try:
                yield
            finally:
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:  # pragma: no cover - fallback
            yield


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
    dsh_binary: str | None = None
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

    def __init__(self, path: Path | None = None, *, lock_timeout_sec: float = 15.0) -> None:
        self.path = path if path is not None else get_settings_path()
        self.lock_timeout_sec = lock_timeout_sec

    @property
    def _lock_path(self) -> Path:
        return lock_path_for(self.path)

    def _backup_corrupt_file(self, tag: str = "corrupt") -> Path | None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        for idx in range(100):
            suffix = f".{tag}.{stamp}" if idx == 0 else f".{tag}.{stamp}.{idx}"
            candidate = self.path.with_name(self.path.name + suffix)
            if not candidate.exists():
                try:
                    if self.path.is_dir():
                        self.path.rename(candidate)
                    else:
                        _atomic_replace(self.path, candidate)
                    return candidate
                except OSError:
                    return None
        return None

    def _directory_error(self) -> ConfigIOError:
        return ConfigIOError(
            f"配置路径 {self.path} 当前是一个同名目录，且无法自动备份迁移。"
            f"请手动将该目录移走或重命名，并确认目录 {self.path.parent} 可读写后重试，原有内容已保留，无需重装。",
            self.path,
        )

    def _read_error(self, exc: OSError) -> ConfigIOError:
        return ConfigIOError(
            f"无法读取配置文件 {self.path}（{exc.strerror or exc.__class__.__name__}）。"
            f"请检查该文件及目录 {self.path.parent} 的读取权限后重试，原有配置未被修改，无需重装。",
            self.path,
        )

    def _write_error(self, exc: OSError) -> ConfigIOError:
        return ConfigIOError(
            f"无法写入配置文件 {self.path}（{exc.strerror or exc.__class__.__name__}）。"
            f"请检查目录 {self.path.parent} 的写入权限或解除文件占用后重试保存，原有配置未被修改，无需重装。",
            self.path,
        )

    def _lock_error(self, exc: BaseException) -> ConfigIOError:
        if isinstance(exc, TimeoutError):
            return ConfigIOError(
                f"无法获取配置锁 {self._lock_path}（等待超时，可能正被另一实例占用）。"
                f"已取消本次写入，原有配置 {self.path} 保持不变，请稍后重试。",
                self.path,
            )
        detail = exc.strerror if isinstance(exc, OSError) and exc.strerror else exc.__class__.__name__
        return ConfigIOError(
            f"无法打开配置锁 {self._lock_path}（{detail}）。"
            f"请检查目录 {self.path.parent} 的写入权限后重试，原有配置 {self.path} 未被修改，无需重装。",
            self.path,
        )

    def _load_with_recovery_lock(self) -> AppSettings:
        try:
            with process_file_lock(self._lock_path, timeout_sec=self.lock_timeout_sec):
                return self._load_unlocked(locked=True)
        except ConfigIOError:
            raise
        except TimeoutError as exc:
            raise self._lock_error(exc) from None
        except OSError as exc:
            raise self._lock_error(exc) from None

    def _load_unlocked(self, *, locked: bool = False) -> AppSettings:
        if self.path.is_dir():
            if not locked:
                return self._load_with_recovery_lock()
            backup = self._backup_corrupt_file("dir-backup")
            if backup is not None:
                logger.warning(
                    "Settings path %s was a directory; preserved as %s and fell back to defaults",
                    self.path, backup,
                )
                return AppSettings()
            raise self._directory_error()
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return AppSettings()
        except IsADirectoryError:
            if not locked:
                return self._load_with_recovery_lock()
            backup = self._backup_corrupt_file("dir-backup")
            if backup is not None:
                logger.warning(
                    "Settings path %s was a directory; preserved as %s and fell back to defaults",
                    self.path, backup,
                )
                return AppSettings()
            raise self._directory_error() from None
        except OSError as exc:
            raise self._read_error(exc) from None
        try:
            return AppSettings.model_validate_json(raw)
        except (ValidationError, ValueError):
            if not locked:
                return self._load_with_recovery_lock()
            backup = self._backup_corrupt_file()
            if backup is None:
                raise ConfigIOError(f"无法备份损坏的配置文件 {self.path}，已保留原文件并取消恢复。", self.path) from None
            logger.warning("Invalid settings file %s backed up to %s; using defaults", self.path, backup)
            return AppSettings()

    def _save_unlocked(self, settings: AppSettings) -> AppSettings:
        if self.path.is_dir():
            backup = self._backup_corrupt_file("dir-backup")
            if backup is None:
                raise self._directory_error()
            logger.warning("Settings path %s was a directory; preserved as %s before saving", self.path, backup)
        temporary_path: Path | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, delete=False
            ) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(settings.model_dump_json(indent=2) + "\n")
                temporary.flush()
                os.fsync(temporary.fileno())
            _atomic_replace(temporary_path, self.path)
            temporary_path = None
        except OSError as exc:
            raise self._write_error(exc) from None
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass
        return settings

    def _preview_update_unlocked(self, patch: dict[str, Any], *, locked: bool = False) -> AppSettings:
        filtered = {key: value for key, value in patch.items()
                    if key not in {"openai_api_key", "judge_api_key"} or value is not None}
        merged = self._load_unlocked(locked=locked).model_dump() | filtered
        return AppSettings.model_validate(merged)

    def load(self) -> AppSettings:
        with self._lock:
            return self._load_unlocked(locked=False)

    def save(self, settings: AppSettings) -> AppSettings:
        with self._lock:
            try:
                with process_file_lock(self._lock_path, timeout_sec=self.lock_timeout_sec):
                    return self._save_unlocked(settings)
            except ConfigIOError:
                raise
            except TimeoutError as exc:
                raise self._lock_error(exc) from None
            except OSError as exc:
                raise self._lock_error(exc) from None

    def preview_update(self, patch: dict[str, Any]) -> AppSettings:
        with self._lock:
            return self._preview_update_unlocked(patch, locked=False)

    def update(self, patch: dict[str, Any]) -> AppSettings:
        with self._lock:
            try:
                with process_file_lock(self._lock_path, timeout_sec=self.lock_timeout_sec):
                    updated = self._preview_update_unlocked(patch, locked=True)
                    return self._save_unlocked(updated)
            except (ConfigIOError, ValidationError):
                raise
            except TimeoutError as exc:
                raise self._lock_error(exc) from None
            except OSError as exc:
                raise self._lock_error(exc) from None

    @staticmethod
    def public_dump(settings: AppSettings) -> dict[str, Any]:
        return settings.model_dump(exclude={"openai_api_key", "judge_api_key"}) | {
            "openai_api_key_set": bool(settings.openai_api_key),
            "judge_api_key_set": bool(settings.judge_api_key or os.environ.get(settings.judge_api_key_env)),
        }

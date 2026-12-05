from __future__ import annotations

import json
import os
import re
import stat
import tomllib
from dataclasses import dataclass
from pathlib import Path

from core.models import CodexModelOption, CodexModelsResponse

MODEL_ID_PATTERN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,127}")
REASONING_EFFORT_PATTERN = re.compile(r"[a-zA-Z0-9_-]{1,32}")
_PROVIDER_ID_PATTERN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")
_MAX_CATALOG_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class CodexConfig:
    model: str | None = None
    reasoning_effort: str | None = None
    model_provider: str | None = None
    model_catalog_json: str | None = None


def _codex_home() -> Path:
    configured = os.environ.get("CODEX_HOME")
    return Path(configured).expanduser() if configured else Path.home() / ".codex"


def _is_regular_local_file(info: os.stat_result) -> bool:
    reparse_point = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not getattr(info, "st_file_attributes", 0) & reparse_point)


def _read_local_file(path: Path, *, max_bytes: int | None = None) -> str:
    # Windows can also address the same file through a trailing dot or an NTFS stream.
    if path.name.partition(":")[0].rstrip(" .").casefold() == "auth.json":
        raise OSError("Codex discovery cannot read authentication files")
    info = path.lstat()
    if not _is_regular_local_file(info):
        raise OSError("Codex discovery requires a regular local data file")
    if max_bytes is None:
        return path.read_text(encoding="utf-8")
    if info.st_size > max_bytes:
        raise OSError("Codex catalog exceeds the size limit")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as file:
        opened = os.fstat(file.fileno())
        if not _is_regular_local_file(opened) or not os.path.samestat(info, opened):
            raise OSError("Codex catalog changed before it could be read")
        data = file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise OSError("Codex catalog exceeds the size limit")
    return data.decode("utf-8")


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip() or None


def read_codex_config(home: Path | None = None) -> CodexConfig | None:
    """Extract only the allowlisted top-level Codex configuration fields."""
    try:
        directory = home if home is not None else _codex_home()
        config = tomllib.loads(_read_local_file(directory / "config.toml"))
    except (OSError, ValueError, RuntimeError):
        return None
    provider = _text(config.get("model_provider"))
    return CodexConfig(
        model=_text(config.get("model")),
        reasoning_effort=_text(config.get("model_reasoning_effort")),
        model_provider=provider if provider and _PROVIDER_ID_PATTERN.fullmatch(provider) else None,
        model_catalog_json=_text(config.get("model_catalog_json")),
    )


def _supported_levels(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    levels = (_text(item.get("effort") if isinstance(item, dict) else item) for item in value)
    return list(dict.fromkeys(level for level in levels if level is not None))


def _read_model_entries(path: Path, *, max_bytes: int | None = None) -> list[object] | None:
    try:
        data = json.loads(_read_local_file(path, max_bytes=max_bytes))
    except (OSError, ValueError, RecursionError):
        return None
    entries = data.get("models") if isinstance(data, dict) else data
    return entries if isinstance(entries, list) else None


def discover_codex_models(configured_model: str | None = None) -> CodexModelsResponse:
    configured = _text(configured_model)
    response = CodexModelsResponse(configured_model=configured)
    try:
        home = _codex_home()
    except (OSError, RuntimeError, ValueError):
        return response

    config = read_codex_config(home)
    if config is None:
        return response
    response.current_model = config.model
    response.current_reasoning_effort = config.reasoning_effort
    response.model_provider = config.model_provider

    custom_entries = None
    if config.model_catalog_json is not None:
        try:
            catalog_path = Path(config.model_catalog_json).expanduser()
        except (OSError, ValueError, RuntimeError):
            pass
        else:
            if catalog_path.is_absolute():
                custom_entries = _read_model_entries(catalog_path, max_bytes=_MAX_CATALOG_BYTES)
            elif not catalog_path.anchor:
                custom_entries = _read_model_entries(home / catalog_path, max_bytes=_MAX_CATALOG_BYTES)
    cache_entries = _read_model_entries(home / "models_cache.json")
    if custom_entries is None and cache_entries is None:
        return response

    preserved = tuple(slug for slug in dict.fromkeys((config.model, configured)) if slug is not None)
    options: dict[str, tuple[int | None, CodexModelOption]] = {}
    seen: set[str] = set()
    for item in [*(custom_entries or []), *(cache_entries or [])]:
        if not isinstance(item, dict):
            continue
        slug = _text(item.get("slug")) or _text(item.get("id"))
        if slug is None or slug in seen:
            continue
        seen.add(slug)
        visibility = _text(item.get("visibility")) or "list"
        if visibility == "hide" and slug not in preserved:
            continue
        priority = item.get("priority")
        options[slug] = (
            priority if type(priority) is int else None,
            CodexModelOption(
                slug=slug,
                display_name=_text(item.get("display_name")) or _text(item.get("name")) or slug,
                description=_text(item.get("description")) or "",
                default_reasoning_level=_text(item.get("default_reasoning_level")),
                supported_reasoning_levels=_supported_levels(item.get("supported_reasoning_levels")),
                is_current=slug == config.model,
            ),
        )

    for slug in preserved:
        if slug not in options:
            options[slug] = (None, CodexModelOption(slug=slug, display_name=slug, is_current=slug == config.model))
    response.models = [
        option for _, option in sorted(
            options.values(),
            key=lambda entry: (not entry[1].is_current, entry[0] is None, entry[0] if entry[0] is not None else 0),
        )
    ]
    response.source_available = True
    return response

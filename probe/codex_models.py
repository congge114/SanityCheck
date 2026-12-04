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


@dataclass(frozen=True, slots=True)
class CodexConfig:
    model: str | None = None
    reasoning_effort: str | None = None
    model_provider: str | None = None


def _codex_home() -> Path:
    configured = os.environ.get("CODEX_HOME")
    return Path(configured).expanduser() if configured else Path.home() / ".codex"


def _read_local_file(path: Path) -> str:
    info = path.lstat()
    reparse_point = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink > 1
            or getattr(info, "st_file_attributes", 0) & reparse_point):
        raise OSError("Codex discovery requires a regular local data file")
    return path.read_text(encoding="utf-8")


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip() or None


def read_codex_config(home: Path | None = None) -> CodexConfig | None:
    """Read the three allowlisted top-level Codex configuration fields."""
    try:
        directory = home if home is not None else _codex_home()
        config = tomllib.loads(_read_local_file(directory / "config.toml"))
    except (OSError, ValueError, RuntimeError):
        return None
    return CodexConfig(
        model=_text(config.get("model")),
        reasoning_effort=_text(config.get("model_reasoning_effort")),
        model_provider=_text(config.get("model_provider")),
    )


def _supported_levels(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    levels = (_text(item.get("effort") if isinstance(item, dict) else item) for item in value)
    return list(dict.fromkeys(level for level in levels if level is not None))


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

    try:
        cache = json.loads(_read_local_file(home / "models_cache.json"))
    except (OSError, ValueError, RecursionError):
        return response
    entries = cache.get("models") if isinstance(cache, dict) else None
    if not isinstance(entries, list):
        return response

    preserved = tuple(slug for slug in dict.fromkeys((config.model, configured)) if slug is not None)
    options: dict[str, tuple[int | None, CodexModelOption]] = {}
    for item in entries:
        if not isinstance(item, dict) or (slug := _text(item.get("slug"))) is None or slug in options:
            continue
        visibility = _text(item.get("visibility")) or "list"
        if visibility == "hide" and slug not in preserved:
            continue
        priority = item.get("priority")
        options[slug] = (
            priority if type(priority) is int else None,
            CodexModelOption(
                slug=slug,
                display_name=_text(item.get("display_name")) or slug,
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

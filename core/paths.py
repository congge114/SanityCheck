from __future__ import annotations

import os
import sys
from pathlib import Path

from platformdirs import user_data_dir


def get_bundle_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent.parent


def get_data_dir(override: Path | None = None) -> Path:
    configured = os.environ.get("SANITYCHECK_DATA_DIR")
    if override is None:
        override = Path(configured) if configured else Path(
            user_data_dir("SanityCheck", appauthor=False)
        )
    directory = override.expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def get_db_path() -> Path:
    return get_data_dir() / "sanitycheck.db"


def get_settings_path() -> Path:
    return get_data_dir() / "settings.json"


def get_custom_suites_dir() -> Path:
    directory = get_data_dir() / "custom_suites"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def get_suites_dir() -> Path:
    return get_bundle_dir() / "suites"


def get_builtin_suites_dir() -> Path:
    return get_suites_dir() / "builtin"


def get_static_dir() -> Path:
    return get_bundle_dir() / "static"

from __future__ import annotations

import re

APP_VERSION = "3.5.10"
GITHUB_REPO = "congge114/SanityCheck"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_WEB = f"https://github.com/{GITHUB_REPO}/releases/latest"

_VERSION = re.compile(
    r"[vV]?((0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?)"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)


def normalize_version(raw: str) -> str | None:
    match = _VERSION.fullmatch(raw.strip()) if isinstance(raw, str) else None
    if match is None:
        return None
    if prerelease := match[5]:
        if any(part.isdigit() and len(part) > 1 and part.startswith("0") for part in prerelease.split(".")):
            return None
    return match[1]


def parse_version(raw: str) -> tuple[int, int, int, int, tuple[tuple[int, int | str], ...]] | None:
    normalized = normalize_version(raw)
    if normalized is None:
        return None
    match = _VERSION.fullmatch(normalized)
    assert match is not None
    try:
        prerelease = tuple(
            (0, int(part)) if part.isdigit() else (1, part)
            for part in match[5].split(".")
        ) if match[5] else ()
        return int(match[2]), int(match[3]), int(match[4]), int(not prerelease), prerelease
    except ValueError:
        return None


def is_newer_version(candidate: str, current: str = APP_VERSION) -> bool:
    candidate_version, current_version = parse_version(candidate), parse_version(current)
    return candidate_version is not None and current_version is not None and candidate_version > current_version

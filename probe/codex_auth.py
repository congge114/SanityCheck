from __future__ import annotations

import os
import shutil
import stat
from datetime import UTC, datetime
from pathlib import Path

from core.models import CodexAuthCacheStatus, CodexAuthFileInfo, CodexAuthResetResult
from probe.codex_models import _codex_home

AUTH_CACHE_FILES = ("auth.json", "credentials.json", ".credentials.json", "oauth_token.json")
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & _REPARSE_POINT)


def _require_directory(path: Path, *, create: bool = False) -> os.stat_result:
    # Walk the lexical path so redirects in parent directories are detected too.
    for directory in (*reversed(path.parents), path):
        try:
            info = directory.lstat()
        except FileNotFoundError:
            if not create:
                raise
            try:
                directory.mkdir(mode=0o700)
            except FileExistsError:
                pass
            info = directory.lstat()
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            raise OSError("Authentication cache requires a directory without links")
    return info


def _auth_metadata(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if _is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return None
    return info


def inspect_codex_auth_cache(home: Path | None = None) -> CodexAuthCacheStatus:
    root = Path(os.path.abspath(home if home is not None else _codex_home()))
    status = CodexAuthCacheStatus(codex_home=str(root))
    try:
        _require_directory(root)
    except OSError:
        return status
    status.exists = True
    now = datetime.now(UTC)
    for name in AUTH_CACHE_FILES:
        try:
            info = _auth_metadata(root / name)
        except OSError:
            continue
        if info is not None:
            modified = datetime.fromtimestamp(info.st_mtime, UTC)
            status.auth_files.append(CodexAuthFileInfo(
                name=name, size_bytes=info.st_size, modified_at=modified,
                age_hours=max(0.0, (now - modified).total_seconds() / 3600),
            ))
    if status.auth_files:
        status.has_auth_cache = True
        oldest = min(status.auth_files, key=lambda entry: entry.modified_at)
        status.oldest_auth_at = oldest.modified_at
        status.newest_auth_at = max(entry.modified_at for entry in status.auth_files)
        status.max_age_hours = oldest.age_hours
    return status


def _unchanged(
    current: os.stat_result | None, expected: os.stat_result, *, same_stat_api: bool = True,
) -> bool:
    if (current is None or not stat.S_ISREG(current.st_mode) or _is_link(current)
            or not os.path.samestat(current, expected)
            or (current.st_size, current.st_mtime_ns, current.st_nlink)
            != (expected.st_size, expected.st_mtime_ns, expected.st_nlink)):
        return False
    if os.name != "nt":
        return current.st_ctime_ns == expected.st_ctime_ns
    # Windows Python 3.12 can report different time fields as ctime for path and handle stats.
    if same_stat_api:
        current_birthtime = getattr(current, "st_birthtime_ns", None)
        expected_birthtime = getattr(expected, "st_birthtime_ns", None)
        if current_birthtime is not None and expected_birthtime is not None:
            return current_birthtime == expected_birthtime
    return True


def _copy_auth_file(source: Path, destination: Path, expected: os.stat_result) -> os.stat_result:
    read_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    read_flags |= getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(source, read_flags), "rb") as original:
        opened_before = os.fstat(original.fileno())
        if (not _unchanged(opened_before, expected, same_stat_api=False)
                or not _unchanged(_auth_metadata(source), expected)):
            raise OSError("Authentication cache changed during backup")
        write_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(destination, write_flags, 0o600), "wb") as backup:
            shutil.copyfileobj(original, backup)
            backup.flush()
            os.fsync(backup.fileno())
            copied = os.fstat(backup.fileno())
            if not _unchanged(os.fstat(original.fileno()), opened_before):
                raise OSError("Authentication cache changed during backup")
            if copied.st_size != expected.st_size:
                raise OSError("Authentication backup was incomplete")
    # Compare against directory metadata after closing the backup handle on Windows.
    result = _auth_metadata(destination)
    if result is None or not os.path.samestat(result, copied) or result.st_size != expected.st_size:
        raise OSError("Authentication backup changed after copy")
    return result


def reset_codex_auth_cache(backup_root: Path, home: Path | None = None) -> CodexAuthResetResult:
    root = Path(os.path.abspath(home if home is not None else _codex_home()))
    try:
        home_info = _require_directory(root)
    except FileNotFoundError:
        return CodexAuthResetResult()
    entries = {name: info for name in AUTH_CACHE_FILES if (info := _auth_metadata(root / name)) is not None}
    if not entries:
        return CodexAuthResetResult()

    backup_root = Path(os.path.abspath(backup_root))
    _require_directory(backup_root, create=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    backup_dir = backup_root / f"codex-auth-{timestamp}"
    backup_dir.mkdir(mode=0o700)
    backup_info = _require_directory(backup_dir)
    copies: dict[str, os.stat_result] = {}
    try:
        for name, info in entries.items():
            if not os.path.samestat(_require_directory(root), home_info) or not os.path.samestat(
                _require_directory(backup_dir), backup_info,
            ):
                raise OSError("Authentication directories changed during backup")
            copies[name] = _copy_auth_file(root / name, backup_dir / name, info)
        if any(not _unchanged(_auth_metadata(root / name), info) for name, info in entries.items()):
            raise OSError("Authentication cache changed during backup")
    except OSError:
        if os.path.samestat(_require_directory(backup_dir), backup_info):
            for name in entries:
                (backup_dir / name).unlink(missing_ok=True)
            backup_dir.rmdir()
        raise

    # Keep all verified copies if a removal fails after any source was removed.
    for name, info in entries.items():
        if (not os.path.samestat(_require_directory(root), home_info)
                or not os.path.samestat(_require_directory(backup_dir), backup_info)
                or not _unchanged(_auth_metadata(backup_dir / name), copies[name])
                or not _unchanged(_auth_metadata(root / name), info)):
            raise OSError("Authentication cache changed before removal")
        (root / name).unlink()
    return CodexAuthResetResult(backed_up_files=list(entries), backup_dir=str(backup_dir))

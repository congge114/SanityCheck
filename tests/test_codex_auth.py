from __future__ import annotations

import os
import stat
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from probe import codex_auth
from probe.codex_auth import inspect_codex_auth_cache, reset_codex_auth_cache


def test_inspect_codex_auth_cache_only_uses_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "codex"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    (home / "auth.json").write_text("fake-local-secret", encoding="utf-8")
    (home / ".credentials.json").write_text("fake-current", encoding="utf-8")
    (home / "config.toml").write_text("never scan this", encoding="utf-8")
    now = time.time()
    os.utime(home / "auth.json", (now - 7200, now - 7200))

    def no_open(*args: object, **kwargs: object) -> None:
        pytest.fail("Authentication cache inspection opened a file")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", no_open)
        patch.setattr(os, "open", no_open)
        status = inspect_codex_auth_cache()
    assert status.exists and status.has_auth_cache and status.codex_home == str(home)
    auth, credentials = status.auth_files
    assert (auth.name, auth.size_bytes) == ("auth.json", len("fake-local-secret"))
    assert credentials.name == ".credentials.json"
    assert status.oldest_auth_at == auth.modified_at and status.newest_auth_at == credentials.modified_at
    assert status.max_age_hours == pytest.approx(2, abs=0.01)
    assert "fake-local-secret" not in status.model_dump_json()


def test_missing_auth_home_has_no_backup(tmp_path: Path) -> None:
    home = tmp_path / "missing"
    backup_root = tmp_path / "backups"
    assert not inspect_codex_auth_cache(home).exists
    result = reset_codex_auth_cache(backup_root, home)
    assert result.backup_dir is None and result.backed_up_files == []
    assert not backup_root.exists()


def test_symlinks_are_not_followed_in_auth_home_or_backups(tmp_path: Path) -> None:
    home = tmp_path / "codex"
    home.mkdir()
    external = tmp_path / "outside.json"
    external.write_text("untouched", encoding="utf-8")
    linked_home = tmp_path / "linked-home"
    linked_backup = tmp_path / "linked-backup"
    try:
        (home / "auth.json").symlink_to(external)
        linked_home.symlink_to(home, target_is_directory=True)
        linked_backup.symlink_to(tmp_path, target_is_directory=True)
    except (NotImplementedError, OSError):
        pytest.skip("Creating symlinks is unavailable")
    assert not inspect_codex_auth_cache(linked_home).exists
    assert not inspect_codex_auth_cache(home).has_auth_cache
    assert reset_codex_auth_cache(tmp_path / "backups", home).backed_up_files == []
    assert external.read_text(encoding="utf-8") == "untouched" and (home / "auth.json").is_symlink()
    with pytest.raises(OSError, match="without links"):
        reset_codex_auth_cache(tmp_path / "backups", linked_home)

    (home / "credentials.json").write_text("local", encoding="utf-8")
    with pytest.raises(OSError, match="without links"):
        reset_codex_auth_cache(linked_backup / "backups", home)
    assert (home / "credentials.json").exists()


def test_reparse_point_is_rejected_even_when_marked_as_regular_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "auth.json"
    source.write_text("placeholder", encoding="utf-8")
    lstat = Path.lstat

    def reparse(path: Path) -> os.stat_result:
        if path == source:
            return SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=1, st_file_attributes=0x400)
        return lstat(path)

    monkeypatch.setattr(Path, "lstat", reparse)
    assert not inspect_codex_auth_cache(tmp_path).has_auth_cache
    assert reset_codex_auth_cache(tmp_path / "backups", tmp_path).backed_up_files == []


def test_reset_backs_up_and_removes_only_allowlisted_files(tmp_path: Path) -> None:
    home = tmp_path / "codex"
    home.mkdir()
    auth = {name: f"fake bytes {index}".encode() for index, name in enumerate(codex_auth.AUTH_CACHE_FILES)}
    preserved = {"config.toml": b'key = "value"', "models_cache.json": b"{}", "auth.json.bak": b"ignored"}
    for name, value in (auth | preserved).items():
        (home / name).write_bytes(value)
    backup_root = tmp_path / "data" / "codex_auth_backups"
    result = reset_codex_auth_cache(backup_root, home)
    assert result.backed_up_files == list(auth) and result.relogin_command == "codex login"
    assert result.backup_dir is not None
    backup = Path(result.backup_dir)
    assert backup.parent == backup_root and backup.name.startswith("codex-auth-")
    assert {path.name: path.read_bytes() for path in backup.iterdir()} == auth
    assert {path.name: path.read_bytes() for path in home.iterdir()} == preserved
    if os.name != "nt":
        assert backup.stat().st_mode & 0o777 == 0o700
        assert (backup / "auth.json").stat().st_mode & 0o777 == 0o600


def test_failed_backup_leaves_all_sources_intact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "codex"
    home.mkdir()
    paths = [home / "auth.json", home / "credentials.json"]
    for path in paths:
        path.write_bytes(b"fake source")
    copy = codex_auth._copy_auth_file

    def fail_second(source: Path, destination: Path, expected: os.stat_result) -> os.stat_result:
        if source.name == "credentials.json":
            raise OSError("Synthetic copy failure")
        return copy(source, destination, expected)

    monkeypatch.setattr(codex_auth, "_copy_auth_file", fail_second)
    backup_root = tmp_path / "backups"
    with pytest.raises(OSError, match="Synthetic copy failure"):
        reset_codex_auth_cache(backup_root, home)
    assert not list(backup_root.iterdir())
    assert all(path.read_bytes() == b"fake source" for path in paths)

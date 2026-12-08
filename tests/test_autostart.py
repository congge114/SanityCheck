from __future__ import annotations

from pathlib import Path
import plistlib
import warnings
from unittest.mock import AsyncMock

import pytest

with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message=r"Using `httpx` with `starlette.testclient` is deprecated;.*")
    from fastapi.testclient import TestClient

from app import create_app
from core.autostart import APP_NAME, MACOS_LABEL, WINDOWS_RUN_SUBKEY, AutoStartError, AutoStartManager


class _FakeWinRegKey:
    def __enter__(self) -> _FakeWinRegKey:
        return self

    def __exit__(self, *_: object) -> None:
        return None


def _make_fake_winreg(store: dict[str, str]):
    class _FakeWinReg:
        HKEY_CURRENT_USER = 1
        KEY_QUERY_VALUE = 1
        KEY_SET_VALUE = 2
        REG_SZ = 1
        last_subkey: str | None = None

        @classmethod
        def OpenKey(cls, root: int, subkey: str, reserved: int = 0, access: int = 0) -> _FakeWinRegKey:
            assert root == cls.HKEY_CURRENT_USER
            cls.last_subkey = subkey
            return _FakeWinRegKey()

        @classmethod
        def CreateKeyEx(cls, root: int, subkey: str, reserved: int = 0, access: int = 0) -> _FakeWinRegKey:
            assert root == cls.HKEY_CURRENT_USER
            cls.last_subkey = subkey
            return _FakeWinRegKey()

        @classmethod
        def QueryValueEx(cls, key: _FakeWinRegKey, name: str) -> tuple[str, int]:
            if name not in store:
                raise FileNotFoundError(name)
            return store[name], cls.REG_SZ

        @classmethod
        def SetValueEx(cls, key: _FakeWinRegKey, name: str, reserved: int, reg_type: int, value: str) -> None:
            assert reg_type == cls.REG_SZ
            store[name] = value

        @classmethod
        def DeleteValue(cls, key: _FakeWinRegKey, name: str) -> None:
            if name not in store:
                raise FileNotFoundError(name)
            del store[name]

    return _FakeWinReg


def test_macos_frozen_app_plist_lifecycle(tmp_path: Path) -> None:
    app_bundle = tmp_path / "Applications" / "SanityCheck.app"
    binary = app_bundle / "Contents" / "MacOS" / "SanityCheck"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    plist_path = tmp_path / "LaunchAgents" / f"{MACOS_LABEL}.plist"

    manager = AutoStartManager(system="Darwin", executable=binary, frozen=True, plist_path=plist_path)
    initial = manager.status()
    assert initial.supported is True
    assert initial.enabled is False
    assert initial.command == ("/usr/bin/open", "-a", str(app_bundle))

    enabled = manager.set_enabled(True)
    assert enabled.enabled is True
    assert plist_path.is_file()
    parsed = plistlib.loads(plist_path.read_bytes())
    assert parsed["Label"] == MACOS_LABEL
    assert parsed["ProgramArguments"] == ["/usr/bin/open", "-a", str(app_bundle)]
    assert parsed["RunAtLoad"] is True
    assert parsed["ProcessType"] == "Interactive"
    assert "WorkingDirectory" not in parsed

    disabled = manager.set_enabled(False)
    assert disabled.enabled is False
    assert not plist_path.exists()
    # Idempotent disable when plist is already absent.
    assert manager.set_enabled(False).enabled is False


def test_macos_apptranslocation_rejected_and_source_mode_supported(tmp_path: Path) -> None:
    translocated = tmp_path / "AppTranslocation" / "ABC" / "SanityCheck.app" / "Contents" / "MacOS" / "SanityCheck"
    translocated.parent.mkdir(parents=True)
    translocated.write_text("", encoding="utf-8")
    plist_path = tmp_path / "LaunchAgents" / f"{MACOS_LABEL}.plist"

    blocked = AutoStartManager(system="Darwin", executable=translocated, frozen=True, plist_path=plist_path)
    state = blocked.status()
    assert state.supported is False
    assert "应用程序" in (state.reason or "")
    with pytest.raises(AutoStartError):
        blocked.set_enabled(True)

    main_py = tmp_path / "repo" / "main.py"
    main_py.parent.mkdir(parents=True)
    main_py.write_text("print('ok')\n", encoding="utf-8")
    py_bin = tmp_path / "python3"
    source_mgr = AutoStartManager(
        system="Darwin", executable=py_bin, frozen=False, main_script=main_py, plist_path=plist_path,
    )
    assert source_mgr.set_enabled(True).enabled is True
    parsed = plistlib.loads(plist_path.read_bytes())
    assert parsed["ProgramArguments"] == [str(py_bin), str(main_py)]
    assert parsed["WorkingDirectory"] == str(main_py.parent)


def test_windows_registry_frozen_and_source_lifecycle(tmp_path: Path) -> None:
    store: dict[str, str] = {}
    winreg = _make_fake_winreg(store)
    exe = tmp_path / "My Apps" / "SanityCheck.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")

    manager = AutoStartManager(system="Windows", executable=exe, frozen=True, winreg_module=winreg)
    assert manager.status().supported is True
    assert manager.status().enabled is False

    assert manager.set_enabled(True).enabled is True
    assert winreg.last_subkey == WINDOWS_RUN_SUBKEY
    assert store[APP_NAME] == f'"{exe}"'

    assert manager.set_enabled(False).enabled is False
    assert APP_NAME not in store
    # Idempotent disable when value is already absent.
    assert manager.set_enabled(False).enabled is False

    # Source mode prefers sibling pythonw.exe when available.
    py_dir = tmp_path / "py"
    py_dir.mkdir()
    py_exe = py_dir / "python.exe"
    pyw_exe = py_dir / "pythonw.exe"
    py_exe.write_bytes(b"")
    pyw_exe.write_bytes(b"")
    main_py = tmp_path / "main.py"
    main_py.write_text("", encoding="utf-8")

    src_mgr = AutoStartManager(
        system="Windows", executable=py_exe, frozen=False, main_script=main_py, winreg_module=winreg,
    )
    assert src_mgr.set_enabled(True).enabled is True
    assert str(pyw_exe) in store[APP_NAME] and str(main_py) in store[APP_NAME]


def test_sync_if_enabled_updates_existing_without_reenabling(tmp_path: Path) -> None:
    plist_path = tmp_path / "LaunchAgents" / f"{MACOS_LABEL}.plist"
    app_v1 = tmp_path / "v1" / "SanityCheck.app" / "Contents" / "MacOS" / "SanityCheck"
    app_v2 = tmp_path / "v2" / "SanityCheck.app" / "Contents" / "MacOS" / "SanityCheck"
    for binary in (app_v1, app_v2):
        binary.parent.mkdir(parents=True)
        binary.write_text("", encoding="utf-8")

    v1 = AutoStartManager(system="Darwin", executable=app_v1, frozen=True, plist_path=plist_path)
    v2 = AutoStartManager(system="Darwin", executable=app_v2, frozen=True, plist_path=plist_path)

    # Not enabled in OS: sync_if_enabled must NOT recreate plist even if config had True.
    v2.sync_if_enabled(True)
    assert not plist_path.exists()

    # Enabled at v1, then upgraded/moved to v2: sync_if_enabled refreshes command path.
    v1.set_enabled(True)
    v2.sync_if_enabled(True)
    parsed = plistlib.loads(plist_path.read_bytes())
    assert parsed["ProgramArguments"] == ["/usr/bin/open", "-a", str(app_v2.parents[2])]


def test_unsupported_platform_reports_cleanly(tmp_path: Path) -> None:
    manager = AutoStartManager(system="Linux", executable="/usr/bin/python3", frozen=False)
    state = manager.status()
    assert state.supported is False
    assert state.enabled is False
    assert state.reason
    with pytest.raises(AutoStartError):
        manager.set_enabled(True)


def test_config_api_autostart_sync_and_error_rollback(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as client:
        services = client.app.state.services
        plist_path = tmp_path / "LaunchAgents" / f"{MACOS_LABEL}.plist"
        main_py = tmp_path / "main.py"
        main_py.write_text("", encoding="utf-8")
        services.autostart = AutoStartManager(
            system="Darwin", executable="/usr/bin/python3", frozen=False, main_script=main_py, plist_path=plist_path,
        )
        invalidate = AsyncMock()
        services.invalidate_health_cache = invalidate

        initial = client.get("/api/config").json()
        assert initial["launch_at_login"] is False
        assert initial["launch_at_login_supported"] is True

        enabled = client.put("/api/config", json={"launch_at_login": True})
        assert enabled.status_code == 200
        assert enabled.json()["launch_at_login"] is True
        assert plist_path.is_file()
        invalidate.assert_not_awaited()

        # External OS removal is reflected by GET /api/config.
        plist_path.unlink()
        assert client.get("/api/config").json()["launch_at_login"] is False

        # Failure on unsupported OS returns 400 and does not save launch_at_login=True.
        services.autostart = AutoStartManager(system="Linux", executable="/usr/bin/python3", frozen=False)
        failed = client.put("/api/config", json={"launch_at_login": True})
        assert failed.status_code == 400
        assert services.config.load().launch_at_login is True  # Previous saved value unchanged; let's verify rollback:

        # Explicitly disable first, then verify failed enable keeps persisted value False.
        assert client.put("/api/config", json={"launch_at_login": False}).status_code == 200
        assert services.config.load().launch_at_login is False
        assert client.put("/api/config", json={"launch_at_login": True}).status_code == 400
        assert services.config.load().launch_at_login is False

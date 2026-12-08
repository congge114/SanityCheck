from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import platform
import plistlib
import subprocess
import sys
from tempfile import NamedTemporaryFile
from typing import Any

from core.paths import get_bundle_dir

APP_NAME = "SanityCheck"
MACOS_LABEL = "com.sanitycheck.app"
WINDOWS_RUN_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


class AutoStartError(RuntimeError):
    """Raised when configuring OS login autostart fails or is unsupported."""


@dataclass(frozen=True, slots=True)
class AutoStartStatus:
    supported: bool
    enabled: bool
    reason: str | None = None
    command: tuple[str, ...] = ()


def _find_macos_app_bundle(executable_path: Path) -> Path | None:
    for parent in executable_path.parents:
        macos_dir = parent / "Contents" / "MacOS"
        if parent.suffix.lower() == ".app" and executable_path.is_relative_to(macos_dir) and macos_dir.is_dir():
            return parent
    return None


def _load_winreg() -> Any:
    import winreg

    return winreg


def _default_launch_agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{MACOS_LABEL}.plist"


class AutoStartManager:
    def __init__(
        self,
        *,
        system: str | None = None,
        executable: str | Path | None = None,
        frozen: bool | None = None,
        main_script: str | Path | None = None,
        plist_path: str | Path | None = None,
        winreg_module: Any = None,
    ) -> None:
        self._system = system
        self._executable = Path(executable) if executable is not None else None
        self._frozen = frozen
        self._main_script = Path(main_script) if main_script is not None else None
        self._plist_path = Path(plist_path) if plist_path is not None else None
        self._winreg_module = winreg_module

    def _os_name(self) -> str:
        raw = (self._system or platform.system()).lower()
        if raw in {"win32", "windows"}:
            return "windows"
        if raw == "darwin":
            return "macos"
        return raw

    def _is_frozen(self) -> bool:
        return bool(getattr(sys, "frozen", False)) if self._frozen is None else self._frozen

    def _executable_path(self) -> Path:
        return (self._executable or Path(sys.executable)).absolute()

    def _main_script_path(self) -> Path:
        if self._main_script is not None:
            return self._main_script.absolute()
        return (get_bundle_dir() / "main.py").absolute()

    def _launch_agent_path(self) -> Path:
        if self._plist_path is not None:
            return self._plist_path
        return _default_launch_agent_path()

    def _winreg(self) -> Any:
        return self._winreg_module if self._winreg_module is not None else _load_winreg()

    def _resolve_launch_spec(self) -> tuple[bool, tuple[str, ...], Path | None, str | None]:
        os_name = self._os_name()
        executable_path = self._executable_path()
        frozen = self._is_frozen()

        if os_name == "macos":
            if frozen:
                if "AppTranslocation" in executable_path.parts:
                    return False, (), None, "请先将 SanityCheck.app 拖入「应用程序」后再开启开机自启"
                bundle = _find_macos_app_bundle(executable_path)
                if bundle is not None:
                    return True, ("/usr/bin/open", "-a", str(bundle)), None, None
                return True, (str(executable_path),), None, None
            main_py = self._main_script_path()
            if not main_py.is_file():
                return False, (), None, "未找到启动入口 main.py"
            return True, (str(executable_path), str(main_py)), main_py.parent, None

        if os_name == "windows":
            if frozen:
                return True, (str(executable_path),), executable_path.parent, None
            main_py = self._main_script_path()
            if not main_py.is_file():
                return False, (), None, "未找到启动入口 main.py"
            pythonw = executable_path.with_name("pythonw.exe")
            launcher = pythonw if pythonw.is_file() else executable_path
            return True, (str(launcher), str(main_py)), main_py.parent, None

        return False, (), None, "当前系统暂不支持开机自启"

    def is_enabled(self) -> bool:
        os_name = self._os_name()
        if os_name == "macos":
            return self._launch_agent_path().is_file()
        if os_name == "windows":
            try:
                winreg = self._winreg()
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_SUBKEY, 0, winreg.KEY_QUERY_VALUE) as key:
                    value, _ = winreg.QueryValueEx(key, APP_NAME)
                return bool(str(value).strip())
            except FileNotFoundError:
                return False
            except OSError:
                return False
        return False

    def status(self) -> AutoStartStatus:
        supported, command, _, reason = self._resolve_launch_spec()
        enabled = self.is_enabled() if supported else False
        return AutoStartStatus(supported=supported, enabled=enabled, reason=reason, command=command)

    def _write_macos_plist(self, command: tuple[str, ...], workdir: Path | None) -> None:
        plist_path = self._launch_agent_path()
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "Label": MACOS_LABEL,
            "ProgramArguments": list(command),
            "RunAtLoad": True,
            "ProcessType": "Interactive",
        }
        if workdir is not None:
            payload["WorkingDirectory"] = str(workdir)
        raw = plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=True)
        temporary_path: Path | None = None
        try:
            with NamedTemporaryFile(mode="wb", dir=plist_path.parent, delete=False) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(raw)
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_path, plist_path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def _set_windows_run_entry(self, command: tuple[str, ...]) -> None:
        winreg = self._winreg()
        formatted = subprocess.list2cmdline(list(command))
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_SUBKEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, formatted)

    def _clear_windows_run_entry(self) -> None:
        winreg = self._winreg()
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_SUBKEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, APP_NAME)
        except FileNotFoundError:
            pass

    def set_enabled(self, enabled: bool) -> AutoStartStatus:
        os_name = self._os_name()
        if not enabled:
            try:
                if os_name == "macos":
                    self._launch_agent_path().unlink(missing_ok=True)
                elif os_name == "windows":
                    self._clear_windows_run_entry()
            except OSError as exc:
                raise AutoStartError(f"无法取消开机自启：{exc}") from exc
            return self.status()

        supported, command, workdir, reason = self._resolve_launch_spec()
        if not supported or not command:
            raise AutoStartError(reason or "当前环境不支持开机自启")
        try:
            if os_name == "macos":
                self._write_macos_plist(command, workdir)
            elif os_name == "windows":
                self._set_windows_run_entry(command)
            else:
                raise AutoStartError("当前系统暂不支持开机自启")
        except AutoStartError:
            raise
        except OSError as exc:
            raise AutoStartError(f"无法写入开机自启项：{exc}") from exc
        return self.status()

    def sync_if_enabled(self, configured_enabled: bool) -> None:
        if not configured_enabled:
            return
        state = self.status()
        if state.supported and state.enabled:
            self.set_enabled(True)

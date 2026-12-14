from __future__ import annotations

import asyncio
import os
import signal
import sys
from pathlib import Path

import pytest

from core import paths, platform, proxy_detect
from core.config import AppSettings, ConfigManager
from core.models import RoutingMode
from core.proxy_detect import (
    ProxyDetector, normalize_proxy_url, parse_scutil_proxy_output, parse_windows_proxy_settings,
)


def test_parse_scutil_proxy_output() -> None:
    output = """
<dictionary> {
  ExceptionsList : <array> {
    0 : *.local
    1 : 169.254/16
  }
  HTTPEnable : 1
  HTTPPort : 7890
  HTTPProxy : 127.0.0.1
  HTTPSEnable : 0
  HTTPSPort : 7890
  HTTPSProxy : 127.0.0.1
  SOCKSEnable : 1
  SOCKSPort : 7891
  SOCKSProxy : ::1
}
"""
    assert parse_scutil_proxy_output(output) == {
        "http": "http://127.0.0.1:7890",
        "socks": "socks5h://[::1]:7891",
        "exceptions": ["*.local", "169.254/16"],
    }


def test_parse_windows_single_proxy() -> None:
    assert parse_windows_proxy_settings(1, "127.0.0.1:7890", " <local>; *.test;;") == {
        "http": "http://127.0.0.1:7890",
        "https": "http://127.0.0.1:7890",
        "exceptions": ["<local>", "*.test"],
    }


def test_parse_windows_per_protocol_proxy() -> None:
    server = "http=127.0.0.1:7890;https=127.0.0.1:7890;socks=127.0.0.1:7891;ftp=ignored"
    assert parse_windows_proxy_settings(1, server) == {
        "http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890",
        "socks": "socks5h://127.0.0.1:7891", "exceptions": [],
    }
    assert parse_windows_proxy_settings(0, server) == {"exceptions": []}


@pytest.mark.parametrize(("value", "expected"), [
    ("  127.0.0.1:7890  ", "http://127.0.0.1:7890"),
    ("socks5://user:pass@[::1]:7891", "socks5h://user:pass@[::1]:7891"),
    ("socks5h://localhost:7891", "socks5h://localhost:7891"),
    ("https://localhost:7890", "https://localhost:7890"),
    (" ", ""),
])
def test_normalize_proxy_url(value: str, expected: str) -> None:
    assert normalize_proxy_url(value) == expected


@pytest.mark.parametrize(("windows", "name", "prefix"), [
    (True, "codex.CMD", ["cmd.exe", "/d", "/s", "/c"]),
    (True, "codex.exe", []),
    (False, "codex", []),
])
def test_build_subprocess_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, windows: bool, name: str, prefix: list[str]
) -> None:
    monkeypatch.setattr(platform, "is_windows", lambda: windows)
    binary = tmp_path / "path with spaces" / name
    args = ["exec", "hello world"]
    assert platform.build_subprocess_command(binary, args) == [*prefix, str(binary), *args]


@pytest.mark.asyncio
@pytest.mark.parametrize("ignore_sigterm", [False] if sys.platform == "win32" else [False, True])
async def test_terminate_process_tree(ignore_sigterm: bool) -> None:
    script = "import time; time.sleep(30)"
    if ignore_sigterm:
        script = (
            "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "print('ready', flush=True); time.sleep(30)"
        )
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", script,
        stdout=asyncio.subprocess.PIPE if ignore_sigterm else asyncio.subprocess.DEVNULL,
        **platform.get_subprocess_creation_kwargs(),
    )
    try:
        if ignore_sigterm:
            assert proc.stdout is not None
            assert await asyncio.wait_for(proc.stdout.readline(), timeout=2) == b"ready\n"
        async with asyncio.timeout(2):
            await platform.terminate_process_tree(proc, grace_sec=0.3)
            exit_code = await proc.wait()
        if ignore_sigterm:
            assert exit_code == -signal.SIGKILL
        else:
            assert exit_code != 0
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


def test_data_paths(tmp_data_dir: Path, tmp_path: Path) -> None:
    assert paths.get_data_dir() == tmp_data_dir
    assert tmp_data_dir.is_dir()
    assert paths.get_db_path() == tmp_data_dir / "sanitycheck.db"
    assert paths.get_settings_path() == tmp_data_dir / "settings.json"
    custom = paths.get_custom_suites_dir()
    assert custom == tmp_data_dir / "custom_suites" and custom.is_dir()
    override = tmp_path / "explicit" / "nested"
    assert paths.get_data_dir(override) == override and override.is_dir()


def test_default_data_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("SANITYCHECK_DATA_DIR", raising=False)

    def user_data_dir(appname: str, *, appauthor: bool) -> str:
        assert (appname, appauthor) == ("SanityCheck", False)
        return str(tmp_path / "default")

    monkeypatch.setattr(paths, "user_data_dir", user_data_dir)
    assert paths.get_data_dir() == tmp_path / "default"
    assert (tmp_path / "default").is_dir()


def test_bundle_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert paths.get_bundle_dir() == Path(__file__).resolve().parents[1]
    monkeypatch.setattr(sys, "frozen", True)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert paths.get_bundle_dir() == tmp_path
    assert paths.get_suites_dir() == tmp_path / "suites"
    assert paths.get_builtin_suites_dir() == tmp_path / "suites" / "builtin"
    assert paths.get_static_dir() == tmp_path / "static"
    assert not paths.get_static_dir().exists()


def test_augmented_macos_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(platform, "is_macos", lambda: True)
    monkeypatch.setattr(platform, "is_windows", lambda: False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path_file = tmp_path / "paths"
    path_dir = tmp_path / "paths.d"
    path_dir.mkdir()
    system_bin, package_bin = tmp_path / "system tools", tmp_path / "package-bin"
    for directory in (system_bin, package_bin):
        directory.mkdir()
    path_file.write_text(f"  {system_bin}  \nrelative\n# comment\n{tmp_path / 'missing'}\n", encoding="utf-8")
    (path_dir / "20-local").write_text(f"{package_bin}\n{system_bin}\n", encoding="utf-8")
    (path_dir / "10-invalid").write_bytes(b"\xff")
    monkeypatch.setattr(platform, "_MACOS_PATHS_FILE", path_file)
    monkeypatch.setattr(platform, "_MACOS_PATHS_DIR", path_dir)
    bins = [tmp_path / ".nvm" / "versions" / "node" / version / "bin"
            for version in ["v9.0.0", "v20.2.0", "v20.10.0"]]
    for node_bin in bins:
        node_bin.mkdir(parents=True)
    chatgpt_bin = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin")
    codex_bin = Path("/Applications/Codex.app/Contents/Resources/codex-cli/bin")
    path = os.pathsep.join(map(str, (Path("/usr/local/bin"), Path("/opt/custom"), chatgpt_bin)))
    env = platform.build_augmented_env({"PATH": path, "PYTHONUTF8": "0"})
    entries = env["PATH"].split(os.pathsep)
    assert entries.count(str(Path("/usr/local/bin"))) == 1
    assert entries.count(str(chatgpt_bin)) == 1
    assert str(codex_bin) in entries
    assert entries.count(str(system_bin)) == 1 and entries.index(str(system_bin)) < entries.index(str(package_bin))
    assert str(tmp_path / "missing") not in entries and "relative" not in entries
    assert str(tmp_path / ".claude/local") in entries and str(tmp_path / "Library/pnpm") in entries
    assert str(tmp_path / ".dsh/dsh-runtimes/dsh-primary-runtime/dependencies/node/bin") in entries
    assert str(tmp_path / ".mise/shims") in entries
    assert str(Path("/Applications/Antigravity.app/Contents/Resources/bin")) in entries
    assert str(Path("/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin")) in entries
    assert entries[-3:] == list(map(str, reversed(bins)))
    assert env["PYTHONUTF8"] == "1"


def test_augmented_windows_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(platform, "is_macos", lambda: False)
    monkeypatch.setattr(platform, "is_windows", lambda: True)
    app_data = tmp_path / "AppData" / "Roaming"
    local = tmp_path / "AppData" / "Local"
    npm = str(app_data / "npm")
    monkeypatch.delenv("ProgramFiles", raising=False)
    nvm = tmp_path / "nvm-node"
    programs = tmp_path / "Program Files"
    env = platform.build_augmented_env({
        "Path": npm.upper(), "AppData": str(app_data),
        "LocalAppData": str(local), "UserProfile": str(tmp_path),
        "NVM_SYMLINK": str(nvm), "ProgramFiles": str(programs),
    })
    assert env["PATH"].split(";") == [
        npm.upper(), str(local / "Volta" / "bin"), str(tmp_path / ".local" / "bin"),
        str(tmp_path / ".claude/local"),
        str(local / "agy/bin"),
        str(local / "Programs/Antigravity/bin"), str(local / "Programs/Antigravity"), str(local / "Antigravity/bin"),
        str(local / "Programs/DeepSeek Harness/resources/runtime/cli/bin"),
        str(local / "pnpm"), str(app_data / "pnpm"),
        str(tmp_path / ".dsh/dsh-runtimes/dsh-primary-runtime/dependencies/node"),
        str(tmp_path / ".dsh/dsh-runtimes/dsh-primary-runtime/dependencies/pnpm"),
        str(tmp_path / ".bun/bin"), str(tmp_path / ".cargo/bin"),
        str(tmp_path / "scoop/shims"), str(local / "Microsoft/WinGet/Links"), str(nvm),
        str(programs / "nodejs"), str(local / "Programs/nodejs"),
    ]
    assert env["PYTHONUTF8"] == "1"


def _fake_binary(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    path.chmod(0o700)
    return path.resolve()


def test_cli_override_accepts_quotes_directories_and_macos_bundles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform, "is_windows", lambda: False)
    monkeypatch.setattr(platform, "is_macos", lambda: True)
    directory = tmp_path / "My CLI"
    standalone = _fake_binary(directory / "codex")
    assert platform.find_codex_binary(f'  "{standalone}"  ') == standalone
    assert platform.find_codex_binary(f"'{directory}'") == standalone
    assert platform.find_codex_binary(standalone.as_posix().replace(" ", "\\ ")) == standalone

    chatgpt = tmp_path / "ChatGPT.app"
    bundled = _fake_binary(chatgpt / "Contents/Resources/codex-cli/bin/codex")
    desktop = _fake_binary(chatgpt / "Contents/MacOS/ChatGPT")
    assert platform.find_codex_binary(str(chatgpt)) == bundled
    assert platform.find_codex_binary(f'"{desktop}"') == bundled
    gemini = tmp_path / "Gemini.app"
    agy = _fake_binary(gemini / "Contents/Helpers/agy")
    assert platform.find_cli_binary(("gemini", "agy"), str(gemini)) == agy
    dsh_app = tmp_path / "DeepSeek Harness.app"
    dsh = _fake_binary(dsh_app / "Contents/Resources/runtime/cli/bin/dsh")
    assert platform.find_cli_binary(("dsh", "deepseek-harness"), str(dsh_app)) == dsh


def test_antigravity_app_uses_companion_and_explicit_missing_file_does_not_fall_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform, "is_windows", lambda: False)
    monkeypatch.setattr(platform, "is_macos", lambda: True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    agy = _fake_binary(tmp_path / ".local/bin/agy")
    bundle = tmp_path / "Antigravity.app"
    desktop = _fake_binary(bundle / "Contents/MacOS/Antigravity")
    assert platform.find_cli_binary(("gemini", "agy"), str(bundle)) == agy
    assert platform.find_cli_binary(("gemini", "agy"), str(desktop)) == agy
    monkeypatch.setattr(platform, "build_augmented_env", lambda: {"PATH": str(agy.parent)})
    assert platform.find_cli_binary(("gemini", "agy"), str(tmp_path / "missing-command")) is None


def test_windows_cli_directory_suffixes_and_antigravity_desktop_mapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform, "is_windows", lambda: True)
    monkeypatch.setattr(platform, "is_macos", lambda: False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cli = _fake_binary(tmp_path / "npm/codex.cmd")
    assert platform.find_codex_binary(f'"{cli.parent}"') == cli
    desktop = _fake_binary(tmp_path / "desktop/Antigravity.exe")
    local_app = tmp_path / "AppData/Local"
    default_agy = _fake_binary(local_app / "agy/bin/agy.exe")
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("PATH", "")
    assert platform.find_cli_binary(("gemini", "agy")) == default_agy
    assert platform.find_cli_binary(("gemini", "agy"), f'"{desktop}"') == default_agy
    agy = _fake_binary(tmp_path / ".local/bin/agy.exe")
    assert platform.find_cli_binary(("gemini", "agy"), f'"{desktop}"') == agy
    bundled = _fake_binary(desktop.parent / "bin" / "agy.bat")
    assert platform.find_cli_binary(("gemini", "agy"), str(desktop)) == bundled


def test_proxy_detection_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(proxy_detect, "is_macos", lambda: True)
    monkeypatch.setattr(proxy_detect, "is_windows", lambda: False)
    monkeypatch.setattr(proxy_detect, "_run_command", lambda *args: "interface: utun8\n")
    detector = ProxyDetector()
    assert detector.detect().routing_mode is RoutingMode.TUN_TRANSPARENT
    monkeypatch.setenv("https_proxy", "socks5://localhost:7891")
    assert detector.detect().routing_mode is RoutingMode.ENV_PROXY
    assert detector.detect().proxy_url == "socks5h://localhost:7891"
    assert detector.detect("localhost:7890").routing_mode is RoutingMode.MANUAL_PROXY


def test_config_atomic_update(tmp_data_dir: Path) -> None:
    manager = ConfigManager()
    assert manager.load() == AppSettings()
    assert manager.update({"codex_model": "测试"}).codex_model == "测试"
    saved = manager.update({"sniffer_port": 18922})
    assert saved.codex_model == "测试"
    with pytest.raises(ValueError):
        manager.update({"sniffer_port": 0})
    assert manager.load() == saved
    assert sorted(tmp_data_dir.iterdir()) == sorted([manager.path, manager._lock_path])

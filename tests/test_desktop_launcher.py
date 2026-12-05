from __future__ import annotations

import asyncio
import shutil
import sys
import threading
from base64 import b64encode
from hashlib import sha384
from pathlib import Path
from socket import socket
from types import ModuleType
from unittest.mock import Mock

import pytest

import main as launcher
from scripts import build_app


@pytest.mark.parametrize(("argv", "mode", "explicit"), [
    ([], "desktop", False), (["--desktop"], "desktop", True), (["--browser"], "browser", False),
    (["--no-browser"], "no-browser", False),
])
def test_launch_modes(argv: list[str], mode: str, explicit: bool) -> None:
    args = launcher._parse_args(argv)
    assert (args.mode, args.explicit_desktop, args.host, args.port) == (mode, explicit, "127.0.0.1", 18920)


@pytest.mark.parametrize("argv", [["--desktop", "--browser"], ["--no-browser", "--browser"],
                                  ["--port", "-1"], ["--port", "65536"], ["--port", "bad"]])
def test_invalid_launch_args(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as error:
        launcher._parse_args(argv)
    assert error.value.code == 2


@pytest.mark.parametrize("port", [0, 65535])
def test_port_boundaries(port: int) -> None:
    assert launcher._parse_args(["--port", str(port)]).port == port


class _ServerStub:
    started = False
    should_exit = False

    def __init__(self) -> None:
        self.thread: threading.Thread | None = None
        self.shutdown = threading.Event()

    def install_signal_handlers(self) -> None:
        raise AssertionError("background server must skip signal registration")

    async def serve(self, *, sockets: list[socket]) -> None:
        self.thread = threading.current_thread()
        self.install_signal_handlers()
        assert sockets[0].getsockname()[1] > 0
        self.started = True
        while not self.should_exit:
            await asyncio.sleep(0.01)
        self.shutdown.set()


@pytest.mark.parametrize(("windows", "gui"), [(False, "cocoa"), (True, "edgechromium")])
def test_desktop_window_starts_on_main_thread_and_joins_server(
    monkeypatch: pytest.MonkeyPatch, windows: bool, gui: str,
) -> None:
    server = _ServerStub()
    create_server = Mock(return_value=server)
    policy_threads: list[threading.Thread] = []
    policy = Mock(side_effect=lambda: policy_threads.append(threading.current_thread()))
    monkeypatch.setattr(launcher, "_create_server", create_server)
    monkeypatch.setattr(launcher, "_set_windows_loop_policy", policy)
    monkeypatch.setattr(launcher, "is_windows", lambda: windows)
    monkeypatch.setattr(launcher, "is_macos", lambda: not windows)

    webview = ModuleType("webview")
    webview.settings = {}

    def assert_ready(*args, **kwargs) -> None:
        assert threading.current_thread() is threading.main_thread()
        assert server.thread is not None and server.thread is not threading.current_thread()
        assert server.thread.is_alive() and server.started and not server.should_exit

    webview.create_window = Mock(side_effect=assert_ready)
    webview.start = Mock(side_effect=assert_ready)
    monkeypatch.setattr(launcher, "_load_webview", lambda: webview)
    launcher.main(["--desktop", "--port", "0"])

    host, port = create_server.call_args.args
    assert host == "127.0.0.1" and port > 0
    webview.create_window.assert_called_once_with(
        "SanityCheck", f"http://127.0.0.1:{port}", width=1380, height=880, min_size=(1024, 680),
    )
    webview.start.assert_called_once_with(gui=gui)
    policy.assert_called_once_with()
    assert policy_threads == [server.thread]
    assert webview.settings["ALLOW_DOWNLOADS"]
    assert server.should_exit and server.shutdown.is_set()
    assert server.thread is not None and not server.thread.is_alive()
    assert launcher._server_url("::1", port) == f"http://[::1]:{port}"


def test_startup_failure_surfaces_without_opening_a_window(monkeypatch: pytest.MonkeyPatch) -> None:
    error = SystemExit(3)  # Some Uvicorn versions exit this way on a failed lifespan.

    class FailingServer(_ServerStub):
        async def serve(self, **kwargs) -> None:
            raise error

    server = FailingServer()
    monkeypatch.setattr(launcher, "_create_server", lambda host, port: server)
    webview = Mock()
    with launcher._bind_listener("127.0.0.1", 0) as listener:
        with pytest.raises(RuntimeError, match="before it was ready") as raised:
            launcher._serve_desktop(listener, "127.0.0.1", webview)
    assert raised.value.__cause__ is error
    assert server.should_exit
    webview.create_window.assert_not_called()


@pytest.mark.parametrize("stream", ["stdout", "stderr", "both"])
def test_no_console_does_not_configure_uvicorn_logging(
    monkeypatch: pytest.MonkeyPatch, stream: str,
) -> None:
    monkeypatch.setattr(launcher, "create_app", lambda: object())
    with monkeypatch.context() as context:
        if stream in {"stdout", "both"}:
            context.setattr(sys, "stdout", None)
        if stream in {"stderr", "both"}:
            context.setattr(sys, "stderr", None)
        server = launcher._create_server("127.0.0.1", 18920)
    assert server.config.log_config is None


@pytest.mark.parametrize(("argv", "opens_browser"), [([], True), (["--browser"], True), (["--no-browser"], False)])
def test_service_modes_work_without_pywebview(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], argv: list[str], opens_browser: bool,
) -> None:
    missing = Mock(side_effect=ImportError("webview"))
    monkeypatch.setattr(launcher, "_load_webview", missing)

    async def serve(listener, host: str, open_browser: bool) -> None:
        assert host == "127.0.0.1" and listener.getsockname()[1] > 0
        assert open_browser is opens_browser

    monkeypatch.setattr(launcher, "_serve", serve)
    launcher.main([*argv, "--port", "0"])
    if argv:
        missing.assert_not_called()
        assert not capsys.readouterr().err
    else:
        missing.assert_called_once_with()
        assert "Opening the default browser" in capsys.readouterr().err


def test_explicit_desktop_without_pywebview_exits_before_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launcher, "_load_webview", Mock(side_effect=ImportError("webview")))
    bind = Mock()
    monkeypatch.setattr(launcher, "_bind_listener", bind)
    with pytest.raises(SystemExit, match="pip install.*pywebview") as error:
        launcher.main(["--desktop"])
    assert error.value.code != 0
    bind.assert_not_called()


def test_dashboard_uses_pinned_local_scripts() -> None:
    html = (build_app.ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert build_app._offline_scripts(html)
    for filename, (_, integrity) in build_app.VENDOR.items():
        asset = build_app.ROOT / "static" / "vendor" / filename
        content = asset.read_bytes()
        assert content and "sha384-" + b64encode(sha384(content).digest()).decode("ascii") == integrity
        assert f'<script defer src="/static/vendor/{filename}"' in html
        assert f'integrity="{integrity}"' in html
    assert "cdn.jsdelivr.net" not in html and "请检查网络连接" not in html


def test_build_check_returns_success_without_invoking_pyinstaller(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(build_app.importlib.util, "find_spec", Mock(return_value=object()))
    run = Mock()
    monkeypatch.setattr(build_app.subprocess, "run", run)
    assert build_app.main(["--check"]) == 0
    output = capsys.readouterr().out
    assert "PASS static/vendor/chart.umd.min.js" in output and "PASS static/vendor/alpine.min.js" in output
    assert "PASS sanitycheck.spec" in output and "PASS pywebview" in output and "PASS PyInstaller" in output
    run.assert_not_called()


def test_build_check_rejects_bad_hash_external_script_and_missing_dependency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    shutil.copytree(build_app.ROOT / "static", tmp_path / "static")
    shutil.copyfile(build_app.ROOT / "sanitycheck.spec", tmp_path / "sanitycheck.spec")
    (tmp_path / "static" / "vendor" / "alpine.min.js").write_bytes(b"tampered")
    index = tmp_path / "static" / "index.html"
    index.write_text(index.read_text(encoding="utf-8").replace(
        "</head>", '<script src="https://example.test/external.js"></script></head>',
    ), encoding="utf-8")
    monkeypatch.setattr(build_app, "ROOT", tmp_path)
    monkeypatch.setattr(build_app.importlib.util, "find_spec", lambda name: object() if name == "webview" else None)
    assert build_app.main(["--check"]) == 1
    output = capsys.readouterr().out
    assert "FAIL static/vendor/alpine.min.js" in output and "FAIL static/index.html" in output
    assert "FAIL PyInstaller" in output and "PASS pywebview" in output

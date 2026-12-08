from __future__ import annotations

import argparse
import asyncio
import errno
import os
import socket
import sys
import threading
import warnings
import webbrowser
from time import monotonic, sleep
from types import ModuleType
from typing import Any

import uvicorn

from app import create_app
from core.config import ConfigManager
from core.desktop_shell import DesktopShellController
from core.platform import is_macos, is_windows

_STARTUP_TIMEOUT = 10.0
_SHUTDOWN_TIMEOUT = 20.0


def _bind_listener(host: str, port: int) -> socket.socket:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)
    candidates = [*range(port, min(65536, port + 10)), 0] if port else [0]
    failure = None
    for candidate in candidates:
        for family, sock_type, protocol, _, address in infos:
            listener = socket.socket(family, sock_type, protocol)
            try:
                if not is_windows():
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind((address[0], candidate, *address[2:]))
                listener.setblocking(False)
                return listener
            except OSError as exc:
                failure = exc
                listener.close()
                if exc.errno not in {errno.EADDRINUSE, errno.EADDRNOTAVAIL, 10048, 10049}:
                    raise
    if failure is not None:
        raise failure
    raise OSError("No addresses available for the requested listener")


def _server_url(host: str, port: int) -> str:
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    authority = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"http://{authority}:{port}"


def _create_server(host: str, port: int, app: Any | None = None) -> uvicorn.Server:
    logging_options = {"log_config": None} if sys.stdout is None or sys.stderr is None else {}
    config = uvicorn.Config(
        app if app is not None else create_app(),
        host=host, port=port, loop="asyncio", timeout_graceful_shutdown=5, **logging_options,
    )
    return uvicorn.Server(config)


async def _serve(listener: socket.socket, host: str, open_browser: bool) -> None:
    port = listener.getsockname()[1]
    server = _create_server(host, port)

    async def show_browser() -> None:
        while not server.started and not server.should_exit:
            await asyncio.sleep(0.05)
        if server.started:
            await asyncio.to_thread(webbrowser.open, _server_url(host, port))

    browser = asyncio.create_task(show_browser()) if open_browser else None
    try:
        await server.serve(sockets=[listener])
    finally:
        if browser is not None:
            browser.cancel()
            await asyncio.gather(browser, return_exceptions=True)


def _set_windows_loop_policy() -> None:
    if is_windows():
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            policy = getattr(asyncio, "WindowsProactorEventLoopPolicy", None)
            if policy is not None:
                asyncio.set_event_loop_policy(policy())


def _load_webview() -> ModuleType:
    import webview

    return webview


def _serve_desktop(listener: socket.socket, host: str, webview: ModuleType) -> None:
    port = listener.getsockname()[1]
    server = _create_server(host, port)
    fastapi_app = getattr(getattr(server, "config", None), "app", None)
    app_state = getattr(fastapi_app, "state", None)
    config_manager = getattr(getattr(app_state, "services", None), "config", None)
    controller = DesktopShellController(webview, config_manager if config_manager is not None else ConfigManager())
    if app_state is not None:
        app_state.desktop_shell = controller
    server.install_signal_handlers = lambda: None
    stopped = threading.Event()
    failure: Exception | SystemExit | None = None

    def run_server() -> None:
        nonlocal failure
        try:
            _set_windows_loop_policy()
            asyncio.run(server.serve(sockets=[listener]))
        except (Exception, SystemExit) as exc:
            failure = exc
        finally:
            stopped.set()

    thread = threading.Thread(target=run_server, name="SanityCheck server", daemon=True)
    thread.start()
    try:
        deadline = monotonic() + _STARTUP_TIMEOUT
        while not server.started:
            if stopped.wait(0.05):
                raise RuntimeError("SanityCheck server stopped before it was ready") from failure
            if monotonic() >= deadline:
                raise RuntimeError("Timed out waiting for the SanityCheck server to start")
        if stopped.is_set():
            raise RuntimeError("SanityCheck server stopped before the window opened") from failure

        webview.settings["ALLOW_DOWNLOADS"] = True  # Keep suite template downloads available in the window.
        controller.create_windows(_server_url(host, port))
        gui = "edgechromium" if is_windows() else "cocoa" if is_macos() else None
        webview.start(gui=gui)
    finally:
        server.should_exit = True
        thread.join(_SHUTDOWN_TIMEOUT)
        if thread.is_alive():
            raise RuntimeError("Timed out shutting down the SanityCheck server")
    if failure is not None:
        raise RuntimeError("SanityCheck server failed") from failure


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="SanityCheck local diagnostic service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18920)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--desktop", dest="mode", action="store_const", const="desktop", help="open a desktop window (default)")
    modes.add_argument("--browser", dest="mode", action="store_const", const="browser", help="open the default browser")
    modes.add_argument("--no-browser", dest="mode", action="store_const", const="no-browser", help="start the server only")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    args.explicit_desktop = args.mode == "desktop"
    args.mode = args.mode or "desktop"
    return args


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    webview = None
    if args.mode == "desktop":
        try:
            webview = _load_webview()
        except ImportError:
            message = 'Desktop mode requires pywebview. Install it with: python -m pip install "pywebview>=5.3,<6.0"'
            if args.explicit_desktop:
                raise SystemExit(message) from None
            print(f"{message}\nOpening the default browser instead.", file=sys.stderr)
            args.mode = "browser"

    with _bind_listener(args.host, args.port) as listener:
        if webview is not None:
            _serve_desktop(listener, args.host, webview)
        else:
            _set_windows_loop_policy()
            try:
                asyncio.run(_serve(listener, args.host, args.mode == "browser"))
            except KeyboardInterrupt:
                pass


def _has_stuck_pywebview_bridge_threads() -> bool:
    return any(
        thread.is_alive()
        and not thread.daemon
        and thread is not threading.main_thread()
        and getattr(getattr(thread, "_target", None), "__qualname__", "") == "js_bridge_call.<locals>._call"
        for thread in threading.enumerate()
    )


if __name__ == "__main__":
    main()
    # pywebview's Cocoa evaluate_js can leave a non-daemon js_bridge_call thread parked on
    # a semaphore after NSApp exits, which would otherwise block Python's threading._shutdown().
    deadline = monotonic() + 0.5
    while _has_stuck_pywebview_bridge_threads() and monotonic() < deadline:
        sleep(0.05)
    if _has_stuck_pywebview_bridge_threads():
        for stream in (sys.stdout, sys.stderr):
            try:
                if stream is not None:
                    stream.flush()
            except Exception:
                pass
        os._exit(0)

from __future__ import annotations

import argparse
import asyncio
import errno
import socket
import warnings
import webbrowser

import uvicorn

from app import create_app
from core.platform import is_windows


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


async def _serve(listener: socket.socket, host: str, open_browser: bool) -> None:
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(), host=host, port=port, loop="asyncio"))

    async def show_browser() -> None:
        while not server.started and not server.should_exit:
            await asyncio.sleep(0.05)
        if server.started:
            authority = f"[{host}]" if ":" in host and not host.startswith("[") else host
            await asyncio.to_thread(webbrowser.open, f"http://{authority}:{port}")

    browser = asyncio.create_task(show_browser()) if open_browser else None
    try:
        await server.serve(sockets=[listener])
    finally:
        if browser is not None:
            browser.cancel()
            await asyncio.gather(browser, return_exceptions=True)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="SanityCheck local diagnostic service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18920)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    if is_windows():
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            policy = getattr(asyncio, "WindowsProactorEventLoopPolicy", None)
            if policy is not None:
                asyncio.set_event_loop_policy(policy())
    with _bind_listener(args.host, args.port) as listener:
        asyncio.run(_serve(listener, args.host, not args.no_browser))


if __name__ == "__main__":
    main()

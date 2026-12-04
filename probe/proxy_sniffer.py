from __future__ import annotations

import asyncio
import errno
import json
import logging
import re
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import timedelta
from http import HTTPStatus
from ipaddress import ip_address
from time import perf_counter
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from core.events import EventBus
from core.models import SnifferMetricEvent, SnifferStatus, utc_now
from core.proxy_detect import ProxyDetector
from core.storage import StorageManager
from probe.network import _proxy_for_httpx

SnifferMode = Literal["reverse_proxy", "connect_tunnel"]
_DEFAULT_UPSTREAM = "https://api.openai.com/v1"
_HEAD_LIMIT = 64 * 1024
_BODY_LIMIT = 32 * 1024 * 1024
_LINE_LIMIT = 256 * 1024
_BUFFER_SIZE = 64 * 1024
_CLIENT_TIMEOUT = 30
_TUNNEL_TIMEOUT = 120
_HTTP_TOKEN = re.compile(rb"[!#$%&'*+.^_`|~0-9a-zA-Z-]+")
_HOP_HEADERS = {
    b"host", b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization",
    b"proxy-connection", b"te", b"trailer", b"transfer-encoding", b"upgrade", b"expect",
}
_KNOWN_PATHS = {
    b"/chat/completions", b"/completions", b"/responses", b"/models",
    b"/embeddings", b"/moderations", b"/audio/transcriptions", b"/audio/speech",
    b"/images/generations", b"/files", b"/batches",
}
_MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,127}")
_RAY = re.compile(r"[A-Fa-f0-9]{4,32}-[A-Za-z]{3}")
_SECRET_PREFIX = re.compile(r"(?i)(?:sk-(?:proj-)?|sess-|api[-_]?key[-_]|bearer[-_]|gh[pousr]_)")
_REASONING_MODEL = re.compile(r"(?i)(?:^o[134](?:$|[-.])|(?:^|[-/])codex(?:$|[-.]))")
_FORWARDING = ContextVar("sanitycheck_sniffer_forwarding", default=False)


class _SuppressForwardingLogs(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _FORWARDING.get()


_NETWORK_LOG_FILTER = _SuppressForwardingLogs()
_LOGGER = logging.getLogger(__name__)


class _RequestError(Exception):
    def __init__(self, status: int = 400) -> None:
        self.status = status


@dataclass(slots=True)
class _Request:
    method: str
    target: bytes
    headers: list[tuple[bytes, bytes]]

    def values(self, name: bytes) -> list[bytes]:
        return [value for field_name, value in self.headers if field_name == name]


@dataclass(slots=True)
class _Metrics:
    path: str = "/other"
    status: int | None = None
    ttft_ms: float | None = None
    thinking_ms: float | None = None
    model: str | None = None
    echoed_model: str | None = None
    cf_ray: str | None = None
    chunks: int = 0
    reasoning: int = 0
    flags: list[str] = field(default_factory=list)
    response_started: bool = False


def _decoded_object(data: bytes) -> dict[str, Any]:
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _secret_values(request: _Request) -> tuple[str, ...]:
    keys = {b"authorization", b"x-api-key", b"api-key", b"proxy-authorization", b"cookie"}
    return tuple(
        value.decode("utf-8", errors="ignore")
        for name, raw in request.headers if name in keys
        for value in (raw, *raw.split()[1:]) if value
    )


def _safe_model(value: Any, secrets: tuple[str, ...]) -> str | None:
    if (isinstance(value, str) and _MODEL.fullmatch(value) and not _SECRET_PREFIX.search(value)
            and not any(secret == value or (len(secret) >= 8 and secret in value) for secret in secrets)
            and value.count(".") < 4):
        return value
    return None


def _model_matches(requested: str, echoed: str) -> bool:
    return echoed == requested or echoed.startswith(f"{requested}-") or echoed.startswith(f"{requested}.")


def _public_path(raw_path: bytes) -> str:
    path = raw_path.rstrip(b"/") or b"/"
    suffix = path.removeprefix(b"/v1")
    if suffix in _KNOWN_PATHS:
        return path.decode("ascii")
    if suffix.startswith(b"/models/"):
        return "/v1/models/{model}"
    if suffix.startswith(b"/responses/"):
        return "/v1/responses/{id}"
    return "/other"


def _hop_headers(headers: list[tuple[bytes, bytes]]) -> set[bytes]:
    return _HOP_HEADERS | {
        token.strip().lower() for name, value in headers if name.lower() == b"connection"
        for token in value.split(b",")
    }


async def _read_request(reader: asyncio.StreamReader) -> _Request | None:
    try:
        head = await reader.readuntil(b"\r\n\r\n")
    except asyncio.IncompleteReadError as exc:
        if not exc.partial:
            return None
        raise _RequestError() from None
    except asyncio.LimitOverrunError:
        raise _RequestError(431) from None
    if len(head) > _HEAD_LIMIT:
        raise _RequestError(431)

    line, *fields = head[:-4].split(b"\r\n")
    parts = line.split(b" ")
    if (len(parts) != 3 or not _HTTP_TOKEN.fullmatch(parts[0]) or not parts[1]
            or any(char < 33 or char >= 127 for char in parts[1])
            or parts[2] not in {b"HTTP/1.1", b"HTTP/1.0"}):
        raise _RequestError()
    headers = []
    for field_line in fields:
        name, sep, value = field_line.partition(b":")
        if not sep or not _HTTP_TOKEN.fullmatch(name) or any(c < 32 and c != 9 or c == 127 for c in value):
            raise _RequestError()
        headers.append((name.lower(), value.strip(b" \t")))
    return _Request(parts[0].decode("ascii"), parts[1], headers)


async def _read_body(
    request: _Request, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
) -> bytes:
    lengths, encodings = request.values(b"content-length"), request.values(b"transfer-encoding")
    if len(lengths) > 1 or (lengths and encodings):
        raise _RequestError()
    if lengths and (len(lengths[0]) > 10 or not lengths[0].isdigit()):
        raise _RequestError()
    length = int(lengths[0]) if lengths else 0
    if length > _BODY_LIMIT:
        raise _RequestError(413)
    if encodings and [value.lower() for value in encodings] != [b"chunked"]:
        raise _RequestError(501)
    expect = [value.lower() for value in request.values(b"expect")]
    if expect:
        if expect != [b"100-continue"]:
            raise _RequestError(417)
        writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
        await writer.drain()
    if not encodings:
        return await reader.readexactly(length) if length else b""

    body = bytearray()
    while True:
        line = await reader.readuntil(b"\r\n")
        digits = line[:-2].split(b";", 1)[0]
        if not re.fullmatch(rb"[0-9a-fA-F]{1,8}", digits):
            raise _RequestError()
        size = int(digits, 16)
        if size == 0:
            remaining = _HEAD_LIMIT
            while True:
                trailer = await reader.readuntil(b"\r\n")
                if trailer == b"\r\n":
                    return bytes(body)
                remaining -= len(trailer)
                if remaining <= 0:
                    raise _RequestError(431)
        if len(body) + size > _BODY_LIMIT:
            raise _RequestError(413)
        body.extend(await reader.readexactly(size))
        if await reader.readexactly(2) != b"\r\n":
            raise _RequestError()


async def _send_head(
    writer: asyncio.StreamWriter, status: int, headers: list[tuple[bytes, bytes]],
) -> None:
    try:
        reason = HTTPStatus(status).phrase
    except ValueError:
        reason = ""
    data = [f"HTTP/1.1 {status} {reason}\r\n".encode("ascii")]
    data.extend(name + b": " + value + b"\r\n" for name, value in headers)
    writer.writelines([*data, b"\r\n"])
    await writer.drain()


async def _close(writer: asyncio.StreamWriter) -> None:
    writer.close()
    try:
        await asyncio.wait_for(writer.wait_closed(), timeout=1)
    except (OSError, TimeoutError):
        writer.transport.abort()


def _relay_url(base: httpx.URL, target: bytes) -> tuple[httpx.URL, bytes]:
    path, separator, query = target.partition(b"?")
    if not path.startswith(b"/") or path.startswith(b"//") or b"\\" in path or b"#" in target:
        raise _RequestError()
    prefix = base.raw_path.rstrip(b"/")
    if prefix.endswith(b"/v1") and (path == b"/v1" or path.startswith(b"/v1/")):
        path = path[3:] or b"/"
    return base.copy_with(raw_path=prefix + path + separator + query), target.partition(b"?")[0]


def _is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


class _SSELens:
    """Inspect bounded SSE data lines without retaining response text."""

    def __init__(self, metrics: _Metrics, secrets: tuple[str, ...]) -> None:
        self.metrics = metrics
        self.secrets = secrets
        self._line = bytearray()
        self._discard = False

    def feed(self, data: bytes, elapsed: float) -> None:
        parts = data.split(b"\n")
        for index, part in enumerate(parts):
            complete = index < len(parts) - 1
            if not self._discard:
                if len(self._line) + len(part) <= _LINE_LIMIT:
                    self._line.extend(part)
                else:
                    self._discard = True
                    self._line.clear()
            if complete:
                if not self._discard:
                    self._observe(bytes(self._line), elapsed)
                self._line.clear()
                self._discard = False

    def finish(self, elapsed: float) -> None:
        if self._line and not self._discard:
            self._observe(bytes(self._line), elapsed)
        self._line.clear()

    def _observe(self, line: bytes, elapsed: float) -> None:
        if not line.startswith(b"data:"):
            return
        body = line[5:].strip()
        if not body or body == b"[DONE]":
            return
        self.metrics.chunks += 1
        event = _decoded_object(body)
        response = event.get("response")
        model = event.get("model") or (response.get("model") if isinstance(response, dict) else None)
        if value := _safe_model(model, self.secrets):
            self.metrics.echoed_model = value

        event_type = event.get("type")
        item = event.get("item")
        reasoning = (isinstance(event_type, str) and "reasoning" in event_type
                     or isinstance(item, dict) and item.get("type") == "reasoning")
        visible = event_type == "response.output_text.delta" and bool(event.get("delta"))
        choices = event.get("choices")
        if isinstance(choices, list):
            for choice in choices:
                delta = choice.get("delta") if isinstance(choice, dict) else None
                if isinstance(delta, dict):
                    reasoning |= bool(delta.get("reasoning_content") or delta.get("reasoning"))
                    visible |= bool(delta.get("content"))
        self.metrics.reasoning += int(reasoning)
        if visible and self.metrics.thinking_ms is None and self.metrics.ttft_ms is not None:
            self.metrics.thinking_ms = max(0.0, elapsed - self.metrics.ttft_ms)


class LocalProxySniffer:
    def __init__(self, event_bus: EventBus, storage: StorageManager) -> None:
        self.event_bus = event_bus
        self.storage = storage
        self.proxy_detector = ProxyDetector()
        self._server: asyncio.Server | None = None
        self._client: httpx.AsyncClient | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._lock = asyncio.Lock()
        self._mode: SnifferMode = "reverse_proxy"
        self._upstream = httpx.URL(_DEFAULT_UPSTREAM)
        self._port: int | None = None
        self._events: deque[SnifferMetricEvent] = deque(maxlen=2000)
        self._captured = 0
        self._ttft_sum = self._thinking_sum = 0.0
        self._ttft_count = self._thinking_count = 0

    async def start(
        self, port: int = 18921, mode: SnifferMode = "reverse_proxy",
        upstream_base_url: str = _DEFAULT_UPSTREAM, *, proxy_override: str | None = None,
    ) -> SnifferStatus:
        if not 0 <= port <= 65535 or mode not in {"reverse_proxy", "connect_tunnel"}:
            raise ValueError("Invalid sniffer port or mode")
        try:
            base = httpx.URL(upstream_base_url)
        except httpx.InvalidURL:
            raise ValueError("Invalid sniffer upstream URL") from None
        if (base.scheme not in {"http", "https"} or not base.host or base.userinfo
                or base.query or base.fragment):
            raise ValueError("Upstream must be an HTTP(S) base URL without credentials, query or fragment")
        async with self._lock:
            if self._server is not None:
                raise RuntimeError("Sniffer is already running")
            client = None
            server = None
            try:
                if mode == "reverse_proxy":
                    proxy = None
                    if not _is_loopback(base.host):
                        route = await asyncio.to_thread(self.proxy_detector.detect, proxy_override)
                        proxy = _proxy_for_httpx(route.proxy_url)
                    client = httpx.AsyncClient(
                        proxy=proxy, trust_env=False, follow_redirects=False,
                        timeout=httpx.Timeout(60.0, connect=8.0), http2=True,
                    )
                for candidate in range(port, min(port + 10, 65536)) if port else (0,):
                    try:
                        server = await asyncio.start_server(
                            self._accept, "127.0.0.1", candidate, limit=_HEAD_LIMIT, start_serving=False,
                        )
                        break
                    except OSError as exc:
                        if exc.errno not in {errno.EADDRINUSE, 10048}:
                            raise
                if server is None:
                    raise OSError(errno.EADDRINUSE, "No available sniffer port in the requested range")
                self._server, self._client = server, client
                self._upstream, self._mode = base, mode
                self._port = server.sockets[0].getsockname()[1]
                self._events.clear()
                self._captured = self._ttft_count = self._thinking_count = 0
                self._ttft_sum = self._thinking_sum = 0.0
                # Limit HTTPX's URL and transport tracing to requests outside this proxy.
                for name in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2",
                             "httpcore.proxy", "httpcore.socks"):
                    logging.getLogger(name).addFilter(_NETWORK_LOG_FILTER)
                await server.start_serving()
            except BaseException:
                self._server = self._client = self._port = None
                if server is not None:
                    server.close()
                    await server.wait_closed()
                if client is not None:
                    await client.aclose()
                raise
            return self.get_status()

    async def stop(self) -> SnifferStatus:
        async with self._lock:
            server = self._server
            if server is not None:
                server.close()
                self._server = self._port = None
            tasks = tuple(self._tasks)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if server is not None:
                await server.wait_closed()
            if self._client is not None:
                await self._client.aclose()
                self._client = None
            return self.get_status()

    def get_status(self) -> SnifferStatus:
        return SnifferStatus(
            running=self._server is not None, mode=self._mode,
            listen_url=f"http://127.0.0.1:{self._port}" if self._port is not None else None,
            upstream_base_url=str(self._upstream), captured_requests=self._captured,
            avg_ttft_ms=self._ttft_sum / self._ttft_count if self._ttft_count else None,
            avg_thinking_ms=self._thinking_sum / self._thinking_count if self._thinking_count else None,
            recent_anomalies=len(self.get_recent_anomalies()),
        )

    def get_recent_anomalies(self, within_sec: float = 300) -> list[SnifferMetricEvent]:
        cutoff = utc_now() - timedelta(seconds=max(0, within_sec))
        return [event.model_copy(deep=True) for event in reversed(self._events)
                if event.timestamp >= cutoff and event.anomaly_flags]

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._server is None:
            writer.close()
            return
        task = asyncio.create_task(self._handle(reader, writer))
        self._tasks.add(task)

        def finished(done: asyncio.Task[None]) -> None:
            self._tasks.discard(done)
            writer.close()
            if not done.cancelled() and (error := done.exception()) is not None:
                _LOGGER.error("Proxy handler failed (%s)", type(error).__name__)

        task.add_done_callback(finished)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        metrics = _Metrics(path="CONNECT" if self._mode == "connect_tunnel" else "/other")
        started = perf_counter()
        received_request = False
        suppression = _FORWARDING.set(True)
        try:
            async with asyncio.timeout(_CLIENT_TIMEOUT):
                request = await _read_request(reader)
            if request is None:
                return
            received_request = True
            if self._mode == "connect_tunnel":
                await self._tunnel(request, reader, writer, metrics)
            else:
                await self._reverse(request, reader, writer, metrics)
        except asyncio.CancelledError:
            if received_request:
                metrics.flags.append("CLIENT_CONNECTION_CLOSED")
            raise
        except (_RequestError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, httpx.HTTPError,
                httpx.InvalidURL, OSError, ValueError) as exc:
            received_request = not isinstance(exc, TimeoutError) or received_request
            if not metrics.response_started:
                metrics.status = exc.status if isinstance(exc, _RequestError) else (
                    408 if isinstance(exc, TimeoutError) else 502 if isinstance(exc, (httpx.HTTPError, OSError)) else 400
                )
                try:
                    await _send_head(writer, metrics.status, [(b"connection", b"close"), (b"content-length", b"0")])
                except OSError:
                    pass
            else:
                metrics.flags.append("TUNNEL_DISCONNECTED" if self._mode == "connect_tunnel" else "STREAM_INTERRUPTED")
        finally:
            _FORWARDING.reset(suppression)
            try:
                if received_request:
                    await self._record(metrics, (perf_counter() - started) * 1000)
            finally:
                await _close(writer)

    async def _reverse(
        self, request: _Request, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, metrics: _Metrics,
    ) -> None:
        if request.method == "CONNECT":
            raise _RequestError(405)
        url, path = _relay_url(self._upstream, request.target)
        metrics.path = _public_path(path)
        async with asyncio.timeout(_CLIENT_TIMEOUT):
            body = await _read_body(request, reader, writer)
        secrets = _secret_values(request)
        if body:
            metrics.model = _safe_model(_decoded_object(body).get("model"), secrets)
        omitted = _hop_headers(request.headers) | {b"content-length", b"accept-encoding"}
        headers = [(name, value) for name, value in request.headers if name not in omitted]
        headers.append((b"accept-encoding", b"identity"))
        assert self._client is not None
        sent = perf_counter()
        async with self._client.stream(request.method, url, headers=headers, content=body or None) as response:
            metrics.status = response.status_code
            ray = response.headers.get("cf-ray")
            if ray and _RAY.fullmatch(ray) and not any(secret in ray for secret in secrets):
                metrics.cf_ray = ray

            raw_headers = response.headers.raw
            omitted = _hop_headers(raw_headers)
            outgoing = [(name, value) for name, value in raw_headers if name.lower() not in omitted]
            metrics.response_started = True
            await _send_head(writer, response.status_code, [*outgoing, (b"connection", b"close")])
            is_sse = response.headers.get("content-type", "").partition(";")[0].strip().lower() == "text/event-stream"
            encoding = response.headers.get("content-encoding", "").strip().lower()
            lens = _SSELens(metrics, secrets) if is_sse and encoding in {"", "identity"} else None
            async for data in response.aiter_raw():
                if not data:
                    continue
                elapsed = (perf_counter() - sent) * 1000
                if metrics.ttft_ms is None:
                    metrics.ttft_ms = elapsed
                if lens is not None:
                    lens.feed(data, elapsed)
                else:
                    metrics.chunks += 1
                writer.write(data)
                async with asyncio.timeout(_CLIENT_TIMEOUT):
                    await writer.drain()
            if lens is not None:
                lens.finish((perf_counter() - sent) * 1000)

    async def _tunnel(
        self, request: _Request, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, metrics: _Metrics,
    ) -> None:
        if request.method != "CONNECT":
            raise _RequestError(405)
        target = request.target.decode("ascii")
        parsed = urlsplit(f"//{target}")
        if not parsed.hostname or parsed.username is not None or parsed.path or parsed.query or parsed.fragment:
            raise _RequestError()
        try:
            port = parsed.port
        except ValueError:
            raise _RequestError() from None
        if not port:
            raise _RequestError()
        sent = perf_counter()
        try:
            upstream_reader, upstream_writer = await asyncio.wait_for(
                asyncio.open_connection(parsed.hostname, port), timeout=8,
            )
        except (OSError, TimeoutError):
            raise _RequestError(502) from None
        try:
            metrics.ttft_ms = (perf_counter() - sent) * 1000
            metrics.status, metrics.response_started = 200, True
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()

            async def pump(source: asyncio.StreamReader, destination: asyncio.StreamWriter) -> None:
                while True:
                    data = await asyncio.wait_for(source.read(_BUFFER_SIZE), _TUNNEL_TIMEOUT)
                    if not data:
                        if destination.can_write_eof():
                            destination.write_eof()
                        return
                    destination.write(data)
                    await asyncio.wait_for(destination.drain(), _CLIENT_TIMEOUT)

            try:
                async with asyncio.TaskGroup() as group:
                    group.create_task(pump(reader, upstream_writer))
                    group.create_task(pump(upstream_reader, writer))
            except* (OSError, TimeoutError):
                metrics.flags.append("TUNNEL_DISCONNECTED")
        finally:
            await _close(upstream_writer)

    async def _record(self, metrics: _Metrics, total_ms: float) -> None:
        flags = metrics.flags
        if metrics.model and metrics.echoed_model and not _model_matches(metrics.model, metrics.echoed_model):
            flags.append("MODEL_MISMATCH")
        if (metrics.model and _REASONING_MODEL.search(metrics.model)
                and metrics.thinking_ms is not None and metrics.thinking_ms < 150 and not metrics.reasoning):
            flags.append("ZERO_REASONING_ANOMALY")
        if metrics.ttft_ms is not None and metrics.ttft_ms > 5000:
            flags.append("HIGH_TTFT_SPIKE")
        if metrics.status == 429:
            flags.append("RATE_LIMIT_429")
        if metrics.status is not None and 500 <= metrics.status < 600:
            flags.append("HTTP_5XX")
        event = SnifferMetricEvent(
            mode=self._mode, path=metrics.path, requested_model=metrics.model, echoed_model=metrics.echoed_model,
            http_status=metrics.status if metrics.status is not None and 100 <= metrics.status <= 599 else None,
            ttft_ms=metrics.ttft_ms, thinking_duration_ms=metrics.thinking_ms,
            total_duration_ms=total_ms, stream_chunks=metrics.chunks, upstream_cf_ray=metrics.cf_ray,
            anomaly_flags=flags,
        )
        self._events.append(event)
        self._captured += 1
        if metrics.ttft_ms is not None:
            self._ttft_sum += metrics.ttft_ms
            self._ttft_count += 1
        if metrics.thinking_ms is not None:
            self._thinking_sum += metrics.thinking_ms
            self._thinking_count += 1
        try:
            await self.storage.save_sniffer_event(event)
        except Exception:
            await self.event_bus.log("error", "sniffer", "Could not persist proxy metrics.")
        await self.event_bus.publish("sniffer.metric", event.model_dump(mode="json"))

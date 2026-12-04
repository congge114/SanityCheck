from __future__ import annotations

import asyncio
import json
import logging

import pytest

from core.events import EventBus
from core.storage import StorageManager
from probe.proxy_sniffer import LocalProxySniffer


@pytest.mark.asyncio
async def test_reverse_proxy_forwards_sse_without_retaining_credentials_or_content(
    tmp_storage: StorageManager, event_bus: EventBus, caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "sk-secret-test-999"
    prompt = "diagnostic prompt should never be recorded"
    content = "generated response should never be recorded"
    caplog.set_level(logging.DEBUG, logger="httpx")
    caplog.set_level(logging.DEBUG, logger="httpcore.http11")
    release = asyncio.Event()
    upstream_requests: list[tuple[bytes, bytes]] = []

    first = b'data: {"model":"gpt-wrong-model","choices":[{"delta":{"reasoning_content":"private rationale"}}]}\n\n'
    second = b"data: " + json.dumps(
        {"model": "gpt-wrong-model", "choices": [{"delta": {"content": content}}]},
    ).encode("utf-8") + b"\n\n"
    done = b"data: [DONE]\n\n"

    async def upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            headers = dict(line.split(b":", 1) for line in head.split(b"\r\n")[1:] if b":" in line)
            length = next(int(value) for name, value in headers.items() if name.lower() == b"content-length")
            request_body = await reader.readexactly(length)
            upstream_requests.append((head, request_body))
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                         b"Transfer-Encoding: chunked\r\ncf-ray: 0123abcd-NRT\r\nConnection: close\r\n\r\n")
            for piece in (first[:9], first[9:]):
                writer.write(f"{len(piece):x}\r\n".encode("ascii") + piece + b"\r\n")
                await writer.drain()
            await release.wait()
            await asyncio.sleep(0.15)
            for piece in (second, done):
                writer.write(f"{len(piece):x}\r\n".encode("ascii") + piece + b"\r\n")
                await writer.drain()
            writer.write(b"0\r\n\r\n")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(upstream, "127.0.0.1", 0)
    sniffer = LocalProxySniffer(event_bus, tmp_storage)
    async with server, asyncio.timeout(6):
        port = server.sockets[0].getsockname()[1]
        status = await sniffer.start(0, "reverse_proxy", f"http://127.0.0.1:{port}/v1")
        stream = event_bus.subscribe()
        assert status.listen_url is not None
        proxy_port = int(status.listen_url.rsplit(":", 1)[1])
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy_port)
        try:
            payload = json.dumps({
                "model": "o3-mini", "messages": [{"role": "user", "content": prompt}], "stream": True,
            }).encode("utf-8")
            writer.write((
                f"POST /v1/chat/completions?trace={secret} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{proxy_port}\r\nAuthorization: Bearer {secret}\r\n"
                "Content-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n"
            ).encode("ascii"))
            for piece in (payload[:13], payload[13:]):
                writer.write(f"{len(piece):x}\r\n".encode("ascii") + piece + b"\r\n")
            writer.write(b"0\r\n\r\n")
            await writer.drain()
            assert (await reader.readuntil(b"\r\n\r\n")).startswith(b"HTTP/1.1 200")
            assert await reader.readexactly(len(first)) == first
            # The visible delta is still blocked upstream when the first chunk arrives.
            release.set()
            assert await reader.read() == second + done
            envelope = await anext(stream)
        finally:
            release.set()
            writer.close()
            await writer.wait_closed()
            await stream.aclose()
            await sniffer.stop()

    (head, body), = upstream_requests
    assert head.splitlines()[0] == f"POST /v1/chat/completions?trace={secret} HTTP/1.1".encode("ascii")
    assert f"authorization: bearer {secret}".encode("ascii") in head.lower()
    assert json.loads(body)["messages"][0]["content"] == prompt
    event, = await tmp_storage.list_sniffer_events()
    assert event.ttft_ms is not None and event.ttft_ms > 0
    assert event.thinking_duration_ms is not None and event.thinking_duration_ms >= 100
    assert (event.path, event.echoed_model, event.upstream_cf_ray, event.stream_chunks) == (
        "/v1/chat/completions", "gpt-wrong-model", "0123abcd-NRT", 2,
    )
    assert event.anomaly_flags == ["MODEL_MISMATCH"]
    assert not sniffer.get_status().running and sniffer.get_status().captured_requests == 1
    assert sniffer.get_recent_anomalies()[0] == event
    assert envelope.event == "sniffer.metric" and envelope.payload == event.model_dump(mode="json")
    proxy_logs = [record.getMessage() for record in caplog.records]
    for private in (secret, prompt, content, "private rationale"):
        assert private not in event.model_dump_json()
        assert private not in envelope.model_dump_json()
        assert all(private not in entry for entry in proxy_logs)
        for file in tmp_storage.db_path.parent.glob(f"{tmp_storage.db_path.name}*"):
            assert private.encode("utf-8") not in file.read_bytes()


@pytest.mark.asyncio
async def test_connect_tunnel_port_fallback_and_raw_relay(
    tmp_storage: StorageManager, event_bus: EventBus,
) -> None:
    tunnel_payload = b"opaque-TLS-like-data\x00\x01"
    upstream_received = asyncio.Event()

    async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            data = await reader.readexactly(len(tunnel_payload))
            assert data == tunnel_payload
            upstream_received.set()
            writer.write(data[::-1])
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    target = await asyncio.start_server(echo, "127.0.0.1", 0)
    target_port = target.sockets[0].getsockname()[1]
    sniffer = LocalProxySniffer(event_bus, tmp_storage)
    async with target, asyncio.timeout(5):
        status = await sniffer.start(target_port, "connect_tunnel")
        assert status.listen_url is not None
        tunnel_port = int(status.listen_url.rsplit(":", 1)[1])
        assert target_port < tunnel_port <= target_port + 9
        stream = event_bus.subscribe()
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", tunnel_port)
            try:
                writer.write(f"CONNECT 127.0.0.1:{target_port} HTTP/1.1\r\n\r\n".encode("ascii"))
                await writer.drain()
                assert (await reader.readuntil(b"\r\n\r\n")).startswith(b"HTTP/1.1 200")
                writer.write(tunnel_payload)
                await writer.drain()
                assert await reader.readexactly(len(tunnel_payload)) == tunnel_payload[::-1]
                assert await reader.read() == b""
                await upstream_received.wait()
            finally:
                writer.close()
                await writer.wait_closed()
            event = await anext(stream)
        finally:
            await stream.aclose()
            await sniffer.stop()
    metric, = await tmp_storage.list_sniffer_events()
    assert metric.mode == "connect_tunnel" and metric.http_status == 200
    assert metric.ttft_ms is not None and metric.total_duration_ms > metric.ttft_ms
    assert metric.path == "CONNECT" and not metric.anomaly_flags
    assert event.payload == metric.model_dump(mode="json")


@pytest.mark.asyncio
async def test_stop_closes_idle_clients_without_recording_empty_requests(
    tmp_storage: StorageManager, event_bus: EventBus,
) -> None:
    sniffer = LocalProxySniffer(event_bus, tmp_storage)
    status = await sniffer.start(0, "connect_tunnel")
    assert status.listen_url is not None
    port = int(status.listen_url.rsplit(":", 1)[1])
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        async with asyncio.timeout(3):
            assert not (await sniffer.stop()).running
            assert await reader.read() == b""
    finally:
        writer.close()
        await writer.wait_closed()
    assert await tmp_storage.list_sniffer_events() == []

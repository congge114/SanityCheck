from __future__ import annotations

import asyncio
from typing import Annotated

from anyio import CancelScope
from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from core.events import EventBus
from core.models import EventEnvelope, utc_now

router = APIRouter()
_HEARTBEAT_SECONDS = 15


@router.websocket("/ws/events")
async def events(
    websocket: WebSocket, run_id: str | None = None, last_seq: Annotated[int, Query(ge=0)] = 0,
) -> None:
    bus: EventBus = websocket.app.state.services.event_bus
    await websocket.accept()
    stream = bus.subscribe(run_id=run_id or None, last_seq=last_seq)
    pending_event = asyncio.ensure_future(anext(stream))
    pending_receive = asyncio.create_task(websocket.receive())
    last_sent = last_seq
    try:
        while True:
            done, _ = await asyncio.wait(
                {pending_event, pending_receive}, timeout=_HEARTBEAT_SECONDS,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if pending_receive in done:
                message = pending_receive.result()
                if message["type"] == "websocket.disconnect":
                    break
                pending_receive = asyncio.create_task(websocket.receive())
            if pending_event in done:
                envelope = pending_event.result()
                await websocket.send_json(envelope.model_dump(mode="json"))
                last_sent = envelope.seq
                pending_event = asyncio.ensure_future(anext(stream))
            if not done:
                # Heartbeats do not advance the replay cursor.
                heartbeat = EventEnvelope(
                    seq=last_sent, run_id=run_id or None, event="heartbeat", timestamp=utc_now(), payload={},
                )
                await websocket.send_json(heartbeat.model_dump(mode="json"))
    except (WebSocketDisconnect, OSError, asyncio.CancelledError):
        pass
    finally:
        pending_event.cancel()
        pending_receive.cancel()
        with CancelScope(shield=True):
            await asyncio.gather(pending_event, pending_receive, return_exceptions=True)
            await stream.aclose()

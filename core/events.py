from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from typing import Any

from core.models import EventEnvelope, utc_now


class EventBus:
    """In-memory event replay and fanout within one asyncio event loop."""

    def __init__(self) -> None:
        self._seq = 0
        self._global_events: deque[EventEnvelope] = deque(maxlen=200)
        self._run_events: dict[str, deque[EventEnvelope]] = defaultdict(
            lambda: deque(maxlen=300)
        )
        self._subscribers: dict[str | None, set[asyncio.Queue[EventEnvelope]]] = defaultdict(set)

    async def publish(
        self, event: str, payload: dict[str, Any], run_id: str | None = None
    ) -> EventEnvelope:
        self._seq += 1
        envelope = EventEnvelope(
            seq=self._seq, run_id=run_id, event=event, timestamp=utc_now(), payload=payload,
        )
        self._global_events.append(envelope)
        if run_id is not None:
            self._run_events[run_id].append(envelope)

        targets = self._subscribers.get(None, set())
        if run_id is not None:
            targets = targets | self._subscribers.get(run_id, set())
        for queue in targets:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(envelope)
        return envelope

    async def subscribe(
        self, run_id: str | None = None, last_seq: int = 0
    ) -> AsyncIterator[EventEnvelope]:
        queue: asyncio.Queue[EventEnvelope] = asyncio.Queue(maxsize=300 if run_id is not None else 200)
        history = self._global_events if run_id is None else self._run_events.get(run_id, ())
        last_seen_seq = last_seq
        replay = list(history)
        subscribers = self._subscribers[run_id]
        subscribers.add(queue)
        try:
            for envelope in replay:
                if envelope.seq > last_seen_seq:
                    last_seen_seq = envelope.seq
                    yield envelope
            while True:
                envelope = await queue.get()
                if envelope.seq > last_seen_seq:
                    last_seen_seq = envelope.seq
                    yield envelope
        finally:
            subscribers.remove(queue)
            if not subscribers:
                del self._subscribers[run_id]

    async def log(
        self, level: str, module: str, message: str, run_id: str | None = None
    ) -> EventEnvelope:
        return await self.publish("log.line", {
            "level": level, "module": module, "message": message,
        }, run_id)

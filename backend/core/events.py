"""In-process real-time SSE event bus with post-commit transactional buffering."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from typing import Any

# Active transaction event buffer (set by `db_session()` so SSE fires ONLY after SQLite commit).
_tx_event_buffer: ContextVar[list[tuple[str, dict[str, Any]]] | None] = ContextVar(
    "mistral_staffing_tx_event_buffer",
    default=None,
)


class EventBus:
    """Thread-safe lightweight fan-out pub/sub for FastAPI Server-Sent Events (SSE)."""

    def __init__(self) -> None:
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = set()

    def begin_tx_buffer(self) -> tuple[list[tuple[str, dict[str, Any]]], Token[list[tuple[str, dict[str, Any]]] | None]]:
        """Start buffering SSE events for the current DB transaction until commit succeeds."""
        buf: list[tuple[str, dict[str, Any]]] = []
        token = _tx_event_buffer.set(buf)
        return buf, token

    def end_tx_buffer(
        self,
        buf: list[tuple[str, dict[str, Any]]],
        token: Token[list[tuple[str, dict[str, Any]]] | None],
        *,
        committed: bool,
    ) -> None:
        """Restore previous buffer context; flush buffered events ONLY if the transaction committed."""
        _tx_event_buffer.reset(token)
        if not committed or not buf:
            return
        for event_type, payload in buf:
            self.publish_immediate(event_type, payload)

    def publish_immediate(self, event_type: str, payload: dict[str, Any] | None = None) -> None:
        """Broadcast an SSE event immediately to all active subscriber queues."""
        event = {
            "type": event_type,
            "timestamp": datetime.now(UTC).isoformat(),
            "payload": payload or {},
        }
        dead: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = []
        for sub in list(self._subscribers):
            loop, q = sub
            if loop.is_closed():
                dead.append(sub)
                continue

            def _enqueue(queue: asyncio.Queue[dict[str, Any]] = q, item: dict[str, Any] = event) -> None:
                try:
                    queue.put_nowait(item)
                except asyncio.QueueFull:
                    pass

            try:
                loop.call_soon_threadsafe(_enqueue)
            except RuntimeError:
                dead.append(sub)
        for sub in dead:
            self._subscribers.discard(sub)

    def publish(self, event_type: str, payload: dict[str, Any] | None = None) -> None:
        """Publish an SSE event, buffering until post-commit when called inside `db_session()`."""
        buf = _tx_event_buffer.get()
        if buf is not None:
            buf.append((event_type, payload or {}))
            return
        self.publish_immediate(event_type, payload)

    async def subscribe(self) -> AsyncIterator[str]:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        sub = (loop, q)
        self._subscribers.add(sub)
        try:
            yield f"data: {json.dumps({'type': 'connected', 'timestamp': datetime.now(UTC).isoformat()})}\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=20.0)
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                except TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            self._subscribers.discard(sub)


event_bus = EventBus()

"""In-process real-time SSE event bus with post-commit transactional buffering."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import AsyncIterator, Callable
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

# Active transaction event buffer (set by `db_session()` so SSE fires ONLY after SQLite commit).
_tx_event_buffer: ContextVar[list[tuple[str, dict[str, Any]]] | None] = ContextVar(
    "mistral_staffing_tx_event_buffer",
    default=None,
)


_AL_REDACTED_KEYS = frozenset(
    {
        "feedback",
        "staff_feedback",
        "collisions",
        "other_customer",
        "other_contract_value_usd",
        "winner_customer",
        "replan_options",
        "exclusive_focus_conflicts",
    }
)


def _sanitize_sse_payload_for_role(event_type: str, payload: dict[str, Any], role: str) -> dict[str, Any]:
    """Enforce R9 audience isolation on real-time SSE streams (Account Leads NEVER see internal feedback/collisions)."""
    if role in ("sm", "lead"):
        return payload
    if event_type == "collision_superseded":
        return {
            "request_id": payload.get("loser_request_id") or payload.get("request_id"),
            "plan_id": payload.get("loser_plan_id") or payload.get("plan_id"),
            "status": "superseded",
        }
    if role == "al" and event_type == "staff_checkin_updated":
        return {
            "request_id": payload.get("request_id"),
            "plan_id": payload.get("plan_id"),
            "plan_superseded": bool(payload.get("plan_superseded", False)),
            "promoted_to_al": bool(payload.get("promoted_to_al", False)),
            "auto_confirmed": bool(payload.get("auto_confirmed", False)),
        }
    if role == "al" and event_type == "plan_withdrawn":
        return {
            "plan_id": payload.get("plan_id"),
            "request_id": payload.get("request_id"),
        }
    clean: dict[str, Any] = {}
    for k, v in payload.items():
        if k in _AL_REDACTED_KEYS:
            continue
        if k == "structured_payload" and isinstance(v, dict):
            clean[k] = {sk: sv for sk, sv in v.items() if sk not in _AL_REDACTED_KEYS}
        else:
            clean[k] = v
    return clean


class EventBus:
    """Thread-safe role-aware fan-out pub/sub for FastAPI Server-Sent Events (SSE)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]], str]] = set()
        self._listeners: list[Callable[[str, dict[str, Any]], None]] = []

    def add_listener(self, listener: Callable[[str, dict[str, Any]], None]) -> None:
        """Register a post-commit in-process listener (e.g. outbound Slack bridge)."""
        if listener not in self._listeners:
            self._listeners.append(listener)

    def remove_listener(self, listener: Callable[[str, dict[str, Any]], None]) -> None:
        """Unregister a previously attached post-commit listener."""
        if listener in self._listeners:
            self._listeners.remove(listener)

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
        """Broadcast an SSE event immediately with per-subscriber R9 role filtering."""
        raw_payload = payload or {}
        ts = datetime.now(UTC).isoformat()
        with self._lock:
            subs = list(self._subscribers)
        dead: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]], str]] = []
        for sub in subs:
            loop, q, role = sub
            if loop.is_closed():
                dead.append(sub)
                continue
            event = {
                "type": event_type,
                "timestamp": ts,
                "payload": _sanitize_sse_payload_for_role(event_type, raw_payload, role),
            }

            def _enqueue(queue: asyncio.Queue[dict[str, Any]] = q, item: dict[str, Any] = event) -> None:
                try:
                    queue.put_nowait(item)
                except asyncio.QueueFull:
                    pass

            try:
                loop.call_soon_threadsafe(_enqueue)
            except RuntimeError:
                dead.append(sub)
        if dead:
            with self._lock:
                for sub in dead:
                    self._subscribers.discard(sub)
        for listener in list(self._listeners):
            try:
                listener(event_type, raw_payload)
            except Exception:
                logger.exception("EventBus listener failed for event=%s", event_type)

    def publish(self, event_type: str, payload: dict[str, Any] | None = None) -> None:
        """Publish an SSE event, buffering until post-commit when called inside `db_session()`."""
        buf = _tx_event_buffer.get()
        if buf is not None:
            buf.append((event_type, payload or {}))
            return
        self.publish_immediate(event_type, payload)

    async def subscribe(self, *, role: str = "al") -> AsyncIterator[str]:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        sub = (loop, q, role)
        with self._lock:
            self._subscribers.add(sub)
        try:
            yield f"data: {json.dumps({'type': 'connected', 'role': role, 'timestamp': datetime.now(UTC).isoformat()})}\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=20.0)
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                except TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            with self._lock:
                self._subscribers.discard(sub)


event_bus = EventBus()

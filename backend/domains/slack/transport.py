"""Slack Outbound Transport Layer — Live WebClient + Zero-Token Dry-Run Recorder."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Any, Protocol

from backend.core.config import get_settings

logger = logging.getLogger(__name__)


class SlackTransport(Protocol):
    """Minimal outbound Slack interface implemented by both Live and Dry-Run transports."""

    mode: str

    def post_message(
        self,
        *,
        channel: str,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
        thread_ts: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...

    def update_message(
        self,
        *,
        channel: str,
        ts: str,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...

    def open_modal(
        self,
        *,
        trigger_id: str,
        view: dict[str, Any],
    ) -> dict[str, Any]: ...

    def add_reaction(
        self,
        *,
        channel: str,
        timestamp: str,
        name: str,
    ) -> dict[str, Any]: ...

    def list_outbox(self, limit: int = 100) -> list[dict[str, Any]]: ...

    def clear_outbox(self) -> None: ...


class RecordingDryRunTransport:
    """Thread-safe offline Slack transport recording every Block Kit payload for inspection & E2E tests."""

    mode: str = "dry_run_simulator"

    def __init__(self, max_records: int = 200) -> None:
        self._lock = threading.Lock()
        self._records: deque[dict[str, Any]] = deque(maxlen=max_records)
        self._seq = 0

    def _next_ts(self) -> str:
        with self._lock:
            self._seq += 1
            return f"1700000000.{self._seq:06d}"

    def _record(self, entry: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._records.append(entry)
        return entry

    def post_message(
        self,
        *,
        channel: str,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
        thread_ts: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ts = self._next_ts()
        entry = {
            "op": "post_message",
            "ok": True,
            "channel": channel,
            "thread_ts": thread_ts,
            "ts": ts,
            "text": text,
            "blocks": blocks or [],
            "metadata": metadata or {},
            "recorded_at": time.time(),
        }
        return self._record(entry)

    def update_message(
        self,
        *,
        channel: str,
        ts: str,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        entry = {
            "op": "update_message",
            "ok": True,
            "channel": channel,
            "ts": ts,
            "text": text,
            "blocks": blocks or [],
            "metadata": metadata or {},
            "recorded_at": time.time(),
        }
        return self._record(entry)

    def open_modal(
        self,
        *,
        trigger_id: str,
        view: dict[str, Any],
    ) -> dict[str, Any]:
        entry = {
            "op": "open_modal",
            "ok": True,
            "trigger_id": trigger_id,
            "view": view,
            "recorded_at": time.time(),
        }
        return self._record(entry)

    def add_reaction(
        self,
        *,
        channel: str,
        timestamp: str,
        name: str,
    ) -> dict[str, Any]:
        entry = {
            "op": "add_reaction",
            "ok": True,
            "channel": channel,
            "ts": timestamp,
            "name": name,
            "recorded_at": time.time(),
        }
        return self._record(entry)

    def list_outbox(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._records)
        return items[-limit:]

    def clear_outbox(self) -> None:
        with self._lock:
            self._records.clear()


class LiveSlackWebTransport:
    """Real Slack Web API transport backed by `slack_sdk.WebClient`, mirroring copies into an outbox ring."""

    mode: str = "live_socket_mode"

    def __init__(self, bot_token: str, max_records: int = 100) -> None:
        from slack_sdk import WebClient

        self._client = WebClient(token=bot_token)
        self._mirror = RecordingDryRunTransport(max_records=max_records)

    def post_message(
        self,
        *,
        channel: str,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
        thread_ts: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"channel": channel, "text": text}
        if blocks:
            kwargs["blocks"] = blocks
        if thread_ts:
            kwargs["thread_ts"] = thread_ts
        resp = self._client.chat_postMessage(**kwargs)
        data = dict(resp.data) if isinstance(resp.data, dict) else {"ok": True}
        self._mirror._record(
            {
                "op": "post_message",
                "ok": bool(data.get("ok", True)),
                "channel": str(data.get("channel") or channel),
                "thread_ts": thread_ts,
                "ts": str(data.get("ts") or ""),
                "text": text,
                "blocks": blocks or [],
                "metadata": metadata or {},
                "recorded_at": time.time(),
            }
        )
        return data

    def update_message(
        self,
        *,
        channel: str,
        ts: str,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"channel": channel, "ts": ts, "text": text}
        if blocks:
            kwargs["blocks"] = blocks
        resp = self._client.chat_update(**kwargs)
        data = dict(resp.data) if isinstance(resp.data, dict) else {"ok": True}
        self._mirror._record(
            {
                "op": "update_message",
                "ok": bool(data.get("ok", True)),
                "channel": channel,
                "ts": ts,
                "text": text,
                "blocks": blocks or [],
                "metadata": metadata or {},
                "recorded_at": time.time(),
            }
        )
        return data

    def open_modal(
        self,
        *,
        trigger_id: str,
        view: dict[str, Any],
    ) -> dict[str, Any]:
        resp = self._client.views_open(trigger_id=trigger_id, view=view)
        data = dict(resp.data) if isinstance(resp.data, dict) else {"ok": True}
        self._mirror.open_modal(trigger_id=trigger_id, view=view)
        return data

    def add_reaction(
        self,
        *,
        channel: str,
        timestamp: str,
        name: str,
    ) -> dict[str, Any]:
        try:
            resp = self._client.reactions_add(channel=channel, timestamp=timestamp, name=name)
            return dict(resp.data) if isinstance(resp.data, dict) else {"ok": True}
        except Exception:
            logger.debug("Ignoring Slack reaction error (likely already_reacted)", exc_info=True)
            return {"ok": False}

    def list_outbox(self, limit: int = 100) -> list[dict[str, Any]]:
        return self._mirror.list_outbox(limit=limit)

    def clear_outbox(self) -> None:
        self._mirror.clear_outbox()


_transport_lock = threading.Lock()
_active_transport: SlackTransport = RecordingDryRunTransport()


def get_slack_transport() -> SlackTransport:
    with _transport_lock:
        return _active_transport


def set_slack_transport(transport: SlackTransport) -> None:
    global _active_transport
    with _transport_lock:
        _active_transport = transport


def channel_status() -> dict[str, Any]:
    s = get_settings()
    return {
        "active_adapter": "slack_socket_mode" if s.slack_enabled else "web_thread_simulator",
        "slack_enabled": s.slack_enabled,
    }

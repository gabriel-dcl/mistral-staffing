"""Decoupled ChannelAdapter (Web Thread Simulator + Optional Slack Socket Mode)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from backend.core.config import get_settings
from backend.core.events import event_bus


def create_thread(
    conn: sqlite3.Connection,
    *,
    thread_purpose: str = "al_intake",
    project_id: str | None = None,
    person_id: str | None = None,
    channel_type: str = "web_simulator",
) -> str:
    tid = f"THR-{uuid.uuid4().hex[:6].upper()}"
    conn.execute(
        """
        INSERT INTO conversation_threads (id, thread_purpose, project_id, person_id, channel_type)
        VALUES (?, ?, ?, ?, ?)
        """,
        (tid, thread_purpose, project_id, person_id, channel_type),
    )
    return tid


def post_thread_message(
    conn: sqlite3.Connection,
    *,
    thread_id: str,
    sender_role: str,
    sender_name: str,
    content: str,
    structured_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    mid = f"MSG-{uuid.uuid4().hex[:6].upper()}"
    payload_str = json.dumps(structured_payload, ensure_ascii=False) if structured_payload else None
    conn.execute(
        """
        INSERT INTO thread_messages (id, thread_id, sender_role, sender_name, content, structured_payload)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (mid, thread_id, sender_role, sender_name, content, payload_str),
    )
    msg = {
        "id": mid,
        "thread_id": thread_id,
        "sender_role": sender_role,
        "sender_name": sender_name,
        "content": content,
        "structured_payload": structured_payload,
    }
    event_bus.publish("thread_message", msg)
    return msg


def get_thread_messages(conn: sqlite3.Connection, thread_id: str, limit: int = 30) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, thread_id, sender_role, sender_name, content, structured_payload, created_at
        FROM thread_messages
        WHERE thread_id = ?
        ORDER BY rowid ASC
        LIMIT ?
        """,
        (thread_id, limit),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        if item.get("structured_payload"):
            try:
                item["structured_payload"] = json.loads(item["structured_payload"])
            except json.JSONDecodeError:
                pass
        out.append(item)
    return out


def channel_status() -> dict[str, Any]:
    s = get_settings()
    return {
        "active_adapter": "slack_socket_mode" if s.slack_enabled else "web_thread_simulator",
        "slack_enabled": s.slack_enabled,
    }

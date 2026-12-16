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
    external_channel_id: str | None = None,
    external_thread_ts: str | None = None,
) -> str:
    tid = f"THR-{uuid.uuid4().hex[:6].upper()}"
    conn.execute(
        """
        INSERT INTO conversation_threads (
            id, thread_purpose, project_id, person_id, channel_type, external_channel_id, external_thread_ts
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (tid, thread_purpose, project_id, person_id, channel_type, external_channel_id, external_thread_ts),
    )
    return tid


def find_or_create_slack_thread(
    conn: sqlite3.Connection,
    *,
    channel_id: str,
    thread_ts: str,
    thread_purpose: str = "al_intake",
    project_id: str | None = None,
    person_id: str | None = None,
) -> str:
    """Resolve an existing Slack thread 1:1 to `conversation_threads`, or create it cleanly."""
    row = conn.execute(
        """
        SELECT id FROM conversation_threads
        WHERE channel_type = 'slack' AND external_channel_id = ? AND external_thread_ts = ?
        LIMIT 1
        """,
        (channel_id, thread_ts),
    ).fetchone()
    if row is not None:
        return str(row["id"])
    return create_thread(
        conn,
        thread_purpose=thread_purpose,
        project_id=project_id,
        person_id=person_id,
        channel_type="slack",
        external_channel_id=channel_id,
        external_thread_ts=thread_ts,
    )


def find_project_slack_thread(conn: sqlite3.Connection, project_id: str) -> dict[str, str] | None:
    """Return `{thread_id, channel_id, thread_ts}` if the project originated from a Slack thread."""
    row = conn.execute(
        """
        SELECT id, external_channel_id, external_thread_ts
        FROM conversation_threads
        WHERE project_id = ?
          AND channel_type = 'slack'
          AND external_channel_id IS NOT NULL
          AND external_thread_ts IS NOT NULL
        ORDER BY created_at DESC
        LIMIT 1
        """,
        (project_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "thread_id": str(row["id"]),
        "channel_id": str(row["external_channel_id"]),
        "thread_ts": str(row["external_thread_ts"]),
    }


def post_thread_message(
    conn: sqlite3.Connection,
    *,
    thread_id: str,
    sender_role: str,
    sender_name: str,
    content: str,
    structured_payload: dict[str, Any] | None = None,
    external_message_ts: str | None = None,
) -> dict[str, Any]:
    mid = f"MSG-{uuid.uuid4().hex[:6].upper()}"
    payload_str = json.dumps(structured_payload, ensure_ascii=False) if structured_payload else None
    conn.execute(
        """
        INSERT INTO thread_messages (
            id, thread_id, sender_role, sender_name, content, structured_payload, external_message_ts
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (mid, thread_id, sender_role, sender_name, content, payload_str, external_message_ts),
    )
    msg = {
        "id": mid,
        "thread_id": thread_id,
        "sender_role": sender_role,
        "sender_name": sender_name,
        "content": content,
        "structured_payload": structured_payload,
        "external_message_ts": external_message_ts,
    }
    event_bus.publish("thread_message", msg)
    return msg


def get_thread_messages(conn: sqlite3.Connection, thread_id: str, limit: int = 30) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, thread_id, sender_role, sender_name, content, structured_payload, created_at
        FROM thread_messages
        WHERE thread_id = ?
        ORDER BY rowid DESC
        LIMIT ?
        """,
        (thread_id, limit),
    ).fetchall()
    rows = list(reversed(rows))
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

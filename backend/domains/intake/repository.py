"""Intake Repository — SQLite read helpers for Account Lead conversation threads."""

from __future__ import annotations

import sqlite3
from typing import Any

from backend.core.exceptions import NotFoundError
from backend.core.threads_repository import get_thread_messages


def list_intake_threads(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return all Account Lead intake threads enriched with project metadata and messages."""
    rows = conn.execute(
        """
        SELECT ct.*, pr.customer_name, pr.title AS project_title, pr.contract_value_usd
        FROM conversation_threads ct
        LEFT JOIN projects pr ON pr.id = ct.project_id
        WHERE ct.thread_purpose = 'al_intake'
        ORDER BY ct.created_at DESC
        """
    ).fetchall()
    threads: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["messages"] = get_thread_messages(conn, str(r["id"]))
        threads.append(item)
    return threads


def get_intake_thread(conn: sqlite3.Connection, thread_id: str) -> dict[str, Any]:
    """Return a single intake conversation thread and its messages or raise NotFoundError."""
    row = conn.execute(
        """
        SELECT ct.*, pr.customer_name, pr.title AS project_title, pr.contract_value_usd
        FROM conversation_threads ct
        LEFT JOIN projects pr ON pr.id = ct.project_id
        WHERE ct.id = ?
        """,
        (thread_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"Thread not found: {thread_id}")
    item = dict(row)
    item["messages"] = get_thread_messages(conn, thread_id)
    return item

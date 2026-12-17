"""Staffing Repository — lightweight SQLite lookup helpers used by staffing HTTP handlers."""

from __future__ import annotations

import sqlite3


def get_project_id_for_request(conn: sqlite3.Connection, request_id: str) -> str | None:
    """Return the owning project_id for a staffing request, or None if missing."""
    row = conn.execute(
        "SELECT project_id FROM staffing_requests WHERE id = ?",
        (request_id,),
    ).fetchone()
    return str(row["project_id"]) if row else None

"""Analytics Repository — SQLite persistence helpers for Leadership alerts."""

from __future__ import annotations

import sqlite3
from typing import Any

from backend.core.db import log_activity
from backend.core.events import event_bus
from backend.core.exceptions import NotFoundError


def list_open_leadership_alerts(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return currently open Leadership alerts ordered newest first."""
    rows = conn.execute(
        """
        SELECT id, alert_type, region, severity, summary_md, metrics_snapshot_json, status, created_at
        FROM leadership_alerts
        WHERE status = 'open'
        ORDER BY created_at DESC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def update_leadership_alert_directive(
    conn: sqlite3.Connection,
    alert_id: str,
    *,
    status: str,
    directive_note: str,
) -> dict[str, Any]:
    """Update a Leadership alert's status & directive note with audit trail + SSE event."""
    row = conn.execute("SELECT id FROM leadership_alerts WHERE id = ?", (alert_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"Alert not found: {alert_id}")

    conn.execute(
        "UPDATE leadership_alerts SET status = ?, directive_note = ? WHERE id = ?",
        (status, directive_note, alert_id),
    )
    log_activity(
        conn,
        entity_type="alert",
        entity_id=alert_id,
        event_type="LEADERSHIP_DIRECTIVE",
        actor_role="leadership",
        payload={"status": status, "directive_note": directive_note},
    )
    event_bus.publish("leadership_alert_updated", {"alert_id": alert_id, "status": status})
    return {"alert_id": alert_id, "status": status, "directive_note": directive_note}

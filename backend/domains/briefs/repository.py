"""Briefs Repository — SQLite lookup helpers for R9 cross-customer DLP context."""

from __future__ import annotations

import sqlite3


def list_other_customer_names(
    conn: sqlite3.Connection,
    *,
    exclude_customer_name: str | None = None,
) -> list[str]:
    """Return distinct project customer names excluding the active brief's customer (Layer-3 DLP input)."""
    excluded = (exclude_customer_name or "").strip().lower()
    rows = conn.execute("SELECT DISTINCT customer_name FROM projects").fetchall()
    return [
        str(r["customer_name"])
        for r in rows
        if r["customer_name"] and str(r["customer_name"]).strip().lower() != excluded
    ]

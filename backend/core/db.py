"""SQLite + FTS5 database connection manager, schema initialization, and audit helpers."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from backend.core.config import get_settings

SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    if db_path is not None:
        return Path(db_path)
    settings = get_settings()
    p = Path(settings.database_path)
    if not p.is_absolute():
        p = Path(__file__).resolve().parent.parent.parent / p
    return p


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    if isinstance(db_path, str) and db_path == ":memory:":
        conn = sqlite3.connect(":memory:", check_same_thread=False)
    else:
        resolved = resolve_db_path(db_path)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(resolved), check_same_thread=False)
        conn.execute("PRAGMA journal_mode = WAL;")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


@contextmanager
def db_session(db_path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_schema(conn: sqlite3.Connection) -> None:
    ddl = SCHEMA_PATH.read_text(encoding="utf-8")
    conn.executescript(ddl)
    conn.commit()


def ensure_skill_id(conn: sqlite3.Connection, slug: str, *, display_name: str | None = None) -> str:
    """Resolve canonical skill_id or auto-upsert emerging skill (is_canonical=0) to prevent FK crashes."""
    norm = slug.strip().lower().replace(" ", "_").replace("-", "_")
    row = conn.execute("SELECT id FROM skills WHERE slug = ?", (norm,)).fetchone()
    if row:
        return str(row["id"])
    skill_id = f"sk_{norm}"
    pretty = display_name or norm.replace("_", " ").title()
    conn.execute(
        "INSERT OR IGNORE INTO skills (id, slug, display_name, category, is_canonical) VALUES (?, ?, ?, ?, 0)",
        (skill_id, norm, pretty, "Emerging"),
    )
    return skill_id


def log_activity(
    conn: sqlite3.Connection,
    *,
    entity_type: str,
    entity_id: str,
    event_type: str,
    actor_role: str,
    payload: dict[str, Any] | None = None,
) -> str:
    log_id = f"act_{uuid.uuid4().hex[:10]}"
    conn.execute(
        """
        INSERT INTO activity_log (id, entity_type, entity_id, event_type, actor_role, payload_json)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (log_id, entity_type, entity_id, event_type, actor_role, json.dumps(payload or {}, ensure_ascii=False)),
    )
    return log_id


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None

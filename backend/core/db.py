"""SQLite + FTS5 database connection manager, schema initialization, and audit helpers."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from backend.core.config import get_settings
from backend.core.events import event_bus

SCHEMA_PATH = Path(__file__).parent / "schema.sql"
_WAL_LOCK = threading.Lock()
_WAL_INITIALIZED_PATHS: set[str] = set()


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
        resolved_str = str(resolved)
        conn = sqlite3.connect(resolved_str, check_same_thread=False, timeout=5.0)
        conn.execute("PRAGMA busy_timeout = 5000;")
        with _WAL_LOCK:
            if resolved_str not in _WAL_INITIALIZED_PATHS:
                conn.execute("PRAGMA journal_mode = WAL;")
                _WAL_INITIALIZED_PATHS.add(resolved_str)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


@contextmanager
def db_session(
    db_path: str | Path | None = None,
    *,
    immediate: bool = False,
) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    tx_buf, tx_token = event_bus.begin_tx_buffer()
    committed = False
    try:
        if immediate:
            conn.isolation_level = None
            conn.execute("BEGIN IMMEDIATE;")
        yield conn
        if immediate:
            if conn.in_transaction:
                conn.execute("COMMIT;")
        else:
            conn.commit()
        committed = True
    except Exception:
        if immediate:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
        else:
            conn.rollback()
        raise
    finally:
        conn.close()
        event_bus.end_tx_buffer(tx_buf, tx_token, committed=committed)


def _migrate_staffing_requests_region_global(conn: sqlite3.Connection) -> None:
    """Idempotent migration so existing SQLite DBs accept region='GLOBAL' on staffing_requests."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'staffing_requests'"
    ).fetchone()
    if not row or not row["sql"] or "'GLOBAL'" in str(row["sql"]):
        return
    new_ddl = str(row["sql"]).replace(
        "region IN ('EMEA', 'NA', 'APAC', 'LATAM')",
        "region IN ('EMEA', 'NA', 'APAC', 'LATAM', 'GLOBAL')",
    )
    if new_ddl == str(row["sql"]):
        return
    conn.execute("PRAGMA foreign_keys = OFF;")
    conn.execute("PRAGMA legacy_alter_table = ON;")
    try:
        conn.execute("BEGIN IMMEDIATE;")
        conn.execute("ALTER TABLE staffing_requests RENAME TO staffing_requests__old;")
        conn.execute(new_ddl)
        conn.execute("INSERT INTO staffing_requests SELECT * FROM staffing_requests__old;")
        conn.execute("DROP TABLE staffing_requests__old;")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_requests_status_region ON staffing_requests(status, region, start_date, end_date);"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_requests_project ON staffing_requests(project_id);")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA legacy_alter_table = OFF;")
        conn.execute("PRAGMA foreign_keys = ON;")


def _migrate_request_skills_weight(conn: sqlite3.Connection) -> None:
    """Idempotent migration ensuring `request_skills.weight` exists on pre-existing SQLite DBs."""
    cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(request_skills)").fetchall()}
    if cols and "weight" not in cols:
        conn.execute("ALTER TABLE request_skills ADD COLUMN weight REAL NOT NULL DEFAULT 1.0;")


def _migrate_plan_requested_dates(conn: sqlite3.Connection) -> None:
    """Keep the original request window for B3. Historical proposals cannot be backfilled safely."""
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(staffing_plans)")}
    for column in ("requested_start_date", "requested_end_date"):
        if column not in cols:
            conn.execute(f"ALTER TABLE staffing_plans ADD COLUMN {column} TEXT")


def _migrate_staffing_plans_al_bypassed(conn: sqlite3.Connection) -> None:
    """Idempotent migration so existing SQLite DBs accept al_approval_status='bypassed_by_sm' (P1.5)."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'staffing_plans'"
    ).fetchone()
    if not row or not row["sql"] or "'bypassed_by_sm'" in str(row["sql"]):
        return
    new_ddl = str(row["sql"]).replace(
        "al_approval_status IN ('draft', 'sent_to_al', 'approved', 'rejected', 'superseded')",
        "al_approval_status IN ('draft', 'sent_to_al', 'approved', 'bypassed_by_sm', 'rejected', 'superseded')",
    )
    if new_ddl == str(row["sql"]):
        return
    if conn.in_transaction:
        conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF;")
    conn.execute("PRAGMA legacy_alter_table = ON;")
    try:
        conn.execute("BEGIN IMMEDIATE;")
        conn.execute("ALTER TABLE staffing_plans RENAME TO staffing_plans__old;")
        conn.execute(new_ddl)
        conn.execute("INSERT INTO staffing_plans SELECT * FROM staffing_plans__old;")
        conn.execute("DROP TABLE staffing_plans__old;")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA legacy_alter_table = OFF;")
        conn.execute("PRAGMA foreign_keys = ON;")


def _migrate_completed_commercial_terms(conn: sqlite3.Connection) -> None:
    """Old allocations fall back to their request until a conversion freezes their terms."""
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(allocations)")}
    if "completed_commercial_scope" not in cols:
        conn.execute(
            "ALTER TABLE allocations ADD COLUMN completed_commercial_scope TEXT "
            "CHECK (completed_commercial_scope IN ('customer_contract', 'pre_sales', 'internal'))"
        )
    for column in ("completed_contract_start", "completed_contract_end"):
        if column not in cols:
            conn.execute(f"ALTER TABLE allocations ADD COLUMN {column} TEXT")


def init_schema(conn: sqlite3.Connection) -> None:
    ddl = SCHEMA_PATH.read_text(encoding="utf-8")
    conn.executescript(ddl)
    _migrate_staffing_requests_region_global(conn)
    _migrate_request_skills_weight(conn)
    _migrate_plan_requested_dates(conn)
    _migrate_staffing_plans_al_bypassed(conn)
    _migrate_completed_commercial_terms(conn)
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

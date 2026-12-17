"""Shared public plan-lifecycle primitives (supersession, collision resolution, alerts & AL thread updates)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from backend.core.db import log_activity
from backend.core.events import event_bus
from backend.core.threads_repository import post_thread_message
from backend.domains.talent.capacity import compute_person_window_availability


def post_al_thread_update(
    conn: sqlite3.Connection,
    *,
    project_id: str,
    content: str,
    structured_payload: dict[str, Any] | None = None,
) -> str | None:
    """Post an automatic lifecycle update into the project's Account Lead intake thread if one exists."""
    row = conn.execute(
        """
        SELECT id FROM conversation_threads
        WHERE project_id = ? AND thread_purpose = 'al_intake'
        ORDER BY created_at DESC LIMIT 1
        """,
        (project_id,),
    ).fetchone()
    if row is None:
        return None
    msg = post_thread_message(
        conn,
        thread_id=str(row["id"]),
        sender_role="assistant",
        sender_name="Mistral Staffing AI",
        content=content,
        structured_payload=structured_payload,
    )
    return str(msg["id"])


def supersede_request_active_plans(conn: sqlite3.Connection, request_id: str, now_iso: str) -> None:
    """Supersede any active draft/sent/proposed staffing_plans and cancel draft/proposed holds on `request_id`."""
    conn.execute(
        """
        UPDATE staffing_plans
        SET al_approval_status = 'superseded',
            decided_at = COALESCE(decided_at, ?)
        WHERE request_id = ?
          AND (
              al_approval_status IN ('draft', 'sent_to_al')
              OR id IN (
                  SELECT plan_id FROM allocations
                  WHERE request_id = ? AND status IN ('draft', 'proposed') AND plan_id IS NOT NULL
              )
          )
        """,
        (now_iso, request_id, request_id),
    )
    conn.execute(
        "UPDATE allocations SET status = 'cancelled', updated_at = ? WHERE request_id = ? AND status IN ('draft', 'proposed')",
        (now_iso, request_id),
    )


def restore_request_status_after_proposal_cleared(conn: sqlite3.Connection, request_id: str, now_iso: str) -> str:
    """Restore a `proposed` request back to `confirmed` if it still has active confirmed allocations, else `ready`."""
    has_confirmed = bool(
        conn.execute(
            "SELECT 1 FROM allocations WHERE request_id = ? AND status = 'confirmed' LIMIT 1",
            (request_id,),
        ).fetchone()
    )
    target_status = "confirmed" if has_confirmed else "ready"
    conn.execute(
        "UPDATE staffing_requests SET status = ?, updated_at = ? WHERE id = ? AND status = 'proposed'",
        (target_status, now_iso, request_id),
    )
    return target_status


def close_open_alerts_for_request(conn: sqlite3.Connection, request_id: str, note: str) -> None:
    """Close any open unfilled_threshold leadership alerts tied to `request_id` once resolved/cancelled."""
    rows = conn.execute(
        "SELECT id, metrics_snapshot_json FROM leadership_alerts WHERE status = 'open' AND alert_type = 'unfilled_threshold'"
    ).fetchall()
    for row in rows:
        snap = json.loads(row["metrics_snapshot_json"] or "{}")
        if snap.get("request_id") == request_id:
            conn.execute(
                "UPDATE leadership_alerts SET status = 'actioned', directive_note = COALESCE(directive_note, ?) WHERE id = ?",
                (note, row["id"]),
            )


def supersede_competing_soft_holds_for_confirmed(
    conn: sqlite3.Connection,
    *,
    winner_req_id: str,
    winner_customer: str,
    winner_exclusive: bool,
    person_id: str,
    start_date: str,
    end_date: str,
    now_iso: str,
) -> list[dict[str, Any]]:
    """Cancel & supersede ONLY truly conflicting competing PROPOSED soft-holds on `person_id` in other requests."""
    p_row = conn.execute(
        "SELECT full_name, max_adhoc_hours_per_week FROM people WHERE id = ?", (person_id,)
    ).fetchone()
    p_name = str(p_row["full_name"]) if p_row else person_id
    max_adhoc = float(p_row["max_adhoc_hours_per_week"] or 4.0) if p_row else 4.0

    other_props = conn.execute(
        """
        SELECT a.id, a.request_id, a.plan_id, a.start_date, a.end_date, a.allocated_fte, a.adhoc_hours,
               sr.kind, sr.work_mode
        FROM allocations a
        JOIN staffing_requests sr ON sr.id = a.request_id
        WHERE a.person_id = ? AND a.status = 'proposed' AND a.request_id != ?
          AND a.start_date <= ? AND a.end_date >= ?
        """,
        (person_id, winner_req_id, end_date, start_date),
    ).fetchall()

    superseded_collisions: list[dict[str, Any]] = []
    handled_plans: set[str] = set()
    for op in other_props:
        loser_plan_id = str(op["plan_id"]) if op["plan_id"] else None
        if loser_plan_id and loser_plan_id in handled_plans:
            continue
        loser_req_id = str(op["request_id"])
        op_is_remote_ws = str(op["kind"]) == "workshop" and str(op["work_mode"]) == "remote_ok"
        av_op = compute_person_window_availability(
            conn, person_id, str(op["start_date"]), str(op["end_date"]), exclude_request_id=loser_req_id
        )
        if op_is_remote_ws and float(op["allocated_fte"] or 0.0) == 0.0:
            # Compatible 1h remote workshops survive non-exclusive delivery confirmations (R2)!
            conflicts = bool(
                winner_exclusive
                or av_op.has_exclusive_focus_conflict
                or av_op.weekly_adhoc_hours + float(op["adhoc_hours"] or 0.0) > max_adhoc + 1e-6
            )
        else:
            conflicts = av_op.min_free_fte + 1e-6 < float(op["allocated_fte"] or 0.0)
        if not conflicts:
            continue

        conn.execute(
            "UPDATE allocations SET status = 'cancelled', updated_at = ? WHERE id = ?",
            (now_iso, op["id"]),
        )
        if loser_plan_id:
            handled_plans.add(loser_plan_id)
            conn.execute(
                "UPDATE allocations SET status = 'cancelled', updated_at = ? WHERE plan_id = ? AND status = 'proposed'",
                (now_iso, loser_plan_id),
            )
            conn.execute(
                """
                UPDATE staffing_plans
                SET al_approval_status = 'superseded',
                    decided_at = COALESCE(decided_at, ?)
                WHERE id = ? AND al_approval_status IN ('draft', 'sent_to_al', 'approved')
                """,
                (now_iso, loser_plan_id),
            )
        restore_request_status_after_proposal_cleared(conn, loser_req_id, now_iso)
        col_payload = {
            "winner_request_id": winner_req_id,
            "winner_customer": winner_customer,
            "loser_request_id": loser_req_id,
            "loser_plan_id": loser_plan_id,
            "person_id": person_id,
            "person_name": p_name,
        }
        superseded_collisions.append(col_payload)
        log_activity(
            conn,
            entity_type="allocation",
            entity_id=str(op["id"]),
            event_type="COLLISION_SUPERSEDED",
            actor_role="system",
            payload=col_payload,
        )
        event_bus.publish("collision_superseded", col_payload)
    return superseded_collisions

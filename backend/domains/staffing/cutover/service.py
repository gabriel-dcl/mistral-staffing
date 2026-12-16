"""Staffing R7 Cutover Orchestration & Mid-Flight Slot Replacement Service.

Enforces:
- R7 Past Immutability via atomic handlers in `cutover_actions.py`.
- R5 Zero Overbooking on mid-flight replacements and headcount expansions.
- Accurate `role_in_slot` labeling: `'relay_incoming'` (handover) vs `'primary'` (headcount expansion).
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import uuid
from typing import Any

from backend.core.db import log_activity
from backend.core.events import event_bus
from backend.core.exceptions import ConflictError, DomainValidationError, NotFoundError
from backend.domains.staffing.cutover.actions import (
    ACTION_HANDLERS,
    CutoverContext,
    _find_replacement_candidates_for_window,
    _insert_cutover_lineage_allocation,
    _normalize_time_off_reason,
    _r7_release_or_split_allocation,
)
from backend.domains.staffing.cutover.schemas import EvaluatedChangeOfPlanResult
from backend.domains.staffing.plan_service import (
    _close_open_alerts_for_request,
    _supersede_competing_soft_holds_for_confirmed,
)
from backend.domains.talent.capacity import compute_person_window_availability, parse_date

__all__ = [
    "_find_replacement_candidates_for_window",
    "_insert_cutover_lineage_allocation",
    "_normalize_time_off_reason",
    "_r7_release_or_split_allocation",
    "apply_cutover_change",
    "assign_slot_replacement",
    "describe_partial_cutover",
    "get_partial_replacement_candidates",
]


def describe_partial_cutover(conn: sqlite3.Connection, request_id: str) -> dict[str, Any] | None:
    """Identify the uncovered mid-flight cutover slot/window on a `partial` request (Variant 1E or HC increase)."""
    req = conn.execute(
        """
        SELECT sr.*, pr.customer_name
        FROM staffing_requests sr JOIN projects pr ON pr.id = sr.project_id
        WHERE sr.id = ?
        """,
        (request_id,),
    ).fetchone()
    if req is None or str(req["status"]) != "partial":
        return None

    headcount = int(req["headcount_needed"] or 1)
    req_start_s = str(req["start_date"] or dt.date.today().isoformat())
    req_end_s = str(req["end_date"] or req_start_s)

    released_rows = conn.execute(
        """
        SELECT a.*, p.full_name AS person_name
        FROM allocations a JOIN people p ON p.id = a.person_id
        WHERE a.request_id = ? AND a.status = 'released'
          AND a.slot_index <= ?
          AND a.start_date <= ? AND a.end_date >= ?
        ORDER BY a.updated_at DESC, a.start_date ASC
        """,
        (request_id, headcount, req_end_s, req_start_s),
    ).fetchall()
    for rel in released_rows:
        # Ignore stale released rows from a past headcount reduction when a slot has NO active gap on the current window
        eff_rel_start = max(str(rel["start_date"]), req_start_s)
        eff_rel_end = min(str(rel["end_date"]), req_end_s)
        already_covered = conn.execute(
            """
            SELECT 1 FROM allocations
            WHERE request_id = ? AND slot_index = ? AND status = 'confirmed'
              AND start_date <= ? AND end_date >= ?
            LIMIT 1
            """,
            (request_id, rel["slot_index"], eff_rel_start, eff_rel_end),
        ).fetchone()
        if not already_covered:
            return {
                "request_id": request_id,
                "customer_name": str(req["customer_name"]),
                "slot_index": int(rel["slot_index"]),
                "cutover_date": eff_rel_start,
                "end_date": eff_rel_end,
                "allocated_fte": float(rel["allocated_fte"]),
                "outgoing_person_id": str(rel["person_id"]),
                "outgoing_person_name": str(rel["person_name"]),
                "reason": "midflight_unavailability",
            }

    confirmed_slots = {
        int(r["slot_index"])
        for r in conn.execute(
            "SELECT DISTINCT slot_index FROM allocations WHERE request_id = ? AND status = 'confirmed'",
            (request_id,),
        ).fetchall()
    }
    missing_slot = next((idx for idx in range(1, headcount + 1) if idx not in confirmed_slots), headcount)
    exp = json.loads(req["search_expansion_json"] or "{}")
    eff_hc_start = str(exp.get("partial_cutover_effective_date") or req_start_s)
    start_s = max(req_start_s, eff_hc_start) if eff_hc_start <= req_end_s else req_start_s
    return {
        "request_id": request_id,
        "customer_name": str(req["customer_name"]),
        "slot_index": missing_slot,
        "cutover_date": start_s,
        "end_date": req_end_s,
        "allocated_fte": float(req["fte_per_slot"] or 1.0),
        "outgoing_person_id": None,
        "outgoing_person_name": None,
        "reason": "headcount_expansion",
    }


def get_partial_replacement_candidates(conn: sqlite3.Connection, request_id: str) -> dict[str, Any]:
    """Compute 1-click replacement candidates for a `partial` request (Variant 1E or HC expansion)."""
    req = conn.execute(
        """
        SELECT sr.*, pr.customer_name
        FROM staffing_requests sr JOIN projects pr ON pr.id = sr.project_id
        WHERE sr.id = ?
        """,
        (request_id,),
    ).fetchone()
    if req is None:
        raise NotFoundError(f"Request not found: {request_id}")

    cutover = describe_partial_cutover(conn, request_id)
    if cutover is None:
        raise ConflictError(f"Request {request_id} is not in 'partial' state (current status: {req['status']}).")

    excluded_pids = {
        str(r["person_id"])
        for r in conn.execute(
            "SELECT person_id FROM allocations WHERE request_id = ? AND status = 'confirmed'",
            (request_id,),
        ).fetchall()
    }
    if cutover.get("outgoing_person_id"):
        excluded_pids.add(str(cutover["outgoing_person_id"]))

    candidates = _find_replacement_candidates_for_window(
        conn,
        request_id,
        start_date=parse_date(cutover["cutover_date"]),
        end_date=parse_date(cutover["end_date"]),
        work_mode=str(req["work_mode"] or ""),
        exclude_person_ids=excluded_pids,
        limit=12,
    )
    return {
        **cutover,
        "candidates": candidates,
        "is_unfilled": len(candidates) == 0,
    }


def assign_slot_replacement(
    conn: sqlite3.Connection,
    *,
    request_id: str,
    slot_index: int,
    person_id: str,
    start_date: str,
    end_date: str,
    allocated_fte: float = 1.0,
) -> dict[str, Any]:
    """1-click confirmation of a mid-flight replacement or headcount-expansion specialist with R5 guards."""
    now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    req = conn.execute(
        """
        SELECT sr.*, pr.customer_name, pr.exclusive_focus AS project_exclusive
        FROM staffing_requests sr JOIN projects pr ON pr.id = sr.project_id
        WHERE sr.id = ?
        """,
        (request_id,),
    ).fetchone()
    if req is None:
        raise NotFoundError(f"Request not found: {request_id}")
    if str(req["status"]) != "partial":
        raise ConflictError(
            f"Cannot assign mid-flight replacement on request {request_id}: status is '{req['status']}' (expected 'partial')."
        )
    if slot_index < 1:
        raise DomainValidationError(f"Invalid slot_index: {slot_index} (must be >= 1).")

    person_row = conn.execute("SELECT id, full_name FROM people WHERE id = ?", (person_id,)).fetchone()
    if person_row is None:
        raise NotFoundError(f"Person not found: {person_id}")

    try:
        s_d, e_d = parse_date(start_date), parse_date(end_date)
    except ValueError as exc:
        raise DomainValidationError(f"Invalid replacement dates: {start_date} -> {end_date}") from exc
    if e_d < s_d:
        raise DomainValidationError(f"Invalid replacement dates: end_date ({end_date}) < start_date ({start_date}).")
    if allocated_fte < 0.0 or allocated_fte > 1.0:
        raise DomainValidationError(f"Invalid allocated_fte: {allocated_fte} (must be between 0.0 and 1.0).")

    existing_slot = conn.execute(
        """
        SELECT id FROM allocations
        WHERE request_id = ? AND slot_index = ? AND status = 'confirmed'
          AND start_date <= ? AND end_date >= ?
        LIMIT 1
        """,
        (request_id, slot_index, end_date, start_date),
    ).fetchone()
    if existing_slot is not None:
        raise ConflictError(f"Slot {slot_index} is already confirmed for {start_date} -> {end_date}.")

    same_req_person = conn.execute(
        """
        SELECT slot_index FROM allocations
        WHERE request_id = ? AND person_id = ? AND status = 'confirmed'
          AND start_date <= ? AND end_date >= ?
        LIMIT 1
        """,
        (request_id, person_id, end_date, start_date),
    ).fetchone()
    if same_req_person is not None:
        raise ConflictError(
            f"Specialist is already confirmed on Slot {same_req_person['slot_index']} of this request during {start_date} -> {end_date}."
        )

    is_remote_ws = req["kind"] == "workshop" and req["work_mode"] == "remote_ok"
    if not is_remote_ws and allocated_fte > 0.0:
        av = compute_person_window_availability(
            conn, person_id, start_date, end_date, exclude_request_id=request_id
        )
        if av.min_free_fte + 1e-6 < allocated_fte:
            raise ConflictError(
                f"R5 Overbooking blocked: {person_row['full_name']} only has {int(av.min_free_fte * 100)}% free FTE "
                f"for {start_date} -> {end_date} (requested {int(allocated_fte * 100)}%)."
            )

    has_prior_slot_occupant = bool(
        conn.execute(
            """
            SELECT 1 FROM allocations
            WHERE request_id = ? AND slot_index = ? AND status IN ('released', 'completed')
            LIMIT 1
            """,
            (request_id, slot_index),
        ).fetchone()
    )
    role_in_slot = "relay_incoming" if has_prior_slot_occupant else "primary"
    is_handover = 1 if has_prior_slot_occupant else 0

    aid = f"ALLOC-{uuid.uuid4().hex[:6].upper()}"
    conn.execute(
        """
        INSERT INTO allocations (
            id, request_id, slot_index, person_id, start_date, end_date,
            allocated_fte, role_in_slot, is_handover_overlap, status, staff_approval_status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'confirmed', 'approved')
        """,
        (aid, request_id, slot_index, person_id, start_date, end_date, allocated_fte, role_in_slot, is_handover),
    )

    winner_exclusive = bool(req["exclusive_focus"] or req["project_exclusive"])
    superseded_collisions: list[dict[str, Any]] = []
    if (not is_remote_ws and allocated_fte > 0.0) or winner_exclusive:
        superseded_collisions = _supersede_competing_soft_holds_for_confirmed(
            conn,
            winner_req_id=request_id,
            winner_customer=str(req["customer_name"]),
            winner_exclusive=winner_exclusive,
            person_id=person_id,
            start_date=start_date,
            end_date=end_date,
            now_iso=now_iso,
        )

    req_end = str(req["end_date"] or end_date)
    covered_slots = int(
        conn.execute(
            """
            SELECT COUNT(DISTINCT slot_index) FROM allocations
            WHERE request_id = ? AND status = 'confirmed' AND end_date >= ?
            """,
            (request_id, req_end),
        ).fetchone()[0]
    )
    new_req_status = "confirmed" if covered_slots >= int(req["headcount_needed"] or 1) else "partial"
    conn.execute(
        "UPDATE staffing_requests SET status = ?, updated_at = ? WHERE id = ?",
        (new_req_status, now_iso, request_id),
    )
    if new_req_status == "confirmed":
        _close_open_alerts_for_request(conn, request_id, f"Resolved by mid-flight replacement {aid}")

    log_activity(
        conn,
        entity_type="allocation",
        entity_id=aid,
        event_type="REPLACEMENT_CONFIRMED",
        actor_role="staffing_manager",
        payload={
            "request_id": request_id,
            "slot_index": slot_index,
            "person_id": person_id,
            "start_date": start_date,
            "end_date": end_date,
            "allocated_fte": allocated_fte,
            "role_in_slot": role_in_slot,
            "request_status": new_req_status,
        },
    )
    event_bus.publish(
        "replacement_confirmed",
        {"allocation_id": aid, "request_id": request_id, "request_status": new_req_status},
    )
    return {
        "allocation_id": aid,
        "status": "confirmed",
        "role_in_slot": role_in_slot,
        "request_status": new_req_status,
        "superseded_collisions": superseded_collisions,
    }


def apply_cutover_change(
    conn: sqlite3.Connection,
    *,
    project_id: str,
    evaluated: EvaluatedChangeOfPlanResult,
    reference_date: dt.date,
) -> dict[str, Any]:
    """Execute a validated T2 Change of Plan against SQLite via atomic action handlers."""
    if evaluated.overall_status != "ready_for_replan" or not evaluated.actions:
        return {
            "applied": False,
            "status": evaluated.overall_status,
            "cutover_date": evaluated.cutover_date,
            "replan_options": {},
        }

    now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    cutover_d = parse_date(evaluated.cutover_date) if evaluated.cutover_date else reference_date
    ctx = CutoverContext(
        conn=conn,
        project_id=project_id,
        evaluated=evaluated,
        reference_date=reference_date,
        cutover_d=cutover_d,
        day_before=(cutover_d - dt.timedelta(days=1)).isoformat(),
        now_iso=now_iso,
    )

    # Canonical execution order: apply spec/date/budget/mode/skill mutations BEFORE slot replacements
    # so compound changes like `replace_specialist + extend_end_date` compute replacement windows using the new end_date!
    _PRIORITY = {
        "change_contract_value": 10,
        "shift_dates": 20,
        "extend_end_date": 20,
        "shorten_end_date": 20,
        "change_work_mode_or_location": 30,
        "change_skills": 30,
        "convert_request_kind": 35,
        "toggle_exclusive_focus": 40,
        "change_fte": 45,
        "reschedule_workshop": 45,
        "change_headcount": 50,
        "replace_specialist": 60,
        "cancel_request": 70,
        "cancel_project": 80,
    }
    ordered_actions = sorted(evaluated.actions, key=lambda a: _PRIORITY.get(a.action_type, 50))
    for act in ordered_actions:
        handler = ACTION_HANDLERS.get(act.action_type)
        if handler is not None:
            handler(ctx, act)

    log_activity(
        conn,
        entity_type="project",
        entity_id=project_id,
        event_type="CUTOVER_APPLIED",
        actor_role="system",
        payload={
            "cutover_date": cutover_d.isoformat(),
            "timing_regime": evaluated.timing_regime,
            "completed_ids": ctx.completed_ids,
            "released_ids": ctx.released_ids,
            "upgrade_check": evaluated.upgrade_opportunity_check,
        },
    )
    event_bus.publish(
        "change_of_plan_applied",
        {"project_id": project_id, "cutover_date": cutover_d.isoformat(), "timing_regime": evaluated.timing_regime},
    )
    return {
        "applied": True,
        "status": "applied",
        "timing_regime": evaluated.timing_regime,
        "cutover_date": cutover_d.isoformat(),
        "completed_allocation_ids": ctx.completed_ids,
        "released_allocation_ids": ctx.released_ids,
        "preserved_allocation_ids": evaluated.preserved_alloc_ids,
        "requires_handover_brief": evaluated.requires_handover_brief,
        "upgrade_opportunity_check": evaluated.upgrade_opportunity_check,
        "replan_options": ctx.replan_options,
    }

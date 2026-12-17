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
from backend.domains.staffing.coverage import (
    derive_request_status_from_coverage,
    evaluate_request_coverage,
    required_slot_indices,
)
from backend.domains.staffing.cutover.actions import (
    ACTION_HANDLERS,
    CutoverContext,
    find_replacement_candidates_for_window,
    insert_cutover_lineage_allocation,
    normalize_time_off_reason,
    r7_release_or_split_allocation,
)
from backend.domains.staffing.cutover.schemas import EvaluatedChangeOfPlanResult
from backend.domains.staffing.plans.confirmation import validate_plan_allocations_capacity
from backend.domains.staffing.plans.lifecycle_helpers import (
    close_open_alerts_for_request,
    supersede_competing_soft_holds_for_confirmed,
)
from backend.domains.talent.capacity import parse_date

__all__ = [
    "apply_cutover_change",
    "assign_slot_replacement",
    "describe_partial_cutover",
    "find_replacement_candidates_for_window",
    "get_partial_replacement_candidates",
    "insert_cutover_lineage_allocation",
    "normalize_time_off_reason",
    "public_cutover_summary",
    "r7_release_or_split_allocation",
]


def public_cutover_summary(result: dict[str, Any]) -> dict[str, Any]:
    """Keep manager-only matches, declines and competing projects out of other channels."""
    fields = (
        "applied", "status", "timing_regime", "cutover_date",
        "completed_allocation_ids", "released_allocation_ids", "preserved_allocation_ids",
        "requires_handover_brief", "upgrade_opportunity_check",
    )
    summary = {key: result[key] for key in fields if key in result}
    if "action_results" in result:
        summary["action_results"] = [
            {key: action[key] for key in ("action_type", "status", "reason") if key in action}
            for action in result["action_results"]
        ]
    return summary


def describe_partial_cutover(conn: sqlite3.Connection, request_id: str) -> dict[str, Any] | None:
    """Identify the uncovered mid-flight cutover slot/window on a `partial` request via unified `coverage.py` (P0.2)."""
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

    return _partial_windows(conn, req)[0]


def _partial_windows(conn: sqlite3.Connection, req: sqlite3.Row) -> list[dict[str, Any]]:
    request_id = str(req["id"])
    gaps = evaluate_request_coverage(conn, request_id).gaps
    if gaps:
        rank = {"midflight_unavailability": 0, "extension_gap": 1, "headcount_expansion": 2}
        gaps.sort(key=lambda g: (rank.get(g.reason, 3), g.slot_index, g.start_date))
        return [
            {
                "request_id": request_id,
                "customer_name": str(req["customer_name"]),
                "slot_index": gap.slot_index,
                "cutover_date": gap.start_date,
                "end_date": gap.end_date,
                "allocated_fte": gap.missing_fte,
                "outgoing_person_id": gap.outgoing_person_id,
                "outgoing_person_name": gap.outgoing_person_name,
                "reason": gap.reason,
                "remaining_gaps_count": len(gaps),
            }
            for gap in gaps
        ]

    required_slots = required_slot_indices(req)
    req_start_s = str(req["start_date"] or dt.date.today().isoformat())
    req_end_s = str(req["end_date"] or req_start_s)
    exp = json.loads(req["search_expansion_json"] or "{}")
    eff_hc_start = str(exp.get("partial_cutover_effective_date") or req_start_s)
    start_s = max(req_start_s, eff_hc_start) if eff_hc_start <= req_end_s else req_start_s
    return [{
        "request_id": request_id,
        "customer_name": str(req["customer_name"]),
        "slot_index": required_slots[-1],
        "cutover_date": start_s,
        "end_date": req_end_s,
        "allocated_fte": float(req["fte_per_slot"] or 1.0),
        "outgoing_person_id": None,
        "outgoing_person_name": None,
        "reason": "headcount_expansion",
        "remaining_gaps_count": 0,
    }]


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

    if req["status"] != "partial":
        raise ConflictError(f"Request {request_id} is not in 'partial' state (current status: {req['status']}).")
    return _match_partial_window(conn, req, _partial_windows(conn, req)[0])


def _match_partial_window(
    conn: sqlite3.Connection, req: sqlite3.Row, cutover: dict[str, Any]
) -> dict[str, Any]:
    request_id = str(req["id"])

    excluded_pids = {
        str(r["person_id"])
        for r in conn.execute(
            "SELECT person_id FROM allocations WHERE request_id = ? AND status = 'confirmed'",
            (request_id,),
        ).fetchall()
    }
    if cutover.get("outgoing_person_id"):
        excluded_pids.add(str(cutover["outgoing_person_id"]))

    candidates = find_replacement_candidates_for_window(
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
    required_slots = required_slot_indices(req)
    if slot_index not in required_slots:
        raise DomainValidationError(
            f"Invalid slot_index: {slot_index} (active slots {required_slots}, headcount_needed={len(required_slots)})."
        )

    person_row = conn.execute("SELECT id, full_name FROM people WHERE id = ?", (person_id,)).fetchone()
    if person_row is None:
        raise NotFoundError(f"Person not found: {person_id}")
    declined = conn.execute(
        """SELECT 1 FROM allocations WHERE request_id = ? AND person_id = ?
           AND staff_approval_status = 'declined_with_constraint' LIMIT 1""",
        (request_id, person_id),
    ).fetchone()
    if declined:
        raise ConflictError(f"{person_row['full_name']} already declined this request.")

    try:
        s_d, e_d = parse_date(start_date), parse_date(end_date)
    except ValueError as exc:
        raise DomainValidationError(f"Invalid replacement dates: {start_date} -> {end_date}") from exc
    if e_d < s_d:
        raise DomainValidationError(f"Invalid replacement dates: end_date ({end_date}) < start_date ({start_date}).")
    if req["start_date"] and req["end_date"]:
        req_s_d, req_e_d = parse_date(str(req["start_date"])), parse_date(str(req["end_date"]))
        if s_d < req_s_d or e_d > req_e_d:
            raise DomainValidationError(
                f"Replacement dates ({start_date} -> {end_date}) must lie within request window "
                f"({req['start_date']} -> {req['end_date']})."
            )
    if allocated_fte < 0.0 or allocated_fte > 1.0:
        raise DomainValidationError(f"Invalid allocated_fte: {allocated_fte} (must be between 0.0 and 1.0).")

    existing_slot = conn.execute(
        """
        SELECT id, status, start_date, end_date FROM allocations
        WHERE request_id = ? AND slot_index = ? AND status IN ('confirmed', 'completed')
          AND COALESCE(role_in_slot, 'primary') != 'senior_advisor'
          AND start_date <= ? AND end_date >= ?
        LIMIT 1
        """,
        (request_id, slot_index, end_date, start_date),
    ).fetchone()
    if existing_slot is not None:
        raise ConflictError(
            f"Slot {slot_index} already has a {existing_slot['status']} allocation "
            f"({existing_slot['start_date']} -> {existing_slot['end_date']}) overlapping {start_date} -> {end_date}."
        )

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

    is_remote_ws = req["kind"] == "workshop" and req["work_mode"] == "remote_ok" and not req["fte_per_slot"]
    if is_remote_ws:
        allocated_fte = 0.0
    elif allocated_fte <= 0.0:
        raise DomainValidationError("A delivery or onsite replacement must have a positive FTE.")
    adhoc_hours = float(req["adhoc_hours"] or 0) if req["kind"] == "workshop" else 0.0
    validate_plan_allocations_capacity(
        conn, plan_id="replacement", request_id=request_id, is_remote_ws=is_remote_ws,
        allocs=[{
            "person_id": person_id, "allocated_fte": allocated_fte, "adhoc_hours": adhoc_hours,
            "start_date": start_date, "end_date": end_date,
        }],
    )

    # Only an actual period worked can be the source of a handover. Released
    # reservations (including cancellations before kickoff) are not attendance.
    predecessor = conn.execute(
        """
        SELECT id FROM allocations
        WHERE request_id = ? AND slot_index = ? AND status = 'completed'
          AND role_in_slot != 'senior_advisor' AND end_date < ? AND person_id != ?
        ORDER BY end_date DESC, rowid DESC LIMIT 1
        """,
        (request_id, slot_index, start_date, person_id),
    ).fetchone()
    role_in_slot = "relay_incoming" if predecessor else "primary"

    aid = f"ALLOC-{uuid.uuid4().hex[:6].upper()}"
    conn.execute(
        """
        INSERT INTO allocations (
            id, request_id, slot_index, person_id, start_date, end_date,
            allocated_fte, adhoc_hours, role_in_slot, cutover_from_allocation_id, status, staff_approval_status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'confirmed', 'pending')
        """,
        (aid, request_id, slot_index, person_id, start_date, end_date, allocated_fte, adhoc_hours,
         role_in_slot, predecessor["id"] if predecessor else None),
    )

    winner_exclusive = bool(req["exclusive_focus"] or req["project_exclusive"])
    superseded_collisions: list[dict[str, Any]] = []
    if (not is_remote_ws and allocated_fte > 0.0) or winner_exclusive:
        superseded_collisions = supersede_competing_soft_holds_for_confirmed(
            conn,
            winner_req_id=request_id,
            winner_customer=str(req["customer_name"]),
            winner_exclusive=winner_exclusive,
            person_id=person_id,
            start_date=start_date,
            end_date=end_date,
            now_iso=now_iso,
        )

    new_req_status = derive_request_status_from_coverage(conn, request_id)
    conn.execute(
        "UPDATE staffing_requests SET status = ?, updated_at = ? WHERE id = ?",
        (new_req_status, now_iso, request_id),
    )
    if new_req_status == "confirmed":
        close_open_alerts_for_request(conn, request_id, f"Resolved by mid-flight replacement {aid}")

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
    # A direct assignment is an explicit manager override, not a check-in.
    log_activity(
        conn,
        entity_type="allocation",
        entity_id=aid,
        event_type="SM_FORCED_CONFIRM_OVERRIDE",
        actor_role="staffing_manager",
        payload={
            "request_id": request_id,
            "forced_staff_approval": True,
            "forced_al_approval": True,
            "overridden_pending_allocation_ids": [aid],
            "note": "Staffing Manager directly assigned an open slot without prior specialist or AL approval.",
        },
    )
    event_bus.publish(
        "replacement_confirmed",
        {"allocation_id": aid, "request_id": request_id, "request_status": new_req_status},
    )
    return {
        "allocation_id": aid,
        "status": "confirmed",
        "staff_approval_status": "pending",
        "al_approval_status": "bypassed_by_sm",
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
    if (
        evaluated.intent != "change_of_plan"
        or evaluated.overall_status != "ready_for_replan"
        or not evaluated.actions
    ):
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
    # Keep results in the caller's order even when execution has to be reordered.
    action_results = [{"action_type": a.action_type, "status": "applied"} for a in evaluated.actions]
    ordered_actions = sorted(enumerate(evaluated.actions), key=lambda item: _PRIORITY[item[1].action_type])
    blocked = 0
    for index, act in ordered_actions:
        reason = ACTION_HANDLERS[act.action_type](ctx, act)
        if reason:
            blocked += 1
            action_results[index].update(status="blocked", reason=reason)
    did_apply = blocked < len(action_results)
    status = "blocked" if not did_apply else "partial" if blocked else "applied"

    # Resolve replacement candidates only after every action has run. The same
    # coverage query powers the manager's drawer and this internal summary.
    for rid, option in ctx.replan_options.items():
        if option.get("status") != "partial":
            continue
        req = conn.execute(
            """SELECT sr.*, p.customer_name FROM staffing_requests sr JOIN projects p ON p.id=sr.project_id
               WHERE sr.id=? AND sr.status='partial'""", (rid,),
        ).fetchone()
        if req is None:
            continue
        replacements = []
        for window in _partial_windows(conn, req):
            replacement = _match_partial_window(conn, req, window)
            replacements.append({
                "mode": "midflight_slot_replacement",
                "slot_index": window["slot_index"],
                "cutover_date": window["cutover_date"],
                "end_date": window["end_date"],
                "allocated_fte": window["allocated_fte"],
                "outgoing_person": window["outgoing_person_name"],
                "preserved_alloc_ids": evaluated.preserved_alloc_ids,
                "replacement_candidates": replacement["candidates"],
            })
        option.update(replacements[0])
        if len(replacements) > 1:
            option["replacements"] = replacements

    log_activity(
        conn,
        entity_type="project",
        entity_id=project_id,
        event_type=f"CUTOVER_{status.upper()}",
        actor_role="system",
        payload={
            "action_results": action_results,
            "cutover_date": cutover_d.isoformat(),
            "timing_regime": evaluated.timing_regime,
            "completed_ids": ctx.completed_ids,
            "released_ids": ctx.released_ids,
            "upgrade_check": evaluated.upgrade_opportunity_check,
        },
    )
    if did_apply:
        event_bus.publish(
            "change_of_plan_applied",
            {"project_id": project_id, "cutover_date": cutover_d.isoformat(),
             "timing_regime": evaluated.timing_regime, "status": status},
        )
    return {
        "applied": did_apply,
        "status": status,
        "action_results": action_results,
        "timing_regime": evaluated.timing_regime,
        "cutover_date": cutover_d.isoformat(),
        "completed_allocation_ids": ctx.completed_ids,
        "released_allocation_ids": ctx.released_ids,
        "preserved_allocation_ids": evaluated.preserved_alloc_ids,
        "requires_handover_brief": evaluated.requires_handover_brief,
        "upgrade_opportunity_check": evaluated.upgrade_opportunity_check,
        "replan_options": ctx.replan_options,
    }

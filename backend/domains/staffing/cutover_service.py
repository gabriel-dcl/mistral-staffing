"""Staffing R7 Cutover, Mid-Flight Replacement & Change-of-Plan Execution Service.

Enforces:
- R7 Past Immutability: mid-flight cutover freezes realized past `[start, cutover - 1d]` as `completed`
  and creates a lineage-linked `released` (or updated `confirmed`) future record.
- R5 Zero Overbooking on mid-flight replacements, FTE raises, and workshop reschedules.
- Proper `role_in_slot` labeling: `'relay_incoming'` (with `is_handover_overlap=1`) for true mid-flight
  replacements vs `'primary'` (`is_handover_overlap=0`) for new headcount expansion slots.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import uuid
from typing import Any

from backend.core.db import ensure_skill_id, log_activity
from backend.core.events import event_bus
from backend.core.exceptions import ConflictError, DomainValidationError, NotFoundError
from backend.core.taxonomy import CANONICAL_SKILL_SLUGS
from backend.domains.staffing.matcher import match_candidates_for_request
from backend.domains.staffing.plan_b import generate_staffing_plans
from backend.domains.staffing.plan_service import (
    _close_open_alerts_for_request,
    _restore_request_status_after_proposal_cleared,
    _supersede_competing_soft_holds_for_confirmed,
    _supersede_request_active_plans,
)
from backend.domains.staffing.schemas import EvaluatedChangeOfPlanResult
from backend.domains.talent.capacity import compute_person_window_availability, parse_date

_VALID_TIME_OFF_REASONS = frozenset({"pto", "sick", "training", "unavailable"})


def _normalize_time_off_reason(raw: str | None) -> str:
    """Map free-text or enum unavailability reason safely into schema.sql's CHECK constraint."""
    if not raw:
        return "unavailable"
    low = raw.strip().lower()
    if low in _VALID_TIME_OFF_REASONS:
        return low
    if any(k in low for k in ("pto", "vacation", "holiday", "congé", "conge", "leave")):
        return "pto"
    if any(k in low for k in ("sick", "medical", "ill", "malad", "hospital")):
        return "sick"
    if any(k in low for k in ("train", "formation", "certif")):
        return "training"
    return "unavailable"


def _insert_cutover_lineage_allocation(
    conn: sqlite3.Connection,
    alloc: sqlite3.Row,
    *,
    start_date: str,
    end_date: str,
    status: str,
    allocated_fte: float | None = None,
) -> str:
    """Insert a lineage-linked split allocation (`cutover_from_allocation_id = alloc['id']`)."""
    new_id = f"ALLOC-{uuid.uuid4().hex[:6].upper()}"
    conn.execute(
        """
        INSERT INTO allocations (
            id, request_id, plan_id, slot_index, person_id, start_date, end_date,
            allocated_fte, adhoc_hours, role_in_slot, status, staff_approval_status,
            cutover_from_allocation_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            new_id,
            alloc["request_id"],
            alloc["plan_id"],
            alloc["slot_index"],
            alloc["person_id"],
            start_date,
            end_date,
            allocated_fte if allocated_fte is not None else alloc["allocated_fte"],
            alloc["adhoc_hours"],
            alloc["role_in_slot"],
            status,
            alloc["staff_approval_status"],
            alloc["id"],
        ),
    )
    return new_id


def _find_replacement_candidates_for_window(
    conn: sqlite3.Connection,
    request_id: str,
    *,
    start_date: dt.date,
    end_date: dt.date,
    work_mode: str,
    exclude_person_ids: set[str],
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Unified replacement candidate search over `[start_date, end_date]` (cross-region only if remote_ok)."""
    local_repl = match_candidates_for_request(
        conn, request_id, override_start_date=start_date, override_end_date=end_date, allow_cross_region=False
    )
    xr_repl = (
        match_candidates_for_request(
            conn, request_id, override_start_date=start_date, override_end_date=end_date, allow_cross_region=True
        )
        if work_mode == "remote_ok"
        else []
    )
    seen: set[str] = set()
    candidates: list[dict[str, Any]] = []
    for cand in local_repl + xr_repl:
        if cand.person_id in exclude_person_ids or cand.person_id in seen or cand.availability_status != "full":
            continue
        seen.add(cand.person_id)
        candidates.append(cand.to_dict())
        if len(candidates) >= limit:
            break
    return candidates


def _r7_release_or_split_allocation(
    conn: sqlite3.Connection,
    alloc: sqlite3.Row,
    *,
    cutover_d: dt.date,
    day_before: str,
    now_iso: str,
    completed_ids: list[str],
    released_ids: list[str],
) -> None:
    """Apply R7 immutability: pre-cutover -> 'released'; mid-flight -> freeze past 'completed' + lineage 'released'."""
    a_s, a_e = parse_date(alloc["start_date"]), parse_date(alloc["end_date"])
    if alloc["status"] == "proposed" or a_s >= cutover_d:
        conn.execute(
            "UPDATE allocations SET status = 'released', updated_at = ? WHERE id = ?",
            (now_iso, alloc["id"]),
        )
        released_ids.append(str(alloc["id"]))
    elif a_e >= cutover_d:
        conn.execute(
            "UPDATE allocations SET end_date = ?, status = 'completed', updated_at = ? WHERE id = ?",
            (day_before, now_iso, alloc["id"]),
        )
        completed_ids.append(str(alloc["id"]))
        rel_id = _insert_cutover_lineage_allocation(
            conn, alloc, start_date=cutover_d.isoformat(), end_date=str(alloc["end_date"]), status="released"
        )
        released_ids.append(rel_id)
    else:
        conn.execute(
            "UPDATE allocations SET status = 'completed', updated_at = ? WHERE id = ?",
            (now_iso, alloc["id"]),
        )
        completed_ids.append(str(alloc["id"]))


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

    released_rows = conn.execute(
        """
        SELECT a.*, p.full_name AS person_name
        FROM allocations a JOIN people p ON p.id = a.person_id
        WHERE a.request_id = ? AND a.status = 'released'
        ORDER BY a.updated_at DESC, a.start_date ASC
        """,
        (request_id,),
    ).fetchall()
    for rel in released_rows:
        already_covered = conn.execute(
            """
            SELECT 1 FROM allocations
            WHERE request_id = ? AND slot_index = ? AND status = 'confirmed'
              AND start_date <= ? AND end_date >= ?
            LIMIT 1
            """,
            (request_id, rel["slot_index"], rel["start_date"], rel["end_date"]),
        ).fetchone()
        if not already_covered:
            return {
                "request_id": request_id,
                "customer_name": str(req["customer_name"]),
                "slot_index": int(rel["slot_index"]),
                "cutover_date": str(rel["start_date"]),
                "end_date": str(rel["end_date"]),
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
    headcount = int(req["headcount_needed"] or 1)
    missing_slot = next((idx for idx in range(1, headcount + 1) if idx not in confirmed_slots), headcount)
    start_s = str(req["start_date"] or dt.date.today().isoformat())
    end_s = str(req["end_date"] or start_s)
    return {
        "request_id": request_id,
        "customer_name": str(req["customer_name"]),
        "slot_index": missing_slot,
        "cutover_date": start_s,
        "end_date": end_s,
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
            p_name = str(person_row["full_name"])
            raise ConflictError(
                f"R5 Overbooking blocked: {p_name} only has {int(av.min_free_fte * 100)}% free FTE "
                f"for {start_date} -> {end_date} (requested {int(allocated_fte * 100)}%)."
            )

    # Distinguish true mid-flight replacement (relay handover on an existing slot) vs new headcount expansion slot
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
    """Execute a validated T2 Change of Plan against SQLite with strict R7 past immutability!"""
    if evaluated.overall_status != "ready_for_replan" or not evaluated.actions:
        return {
            "applied": False,
            "status": evaluated.overall_status,
            "cutover_date": evaluated.cutover_date,
            "replan_options": {},
        }

    now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    cutover_d = parse_date(evaluated.cutover_date) if evaluated.cutover_date else reference_date
    day_before = (cutover_d - dt.timedelta(days=1)).isoformat()

    completed_ids: list[str] = []
    released_ids: list[str] = []
    replan_options: dict[str, Any] = {}

    for act in evaluated.actions:
        if act.action_type in ("cancel_project", "cancel_request"):
            if act.action_type == "cancel_project":
                conn.execute(
                    "UPDATE projects SET commercial_stage = 'cancelled', updated_at = ? WHERE id = ?",
                    (now_iso, project_id),
                )
                req_rows = conn.execute(
                    "SELECT id FROM staffing_requests WHERE project_id = ?", (project_id,)
                ).fetchall()
            else:
                req_rows = (
                    conn.execute(
                        "SELECT id FROM staffing_requests WHERE id = ? AND project_id = ?",
                        (act.target_req_id, project_id),
                    ).fetchall()
                    if act.target_req_id
                    else []
                )
            for rr in req_rows:
                rid = str(rr["id"])
                allocs = conn.execute(
                    "SELECT * FROM allocations WHERE request_id = ? AND status IN ('confirmed', 'proposed')",
                    (rid,),
                ).fetchall()
                for a in allocs:
                    _r7_release_or_split_allocation(
                        conn,
                        a,
                        cutover_d=cutover_d,
                        day_before=day_before,
                        now_iso=now_iso,
                        completed_ids=completed_ids,
                        released_ids=released_ids,
                    )
                _supersede_request_active_plans(conn, rid, now_iso)
                conn.execute(
                    "UPDATE staffing_requests SET status = 'cancelled', updated_at = ? WHERE id = ?",
                    (now_iso, rid),
                )
                _close_open_alerts_for_request(conn, rid, "Request cancelled via change of plan")

        elif act.action_type == "replace_specialist" and act.target_person_name:
            if act.target_req_id:
                target_allocs = conn.execute(
                    """
                    SELECT a.*, sr.work_mode FROM allocations a
                    JOIN people p ON p.id = a.person_id
                    JOIN staffing_requests sr ON sr.id = a.request_id
                    WHERE sr.project_id = ? AND a.request_id = ?
                      AND LOWER(p.full_name) = LOWER(?)
                      AND a.status IN ('confirmed', 'proposed')
                    """,
                    (project_id, act.target_req_id, act.target_person_name),
                ).fetchall()
            else:
                target_allocs = conn.execute(
                    """
                    SELECT a.*, sr.work_mode FROM allocations a
                    JOIN people p ON p.id = a.person_id
                    JOIN staffing_requests sr ON sr.id = a.request_id
                    WHERE sr.project_id = ?
                      AND LOWER(p.full_name) = LOWER(?)
                      AND a.status IN ('confirmed', 'proposed')
                    """,
                    (project_id, act.target_person_name),
                ).fetchall()
            unavail_reason = _normalize_time_off_reason(act.reason_summary)
            for a in target_allocs:
                a_s, a_e = parse_date(a["start_date"]), parse_date(a["end_date"])
                if a_e < cutover_d:
                    conn.execute(
                        "UPDATE allocations SET status = 'completed', updated_at = ? WHERE id = ?",
                        (now_iso, a["id"]),
                    )
                    completed_ids.append(str(a["id"]))
                    continue

                eff_cutover_d = max(cutover_d, a_s)
                conn.execute(
                    """
                    INSERT INTO time_off (id, person_id, start_date, end_date, fte_unavailable, reason)
                    VALUES (?, ?, ?, ?, 1.0, ?)
                    """,
                    (
                        f"TO-{uuid.uuid4().hex[:6].upper()}",
                        a["person_id"],
                        eff_cutover_d.isoformat(),
                        a["end_date"],
                        unavail_reason,
                    ),
                )

                if str(a["status"]) == "proposed":
                    _supersede_request_active_plans(conn, str(a["request_id"]), now_iso)
                    released_ids.append(str(a["id"]))
                    _restore_request_status_after_proposal_cleared(conn, str(a["request_id"]), now_iso)
                    replan_options[str(a["request_id"])] = generate_staffing_plans(conn, str(a["request_id"]))
                    continue

                if a_s < cutover_d <= a_e:
                    conn.execute(
                        "UPDATE allocations SET end_date = ?, status = 'completed', updated_at = ? WHERE id = ?",
                        (day_before, now_iso, a["id"]),
                    )
                    completed_ids.append(str(a["id"]))
                    rel_id = _insert_cutover_lineage_allocation(
                        conn, a, start_date=cutover_d.isoformat(), end_date=str(a["end_date"]), status="released"
                    )
                    released_ids.append(rel_id)
                else:
                    conn.execute(
                        "UPDATE allocations SET status = 'released', updated_at = ? WHERE id = ?",
                        (now_iso, a["id"]),
                    )
                    released_ids.append(str(a["id"]))

                continuing_pids = {
                    str(r["person_id"])
                    for r in conn.execute(
                        "SELECT person_id FROM allocations WHERE request_id = ? AND status = 'confirmed'",
                        (a["request_id"],),
                    ).fetchall()
                }
                continuing_pids.add(str(a["person_id"]))
                repl_list = _find_replacement_candidates_for_window(
                    conn,
                    str(a["request_id"]),
                    start_date=eff_cutover_d,
                    end_date=a_e,
                    work_mode=str(a["work_mode"] or ""),
                    exclude_person_ids=continuing_pids,
                    limit=10,
                )

                conn.execute(
                    "UPDATE staffing_requests SET status = 'partial', updated_at = ? WHERE id = ?",
                    (now_iso, a["request_id"]),
                )
                replan_options[str(a["request_id"])] = {
                    "mode": "midflight_slot_replacement",
                    "slot_index": int(a["slot_index"]),
                    "cutover_date": eff_cutover_d.isoformat(),
                    "end_date": a["end_date"],
                    "allocated_fte": float(a["allocated_fte"]),
                    "outgoing_person": act.target_person_name,
                    "preserved_alloc_ids": evaluated.preserved_alloc_ids,
                    "replacement_candidates": repl_list,
                }

        elif act.action_type in ("shift_dates", "extend_end_date", "shorten_end_date") and act.target_req_id:
            req_status_row = conn.execute(
                "SELECT status FROM staffing_requests WHERE id = ?", (act.target_req_id,)
            ).fetchone()
            was_proposed = bool(req_status_row and str(req_status_row["status"]) == "proposed")
            if act.new_start_date:
                conn.execute(
                    "UPDATE staffing_requests SET start_date = ?, updated_at = ? WHERE id = ?",
                    (act.new_start_date, now_iso, act.target_req_id),
                )
            if act.new_end_date:
                conn.execute(
                    "UPDATE staffing_requests SET end_date = ?, updated_at = ? WHERE id = ?",
                    (act.new_end_date, now_iso, act.target_req_id),
                )
            if was_proposed:
                _supersede_request_active_plans(conn, act.target_req_id, now_iso)
                _restore_request_status_after_proposal_cleared(conn, act.target_req_id, now_iso)
            elif act.action_type == "shorten_end_date" and act.new_end_date:
                raw_new_end_d = parse_date(act.new_end_date)
                min_safe_end_d = reference_date - dt.timedelta(days=1)
                eff_new_end_d = max(raw_new_end_d, min_safe_end_d)
                eff_new_end_iso = eff_new_end_d.isoformat()
                next_day_iso = (eff_new_end_d + dt.timedelta(days=1)).isoformat()
                allocs_trim = conn.execute(
                    "SELECT * FROM allocations WHERE request_id = ? AND status = 'confirmed'",
                    (act.target_req_id,),
                ).fetchall()
                for a in allocs_trim:
                    a_s, a_e = parse_date(a["start_date"]), parse_date(a["end_date"])
                    if a_e > eff_new_end_d:
                        if a_s > eff_new_end_d:
                            conn.execute(
                                "UPDATE allocations SET status = 'released', updated_at = ? WHERE id = ?",
                                (now_iso, a["id"]),
                            )
                            released_ids.append(str(a["id"]))
                        else:
                            conn.execute(
                                "UPDATE allocations SET end_date = ?, updated_at = ? WHERE id = ?",
                                (eff_new_end_iso, now_iso, a["id"]),
                            )
                            rel_id = _insert_cutover_lineage_allocation(
                                conn, a, start_date=next_day_iso, end_date=str(a["end_date"]), status="released"
                            )
                            released_ids.append(rel_id)
            replan_options[act.target_req_id] = generate_staffing_plans(
                conn, act.target_req_id, is_upgrade_rescan=evaluated.upgrade_opportunity_check
            )

        elif act.action_type == "change_contract_value" and act.new_contract_value_usd is not None:
            conn.execute(
                "UPDATE projects SET contract_value_usd = ?, updated_at = ? WHERE id = ?",
                (act.new_contract_value_usd, now_iso, project_id),
            )

        elif act.action_type == "change_headcount" and act.target_req_id and act.new_headcount is not None:
            new_hc = int(act.new_headcount)
            cur_req = conn.execute(
                "SELECT status FROM staffing_requests WHERE id = ?", (act.target_req_id,)
            ).fetchone()
            conn.execute(
                "UPDATE staffing_requests SET headcount_needed = ?, updated_at = ? WHERE id = ?",
                (new_hc, now_iso, act.target_req_id),
            )
            confirmed_slots = int(
                conn.execute(
                    "SELECT COUNT(DISTINCT slot_index) FROM allocations WHERE request_id = ? AND status = 'confirmed'",
                    (act.target_req_id,),
                ).fetchone()[0]
            )
            if confirmed_slots == 0:
                if cur_req and str(cur_req["status"]) == "proposed":
                    _supersede_request_active_plans(conn, act.target_req_id, now_iso)
                    conn.execute(
                        "UPDATE staffing_requests SET status = 'ready', updated_at = ? WHERE id = ?",
                        (now_iso, act.target_req_id),
                    )
                replan_options[act.target_req_id] = generate_staffing_plans(conn, act.target_req_id)
            elif new_hc > confirmed_slots:
                conn.execute(
                    "UPDATE staffing_requests SET status = 'partial', updated_at = ? WHERE id = ?",
                    (now_iso, act.target_req_id),
                )
                replan_options[act.target_req_id] = generate_staffing_plans(conn, act.target_req_id)
            else:
                if new_hc < confirmed_slots:
                    excess = conn.execute(
                        """
                        SELECT * FROM allocations
                        WHERE request_id = ? AND status IN ('confirmed', 'proposed') AND slot_index > ?
                        ORDER BY slot_index DESC
                        """,
                        (act.target_req_id, new_hc),
                    ).fetchall()
                    for a in excess:
                        _r7_release_or_split_allocation(
                            conn,
                            a,
                            cutover_d=cutover_d,
                            day_before=day_before,
                            now_iso=now_iso,
                            completed_ids=completed_ids,
                            released_ids=released_ids,
                        )
                if cur_req and str(cur_req["status"]) == "partial":
                    conn.execute(
                        "UPDATE staffing_requests SET status = 'confirmed', updated_at = ? WHERE id = ?",
                        (now_iso, act.target_req_id),
                    )

        elif act.action_type == "change_fte" and act.target_req_id and act.new_fte is not None:
            new_fte_val = float(act.new_fte)
            req_meta = conn.execute(
                "SELECT headcount_needed, status FROM staffing_requests WHERE id = ?", (act.target_req_id,)
            ).fetchone()
            if not act.target_person_name or (req_meta and int(req_meta["headcount_needed"] or 1) <= 1):
                conn.execute(
                    "UPDATE staffing_requests SET fte_per_slot = ?, updated_at = ? WHERE id = ?",
                    (new_fte_val, now_iso, act.target_req_id),
                )
            fte_cut = parse_date(act.cutover_date) if act.cutover_date else cutover_d
            fte_day_before = (fte_cut - dt.timedelta(days=1)).isoformat()
            if act.target_person_name:
                target_allocs = conn.execute(
                    """
                    SELECT a.* FROM allocations a
                    JOIN people p ON p.id = a.person_id
                    WHERE a.request_id = ? AND LOWER(p.full_name) = LOWER(?) AND a.status IN ('confirmed', 'proposed')
                    """,
                    (act.target_req_id, act.target_person_name),
                ).fetchall()
            else:
                target_allocs = conn.execute(
                    "SELECT * FROM allocations WHERE request_id = ? AND status IN ('confirmed', 'proposed')",
                    (act.target_req_id,),
                ).fetchall()
            r5_fte_blocked: list[str] = []
            for a in target_allocs:
                a_s, a_e = parse_date(a["start_date"]), parse_date(a["end_date"])
                old_fte = float(a["allocated_fte"] or 0.0)
                if a["status"] == "confirmed" and new_fte_val > old_fte and a_e >= fte_cut:
                    eff_s = max(a_s, fte_cut)
                    av = compute_person_window_availability(
                        conn, str(a["person_id"]), eff_s, a_e, exclude_request_id=act.target_req_id
                    )
                    if av.min_free_fte + 1e-6 < new_fte_val:
                        r5_fte_blocked.append(str(a["id"]))
                        continue
                if a["status"] == "proposed" or a_s >= fte_cut:
                    conn.execute(
                        "UPDATE allocations SET allocated_fte = ?, updated_at = ? WHERE id = ?",
                        (new_fte_val, now_iso, a["id"]),
                    )
                elif a_s < fte_cut <= a_e:
                    conn.execute(
                        "UPDATE allocations SET end_date = ?, status = 'completed', updated_at = ? WHERE id = ?",
                        (fte_day_before, now_iso, a["id"]),
                    )
                    completed_ids.append(str(a["id"]))
                    _insert_cutover_lineage_allocation(
                        conn,
                        a,
                        start_date=fte_cut.isoformat(),
                        end_date=str(a["end_date"]),
                        status="confirmed",
                        allocated_fte=new_fte_val,
                    )
            if r5_fte_blocked:
                replan_options[act.target_req_id] = {
                    **generate_staffing_plans(conn, act.target_req_id),
                    "fte_raise_blocked_r5": r5_fte_blocked,
                }

        elif act.action_type == "change_skills" and act.target_req_id and act.added_skills:
            cur_row = conn.execute(
                "SELECT status, skills_summary, search_expansion_json FROM staffing_requests WHERE id = ?",
                (act.target_req_id,),
            ).fetchone()
            exp = json.loads((cur_row["search_expansion_json"] if cur_row else None) or "{}")
            explicit_prim = list(exp.get("explicit_primary_skills", []))
            emerging_list = list(exp.get("emerging_skills", []))

            for raw_sk in act.added_skills:
                sk = raw_sk.strip().lower().replace("-", "_").replace(" ", "_")
                if not sk:
                    continue
                if sk in CANONICAL_SKILL_SLUGS:
                    sk_id = ensure_skill_id(conn, sk)
                    conn.execute(
                        "INSERT OR IGNORE INTO request_skills (request_id, skill_id, requirement_type, weight) VALUES (?, ?, 'must_have', 1.5)",
                        (act.target_req_id, sk_id),
                    )
                    if sk not in explicit_prim:
                        explicit_prim.append(sk)
                else:
                    if sk not in emerging_list:
                        emerging_list.append(sk)

            exp["explicit_primary_skills"] = explicit_prim
            exp["emerging_skills"] = emerging_list
            merged_sk = ", ".join(
                dict.fromkeys(
                    [s.strip() for s in str((cur_row["skills_summary"] if cur_row else "") or "").split(",") if s.strip()]
                    + [s.strip().lower().replace("-", "_").replace(" ", "_") for s in act.added_skills if s.strip()]
                )
            )
            conn.execute(
                "UPDATE staffing_requests SET skills_summary = ?, search_expansion_json = ?, updated_at = ? WHERE id = ?",
                (merged_sk, json.dumps(exp, ensure_ascii=False), now_iso, act.target_req_id),
            )
            if cur_row and str(cur_row["status"]) == "proposed":
                _supersede_request_active_plans(conn, act.target_req_id, now_iso)
                _restore_request_status_after_proposal_cleared(conn, act.target_req_id, now_iso)
            replan_options[act.target_req_id] = generate_staffing_plans(conn, act.target_req_id)

        elif act.action_type == "convert_request_kind" and act.target_req_id and act.new_kind:
            old_allocs = conn.execute(
                "SELECT * FROM allocations WHERE request_id = ? AND status IN ('confirmed', 'proposed')",
                (act.target_req_id,),
            ).fetchall()
            for a in old_allocs:
                _r7_release_or_split_allocation(
                    conn,
                    a,
                    cutover_d=cutover_d,
                    day_before=day_before,
                    now_iso=now_iso,
                    completed_ids=completed_ids,
                    released_ids=released_ids,
                )
            _supersede_request_active_plans(conn, act.target_req_id, now_iso)
            new_start = act.new_start_date or (act.new_workshop_datetime_iso[:10] if act.new_workshop_datetime_iso else None)
            new_end = act.new_end_date or new_start
            new_ws = act.new_workshop_datetime_iso if act.new_kind == "workshop" else None
            new_fte_v = float(act.new_fte) if act.new_fte is not None else (0.0 if act.new_kind == "workshop" else 1.0)
            new_hrs = float(act.new_adhoc_hours) if act.new_adhoc_hours is not None else (1.0 if act.new_kind == "workshop" else 0.0)
            new_scope = act.new_commercial_scope or ("pre_sales" if act.new_kind in ("workshop", "scoping") else "customer_contract")

            conn.execute(
                """
                UPDATE staffing_requests
                SET kind = ?, commercial_scope = ?, fte_per_slot = ?, adhoc_hours = ?,
                    start_date = COALESCE(?, start_date), end_date = COALESCE(?, end_date),
                    workshop_datetime_utc = ?, status = 'ready', updated_at = ?
                WHERE id = ?
                """,
                (
                    act.new_kind, new_scope, new_fte_v, new_hrs,
                    new_start, new_end, new_ws, now_iso, act.target_req_id,
                ),
            )
            if act.new_work_mode:
                conn.execute(
                    "UPDATE staffing_requests SET work_mode = ?, updated_at = ? WHERE id = ?",
                    (act.new_work_mode, now_iso, act.target_req_id),
                )
                if act.new_work_mode == "remote_ok":
                    conn.execute(
                        "UPDATE staffing_requests SET city = NULL, updated_at = ? WHERE id = ?",
                        (now_iso, act.target_req_id),
                    )
            if act.new_city:
                conn.execute(
                    "UPDATE staffing_requests SET city = ?, updated_at = ? WHERE id = ?",
                    (act.new_city, now_iso, act.target_req_id),
                )
            replan_options[act.target_req_id] = generate_staffing_plans(conn, act.target_req_id)

        elif act.action_type == "change_work_mode_or_location" and act.target_req_id:
            cur_wm_row = conn.execute(
                "SELECT status, region FROM staffing_requests WHERE id = ?", (act.target_req_id,)
            ).fetchone()
            if act.new_work_mode:
                conn.execute(
                    "UPDATE staffing_requests SET work_mode = ?, updated_at = ? WHERE id = ?",
                    (act.new_work_mode, now_iso, act.target_req_id),
                )
                if act.new_work_mode == "remote_ok":
                    conn.execute(
                        "UPDATE staffing_requests SET city = NULL, updated_at = ? WHERE id = ?",
                        (now_iso, act.target_req_id),
                    )
            if act.new_region:
                region_changed = bool(cur_wm_row and str(cur_wm_row["region"] or "").upper() != act.new_region.upper())
                conn.execute(
                    "UPDATE staffing_requests SET region = ?, updated_at = ? WHERE id = ?",
                    (act.new_region, now_iso, act.target_req_id),
                )
                if region_changed and not act.new_city:
                    conn.execute(
                        "UPDATE staffing_requests SET city = NULL, updated_at = ? WHERE id = ?",
                        (now_iso, act.target_req_id),
                    )
            if act.new_city:
                conn.execute(
                    "UPDATE staffing_requests SET city = ?, updated_at = ? WHERE id = ?",
                    (act.new_city, now_iso, act.target_req_id),
                )
            if cur_wm_row and str(cur_wm_row["status"]) == "proposed":
                _supersede_request_active_plans(conn, act.target_req_id, now_iso)
                _restore_request_status_after_proposal_cleared(conn, act.target_req_id, now_iso)
            replan_options[act.target_req_id] = generate_staffing_plans(conn, act.target_req_id)

        elif act.action_type == "reschedule_workshop" and act.target_req_id and act.new_workshop_datetime_iso:
            new_day = act.new_workshop_datetime_iso[:10]
            ws_req = conn.execute(
                "SELECT status, work_mode, adhoc_hours FROM staffing_requests WHERE id = ?", (act.target_req_id,)
            ).fetchone()
            conn.execute(
                """
                UPDATE staffing_requests
                SET workshop_datetime_utc = ?, start_date = ?, end_date = ?, updated_at = ?
                WHERE id = ?
                """,
                (act.new_workshop_datetime_iso, new_day, new_day, now_iso, act.target_req_id),
            )
            ws_allocs = conn.execute(
                "SELECT * FROM allocations WHERE request_id = ? AND status IN ('confirmed', 'proposed')",
                (act.target_req_id,),
            ).fetchall()
            is_rem_ws = bool(ws_req and str(ws_req["work_mode"] or "remote_ok") == "remote_ok")
            ws_conflict = False
            for a in ws_allocs:
                av = compute_person_window_availability(
                    conn, str(a["person_id"]), new_day, new_day, exclude_request_id=act.target_req_id
                )
                p_meta = conn.execute("SELECT max_adhoc_hours_per_week FROM people WHERE id = ?", (a["person_id"],)).fetchone()
                max_ah = float(p_meta["max_adhoc_hours_per_week"] or 4.0) if p_meta else 4.0
                fte_a = float(a["allocated_fte"] or 0.0)
                if is_rem_ws and fte_a == 0.0:
                    if av.has_exclusive_focus_conflict or av.max_pto_fte >= 1.0 - 1e-6 or av.weekly_adhoc_hours + float(a["adhoc_hours"] or 0.0) > max_ah + 1e-6:
                        ws_conflict = True
                        break
                elif av.min_free_fte + 1e-6 < fte_a:
                    ws_conflict = True
                    break
            if ws_conflict:
                for a in ws_allocs:
                    conn.execute(
                        "UPDATE allocations SET status = 'released', updated_at = ? WHERE id = ?",
                        (now_iso, a["id"]),
                    )
                    released_ids.append(str(a["id"]))
                _supersede_request_active_plans(conn, act.target_req_id, now_iso)
                conn.execute(
                    "UPDATE staffing_requests SET status = 'ready', updated_at = ? WHERE id = ?",
                    (now_iso, act.target_req_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE allocations SET start_date = ?, end_date = ?, updated_at = ?
                    WHERE request_id = ? AND status IN ('confirmed', 'proposed')
                    """,
                    (new_day, new_day, now_iso, act.target_req_id),
                )
            replan_options[act.target_req_id] = generate_staffing_plans(conn, act.target_req_id)

        elif act.action_type == "toggle_exclusive_focus" and act.new_exclusive_focus is not None:
            ex_int = 1 if act.new_exclusive_focus else 0
            conn.execute(
                "UPDATE projects SET exclusive_focus = ?, updated_at = ? WHERE id = ?",
                (ex_int, now_iso, project_id),
            )
            if act.target_req_id:
                conn.execute(
                    "UPDATE staffing_requests SET exclusive_focus = ?, updated_at = ? WHERE id = ?",
                    (ex_int, now_iso, act.target_req_id),
                )
            else:
                conn.execute(
                    "UPDATE staffing_requests SET exclusive_focus = ?, updated_at = ? WHERE project_id = ?",
                    (ex_int, now_iso, project_id),
                )

    log_activity(
        conn,
        entity_type="project",
        entity_id=project_id,
        event_type="CUTOVER_APPLIED",
        actor_role="system",
        payload={
            "cutover_date": cutover_d.isoformat(),
            "timing_regime": evaluated.timing_regime,
            "completed_ids": completed_ids,
            "released_ids": released_ids,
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
        "completed_allocation_ids": completed_ids,
        "released_allocation_ids": released_ids,
        "preserved_allocation_ids": evaluated.preserved_alloc_ids,
        "requires_handover_brief": evaluated.requires_handover_brief,
        "upgrade_opportunity_check": evaluated.upgrade_opportunity_check,
        "replan_options": replan_options,
    }

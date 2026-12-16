"""Staffing Plan Lifecycle Service — Propose, AL Approval, Staff Check-in, Withdraw, Confirm, Escalate & Manual Patch.

Enforces:
- R2/R4/R5/PTO hard capacity invariants on confirmation (zero overbooking above 1.0 FTE)
- R5 Collision detection & surgical supersession of competing PROPOSED soft-holds
- Reactive specialist decline loop (auto-supersedes plan & returns request to SM queue)
- Clean manual PATCH updates for Staffing Manager / Account Lead UI editing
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
from backend.core.utils import (
    infer_region_from_city,
    normalize_city_name,
    normalize_slug,
    parse_iso_date,
)
from backend.domains.staffing.plan_b import generate_staffing_plans
from backend.domains.talent.capacity import (
    compute_person_window_availability,
    iter_working_days,
    parse_date,
)


def _supersede_request_active_plans(conn: sqlite3.Connection, request_id: str, now_iso: str) -> None:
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


def _restore_request_status_after_proposal_cleared(conn: sqlite3.Connection, request_id: str, now_iso: str) -> str:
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


def _close_open_alerts_for_request(conn: sqlite3.Connection, request_id: str, note: str) -> None:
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


def _supersede_competing_soft_holds_for_confirmed(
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
        _restore_request_status_after_proposal_cleared(conn, loser_req_id, now_iso)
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


def propose_plan_for_request(
    conn: sqlite3.Connection,
    *,
    request_id: str,
    plan_dict: dict[str, Any],
    send_to_al: bool = True,
    client_brief_draft: str | None = None,
) -> dict[str, Any]:
    """Persist a chosen nominal/Plan B option as PROPOSED soft-holds (R5) + notify Staff & AL."""
    now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    req = conn.execute("SELECT * FROM staffing_requests WHERE id = ?", (request_id,)).fetchone()
    if req is None:
        raise NotFoundError(f"Request not found: {request_id}")
    if str(req["status"]) in ("cancelled", "needs_info", "partial"):
        raise ConflictError(
            f"Cannot propose a full plan for request {request_id} in status '{req['status']}'."
        )
    slots = plan_dict.get("slots") or []
    if not slots:
        raise DomainValidationError("Cannot propose a plan with 0 slots.")

    plan_id = f"PLN-{uuid.uuid4().hex[:6].upper()}"
    strategy = str(plan_dict.get("strategy", "nominal"))

    # Supersede any previous draft/sent/proposed plans and soft-holds cleanly (including unconfirmed approved plans!)
    _supersede_request_active_plans(conn, request_id, now_iso)

    al_status = "sent_to_al" if send_to_al else "draft"
    conn.execute(
        """
        INSERT INTO staffing_plans (
            id, request_id, strategy, title, rationale_md,
            proposed_start_date, proposed_end_date, fit_score,
            client_brief_draft, al_approval_status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            plan_id,
            request_id,
            strategy,
            str(plan_dict.get("title", "Proposed Plan")),
            str(plan_dict.get("rationale_md", "")),
            plan_dict.get("proposed_start_date"),
            plan_dict.get("proposed_end_date"),
            float(plan_dict.get("fit_score", 0.0)),
            client_brief_draft,
            al_status,
        ),
    )

    collisions_detected: list[dict[str, Any]] = []
    alloc_ids: list[str] = []
    for slot in slots:
        aid = f"ALLOC-{uuid.uuid4().hex[:6].upper()}"
        alloc_ids.append(aid)
        pid = str(slot["person_id"])
        s_date = str(slot["start_date"])
        e_date = str(slot["end_date"])
        fte = float(slot.get("allocated_fte", 1.0))

        # Detect R5 PROPOSED collisions before inserting
        av = compute_person_window_availability(conn, pid, s_date, e_date, exclude_request_id=request_id)
        for col in av.proposed_collisions:
            c_info = {
                "person_id": pid,
                "person_name": slot.get("person_name"),
                "other_request_id": col.request_id,
                "other_customer": col.customer_name,
                "other_contract_value_usd": col.contract_value_usd,
                "overlap_window": f"{max(s_date, col.start_date)} -> {min(e_date, col.end_date)}",
            }
            collisions_detected.append(c_info)
            log_activity(
                conn,
                entity_type="allocation",
                entity_id=aid,
                event_type="COLLISION_DETECTED",
                actor_role="system",
                payload=c_info,
            )

        conn.execute(
            """
            INSERT INTO allocations (
                id, request_id, plan_id, slot_index, person_id,
                start_date, end_date, allocated_fte, adhoc_hours,
                role_in_slot, is_handover_overlap, status, staff_approval_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'proposed', 'pending')
            """,
            (
                aid,
                request_id,
                plan_id,
                int(slot.get("slot_index", 1)),
                pid,
                s_date,
                e_date,
                fte,
                float(slot.get("adhoc_hours", 0.0)),
                str(slot.get("role_in_slot", "primary")),
                1 if slot.get("is_handover_overlap") else 0,
            ),
        )

    conn.execute(
        """
        UPDATE staffing_requests
        SET status = 'proposed',
            first_proposed_at = COALESCE(first_proposed_at, ?),
            updated_at = ?
        WHERE id = ?
        """,
        (now_iso, now_iso, request_id),
    )
    log_activity(
        conn,
        entity_type="plan",
        entity_id=plan_id,
        event_type="PLAN_PROPOSED",
        actor_role="staffing_manager",
        payload={"request_id": request_id, "strategy": strategy, "collisions": len(collisions_detected)},
    )
    event_bus.publish("plan_proposed", {"plan_id": plan_id, "request_id": request_id, "collisions": collisions_detected})
    return {
        "plan_id": plan_id,
        "request_id": request_id,
        "allocation_ids": alloc_ids,
        "collisions_detected": collisions_detected,
        "al_approval_status": al_status,
    }


def decide_plan_by_account_lead(
    conn: sqlite3.Connection,
    *,
    plan_id: str,
    decision: str,  # "approved" | "rejected"
    reason: str | None = None,
) -> dict[str, Any]:
    """Record Account Lead approval or rejection of a proposed Plan B (Variant 1B negotiation loop)."""
    now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    plan = conn.execute("SELECT * FROM staffing_plans WHERE id = ?", (plan_id,)).fetchone()
    if plan is None:
        raise NotFoundError(f"Plan not found: {plan_id}")

    if decision not in ("approved", "rejected"):
        raise DomainValidationError("decision must be 'approved' or 'rejected'")
    if str(plan["al_approval_status"]) not in ("draft", "sent_to_al"):
        raise ConflictError(
            f"Plan {plan_id} is already '{plan['al_approval_status']}' and is no longer awaiting AL decision."
        )
    req_row = conn.execute("SELECT status FROM staffing_requests WHERE id = ?", (plan["request_id"],)).fetchone()
    if req_row is None or str(req_row["status"]) != "proposed":
        raise ConflictError(
            f"Plan {plan_id} cannot be decided because request status is '{req_row['status'] if req_row else 'missing'}'."
        )

    conn.execute(
        "UPDATE staffing_plans SET al_approval_status = ?, al_rejection_reason = ?, decided_at = ? WHERE id = ?",
        (decision, reason, now_iso, plan_id),
    )
    if decision == "rejected":
        # Release PROPOSED soft-holds cleanly so SM can immediately pivot to another Plan B
        conn.execute(
            "UPDATE allocations SET status = 'cancelled', updated_at = ? WHERE plan_id = ? AND status = 'proposed'",
            (now_iso, plan_id),
        )
        _restore_request_status_after_proposal_cleared(conn, str(plan["request_id"]), now_iso)
    elif decision == "approved" and plan["strategy"] == "date_shift":
        conn.execute(
            "UPDATE staffing_requests SET start_date = ?, end_date = ?, updated_at = ? WHERE id = ?",
            (plan["proposed_start_date"], plan["proposed_end_date"], now_iso, plan["request_id"]),
        )

    log_activity(
        conn,
        entity_type="plan",
        entity_id=plan_id,
        event_type=f"AL_PLAN_{decision.upper()}",
        actor_role="account_lead",
        payload={"reason": reason},
    )
    event_bus.publish("al_plan_decision", {"plan_id": plan_id, "request_id": plan["request_id"], "decision": decision})
    return {"plan_id": plan_id, "request_id": str(plan["request_id"]), "al_approval_status": decision, "reason": reason}


def respond_staff_checkin(
    conn: sqlite3.Connection,
    *,
    allocation_id: str,
    decision: str,  # "approved" | "declined_with_constraint"
    feedback: str | None = None,
) -> dict[str, Any]:
    """Specialist (Staffé) accepts or declines a PROPOSED allocation in their Inbox.

    Reactive Human-in-the-Loop Decline Loop:
    When a specialist declines (`declined_with_constraint`), the system immediately:
    1. Releases their soft-hold (`status='cancelled'`), keeping `staff_approval_status='declined_with_constraint'`
       and `staff_feedback` for Staffing Manager visibility (R9: private feedback is never leaked to AL/client).
    2. Supersedes the obsolete plan (`al_approval_status='superseded'`) and cancels any sibling proposed soft-holds
       on that plan so it cleanly leaves the Account Lead approval queue.
    3. Returns `staffing_requests.status = 'ready'` so it resurfaces in the Staffing Manager action queue.
    4. Runs deterministic replacement matching (auto-excluding declined specialists for this request) and publishes
       a live SSE notification so the Staffing Manager gets a 1-click replacement alert!
    """
    now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    alloc = conn.execute(
        """
        SELECT a.*, p.full_name AS person_name, pr.customer_name
        FROM allocations a
        JOIN people p ON p.id = a.person_id
        JOIN staffing_requests sr ON sr.id = a.request_id
        JOIN projects pr ON pr.id = sr.project_id
        WHERE a.id = ?
        """,
        (allocation_id,),
    ).fetchone()
    if alloc is None:
        raise NotFoundError(f"Allocation not found: {allocation_id}")
    if decision not in ("approved", "declined_with_constraint"):
        raise DomainValidationError("decision must be 'approved' or 'declined_with_constraint'")
    if str(alloc["status"]) != "proposed":
        raise ConflictError(
            f"Allocation {allocation_id} is no longer proposed (current status: {alloc['status']})."
        )

    request_id = str(alloc["request_id"])
    plan_id = str(alloc["plan_id"]) if alloc["plan_id"] else None
    person_id = str(alloc["person_id"])
    person_name = str(alloc["person_name"])
    customer_name = str(alloc["customer_name"])

    if decision == "approved":
        conn.execute(
            "UPDATE allocations SET staff_approval_status = ?, staff_feedback = ?, updated_at = ? WHERE id = ?",
            (decision, feedback, now_iso, allocation_id),
        )
        log_activity(
            conn,
            entity_type="allocation",
            entity_id=allocation_id,
            event_type="STAFF_APPROVED",
            actor_role="staff",
            payload={"person_id": person_id, "person_name": person_name, "feedback": feedback},
        )
        event_bus.publish(
            "staff_checkin_updated",
            {
                "allocation_id": allocation_id,
                "request_id": request_id,
                "plan_id": plan_id,
                "person_id": person_id,
                "person_name": person_name,
                "customer_name": customer_name,
                "decision": decision,
                "plan_superseded": False,
            },
        )
        return {
            "allocation_id": allocation_id,
            "request_id": request_id,
            "plan_id": plan_id,
            "person_id": person_id,
            "person_name": person_name,
            "staff_approval_status": decision,
            "feedback": feedback,
            "plan_superseded": False,
        }

    # --- Reactive Decline Loop (`declined_with_constraint`) ---
    conn.execute(
        """
        UPDATE allocations
        SET staff_approval_status = 'declined_with_constraint',
            staff_feedback = ?,
            status = 'cancelled',
            updated_at = ?
        WHERE id = ?
        """,
        (feedback, now_iso, allocation_id),
    )

    plan_superseded = False
    if plan_id:
        cur = conn.execute(
            """
            UPDATE staffing_plans
            SET al_approval_status = 'superseded',
                decided_at = COALESCE(decided_at, ?)
            WHERE id = ? AND al_approval_status IN ('draft', 'sent_to_al', 'approved')
            """,
            (now_iso, plan_id),
        )
        plan_superseded = cur.rowcount > 0
        conn.execute(
            "UPDATE allocations SET status = 'cancelled', updated_at = ? WHERE plan_id = ? AND status = 'proposed' AND id != ?",
            (now_iso, plan_id, allocation_id),
        )

    restored_status = _restore_request_status_after_proposal_cleared(conn, request_id, now_iso)
    replacement_preview = generate_staffing_plans(conn, request_id)
    rep_plans = replacement_preview.get("plans", [])
    top_replacement: dict[str, Any] | None = None
    if rep_plans:
        p0 = rep_plans[0]
        top_replacement = {
            "plan_id": p0["plan_id"],
            "strategy": p0["strategy"],
            "title": p0["title"],
            "fit_score": p0["fit_score"],
            "person_names": [str(s["person_name"]) for s in p0.get("slots", [])],
        }

    log_activity(
        conn,
        entity_type="allocation",
        entity_id=allocation_id,
        event_type="STAFF_DECLINED_WITH_CONSTRAINT",
        actor_role="staff",
        payload={
            "person_id": person_id,
            "person_name": person_name,
            "plan_id": plan_id,
            "feedback": feedback,
            "plan_superseded": plan_superseded,
            "replacement_plans_count": len(rep_plans),
            "is_unfilled": bool(replacement_preview.get("is_unfilled")),
        },
    )
    event_bus.publish(
        "staff_checkin_updated",
        {
            "allocation_id": allocation_id,
            "request_id": request_id,
            "plan_id": plan_id,
            "person_id": person_id,
            "person_name": person_name,
            "customer_name": customer_name,
            "decision": decision,
            "feedback": feedback,
            "plan_superseded": plan_superseded,
            "replacement_plans_count": len(rep_plans),
            "is_unfilled": bool(replacement_preview.get("is_unfilled")),
            "top_replacement": top_replacement,
        },
    )
    return {
        "allocation_id": allocation_id,
        "request_id": request_id,
        "plan_id": plan_id,
        "person_id": person_id,
        "person_name": person_name,
        "staff_approval_status": decision,
        "feedback": feedback,
        "plan_superseded": plan_superseded,
        "request_status": restored_status,
        "replacement_plans_count": len(rep_plans),
        "is_unfilled": bool(replacement_preview.get("is_unfilled")),
        "top_replacement": top_replacement,
    }


def withdraw_plan(
    conn: sqlite3.Connection,
    *,
    plan_id: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """Staffing Manager withdraws a PROPOSED plan (changes mind before confirm), freeing soft-holds & AL queue."""
    now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    plan = conn.execute("SELECT * FROM staffing_plans WHERE id = ?", (plan_id,)).fetchone()
    if plan is None:
        raise NotFoundError(f"Plan not found: {plan_id}")
    if str(plan["al_approval_status"]) in ("superseded", "rejected"):
        raise ConflictError(f"Plan {plan_id} is already {plan['al_approval_status']}.")

    allocs = conn.execute(
        "SELECT id FROM allocations WHERE plan_id = ? AND status = 'proposed'",
        (plan_id,),
    ).fetchall()
    if not allocs:
        raise ConflictError(f"Plan {plan_id} has no active proposed allocations to withdraw.")

    note = (reason or "").strip() or "Withdrawn by Staffing Manager"
    conn.execute(
        """
        UPDATE staffing_plans
        SET al_approval_status = 'superseded',
            al_rejection_reason = COALESCE(al_rejection_reason, ?),
            decided_at = COALESCE(decided_at, ?)
        WHERE id = ?
        """,
        (note, now_iso, plan_id),
    )
    conn.execute(
        "UPDATE allocations SET status = 'cancelled', updated_at = ? WHERE plan_id = ? AND status = 'proposed'",
        (now_iso, plan_id),
    )
    restored_status = _restore_request_status_after_proposal_cleared(conn, str(plan["request_id"]), now_iso)
    log_activity(
        conn,
        entity_type="plan",
        entity_id=plan_id,
        event_type="SM_PLAN_WITHDRAWN",
        actor_role="staffing_manager",
        payload={"request_id": str(plan["request_id"]), "reason": note, "cancelled_count": len(allocs)},
    )
    event_bus.publish(
        "plan_withdrawn",
        {"plan_id": plan_id, "request_id": str(plan["request_id"]), "reason": note},
    )
    return {
        "plan_id": plan_id,
        "request_id": str(plan["request_id"]),
        "al_approval_status": "superseded",
        "request_status": restored_status,
        "cancelled_allocation_ids": [str(a["id"]) for a in allocs],
        "reason": note,
    }


def confirm_plan(
    conn: sqlite3.Connection,
    *,
    plan_id: str,
    force_staff_approval: bool = False,
) -> dict[str, Any]:
    """Confirm a PROPOSED plan into CONFIRMED allocations while enforcing R5 zero-overbooking!"""
    now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    plan = conn.execute("SELECT * FROM staffing_plans WHERE id = ?", (plan_id,)).fetchone()
    if plan is None:
        raise NotFoundError(f"Plan not found: {plan_id}")

    if str(plan["al_approval_status"]) in ("superseded", "rejected"):
        raise ConflictError(
            f"Cannot confirm plan {plan_id}: plan is {plan['al_approval_status']}."
        )

    declined_slots = conn.execute(
        """
        SELECT p.full_name, a.staff_feedback
        FROM allocations a JOIN people p ON p.id = a.person_id
        WHERE a.plan_id = ? AND a.staff_approval_status = 'declined_with_constraint'
        """,
        (plan_id,),
    ).fetchall()
    if declined_slots:
        names = ", ".join(str(r["full_name"]) for r in declined_slots)
        raise ConflictError(
            f"Cannot confirm plan {plan_id}: specialist(s) declined ({names}). Match and propose a replacement."
        )

    req = conn.execute("SELECT * FROM staffing_requests WHERE id = ?", (plan["request_id"],)).fetchone()
    if req is None:
        raise NotFoundError(f"Request not found: {plan['request_id']}")
    if str(req["status"]) == "cancelled":
        raise ConflictError(f"Cannot confirm plan {plan_id}: request {req['id']} is cancelled.")

    allocs = conn.execute(
        "SELECT * FROM allocations WHERE plan_id = ? AND status = 'proposed'",
        (plan_id,),
    ).fetchall()
    if not allocs:
        raise ConflictError("No proposed allocations found for this plan.")

    # Block confirming any specialist who previously declined THIS request on an earlier plan
    plan_person_ids = {str(a["person_id"]) for a in allocs}
    prior_declined = conn.execute(
        """
        SELECT DISTINCT p.full_name, a.person_id
        FROM allocations a JOIN people p ON p.id = a.person_id
        WHERE a.request_id = ? AND a.staff_approval_status = 'declined_with_constraint'
        """,
        (req["id"],),
    ).fetchall()
    reproposed_declined = [str(r["full_name"]) for r in prior_declined if str(r["person_id"]) in plan_person_ids]
    if reproposed_declined:
        raise ConflictError(
            f"Cannot confirm plan {plan_id}: specialist(s) already declined this request ({', '.join(reproposed_declined)})."
        )

    # Full R2 / R4 / R5 / PTO Hard Checks + intra-plan same-person FTE aggregation!
    is_remote_ws = req["kind"] == "workshop" and req["work_mode"] == "remote_ok"
    intra_plan_daily_fte: dict[tuple[str, dt.date], float] = {}
    for a in allocs:
        pid = str(a["person_id"])
        fte_a = float(a["allocated_fte"] or 0.0)
        adhoc_a = float(a["adhoc_hours"] or 0.0)
        p_meta = conn.execute(
            "SELECT full_name, max_adhoc_hours_per_week FROM people WHERE id = ?", (pid,)
        ).fetchone()
        p_name = str(p_meta["full_name"]) if p_meta else pid
        max_adhoc = float(p_meta["max_adhoc_hours_per_week"] or 4.0) if p_meta else 4.0

        av = compute_person_window_availability(
            conn, pid, str(a["start_date"]), str(a["end_date"]), exclude_request_id=str(req["id"])
        )
        if is_remote_ws and fte_a == 0.0:
            if av.has_exclusive_focus_conflict:
                raise ConflictError(
                    f"R2 Exclusive Focus blocked: {p_name} is assigned to a war-room exclusive engagement during {a['start_date']} -> {a['end_date']}."
                )
            if av.max_pto_fte >= 1.0 - 1e-6:
                raise ConflictError(
                    f"PTO blocked: {p_name} is on full-day time off during {a['start_date']} -> {a['end_date']}."
                )
            if av.weekly_adhoc_hours + adhoc_a > max_adhoc + 1e-6:
                raise ConflictError(
                    f"R4 Ad-hoc cap blocked: {p_name} would exceed {max_adhoc:.1f}h/week ad-hoc limit."
                )
        elif fte_a > 0.0:
            if av.min_free_fte + 1e-6 < fte_a:
                raise ConflictError(
                    f"R5 Overbooking blocked: {p_name} only has {int(av.min_free_fte * 100)}% free FTE "
                    f"for {a['start_date']} -> {a['end_date']} (requested {int(fte_a * 100)}%)."
                )
            for wd in iter_working_days(parse_date(a["start_date"]), parse_date(a["end_date"])):
                key = (pid, wd)
                intra_plan_daily_fte[key] = intra_plan_daily_fte.get(key, 0.0) + fte_a
                if intra_plan_daily_fte[key] > av.min_free_fte + 1e-6:
                    raise ConflictError(
                        f"R5 Overbooking blocked: {p_name} has overlapping slots in plan {plan_id} totaling "
                        f"{int(intra_plan_daily_fte[key] * 100)}% FTE on {wd.isoformat()}."
                    )

    # Release any older confirmed allocations on the SAME request from a previous plan
    released_old_ids: list[str] = []
    old_conf = conn.execute(
        "SELECT id FROM allocations WHERE request_id = ? AND status = 'confirmed' AND (plan_id IS NULL OR plan_id != ?)",
        (req["id"], plan_id),
    ).fetchall()
    for oc in old_conf:
        conn.execute(
            "UPDATE allocations SET status = 'released', updated_at = ? WHERE id = ?",
            (now_iso, oc["id"]),
        )
        released_old_ids.append(str(oc["id"]))

    winner_proj = conn.execute(
        "SELECT customer_name, exclusive_focus FROM projects WHERE id = ?", (req["project_id"],)
    ).fetchone()
    winner_customer = str(winner_proj["customer_name"]) if winner_proj else str(req["project_id"])
    winner_exclusive = bool(req["exclusive_focus"] or (winner_proj["exclusive_focus"] if winner_proj else 0))

    # Confirm allocations & arbitrate ONLY truly conflicting competing PROPOSED soft-holds (R2/R4/R5)
    superseded_collisions: list[dict[str, Any]] = []
    for a in allocs:
        staff_status = "approved" if force_staff_approval else a["staff_approval_status"]
        conn.execute(
            "UPDATE allocations SET status = 'confirmed', staff_approval_status = ?, updated_at = ? WHERE id = ?",
            (staff_status, now_iso, a["id"]),
        )
        if (not is_remote_ws and float(a["allocated_fte"]) > 0.0) or winner_exclusive:
            superseded_collisions.extend(
                _supersede_competing_soft_holds_for_confirmed(
                    conn,
                    winner_req_id=str(req["id"]),
                    winner_customer=winner_customer,
                    winner_exclusive=winner_exclusive,
                    person_id=str(a["person_id"]),
                    start_date=str(a["start_date"]),
                    end_date=str(a["end_date"]),
                    now_iso=now_iso,
                )
            )

    conn.execute(
        "UPDATE staffing_plans SET al_approval_status = 'approved', decided_at = COALESCE(decided_at, ?) WHERE id = ?",
        (now_iso, plan_id),
    )
    if str(plan["strategy"]) == "date_shift" and plan["proposed_start_date"] and plan["proposed_end_date"]:
        conn.execute(
            "UPDATE staffing_requests SET start_date = ?, end_date = ?, updated_at = ? WHERE id = ?",
            (plan["proposed_start_date"], plan["proposed_end_date"], now_iso, req["id"]),
        )
    conn.execute(
        "UPDATE staffing_requests SET status = 'confirmed', confirmed_at = ?, updated_at = ? WHERE id = ?",
        (now_iso, now_iso, req["id"]),
    )
    conn.execute(
        "UPDATE projects SET commercial_stage = CASE WHEN commercial_stage = 'pipeline' THEN 'active' ELSE commercial_stage END, updated_at = ? WHERE id = ?",
        (now_iso, req["project_id"]),
    )
    _close_open_alerts_for_request(conn, str(req["id"]), f"Resolved by confirmed plan {plan_id}")
    log_activity(
        conn,
        entity_type="plan",
        entity_id=plan_id,
        event_type="PLAN_CONFIRMED",
        actor_role="staffing_manager",
        payload={"request_id": req["id"], "released_old_ids": released_old_ids},
    )
    event_bus.publish("plan_confirmed", {"plan_id": plan_id, "request_id": req["id"], "project_id": req["project_id"]})
    return {
        "plan_id": plan_id,
        "request_id": str(req["id"]),
        "status": "confirmed",
        "confirmed_allocation_ids": [str(a["id"]) for a in allocs],
        "released_old_ids": released_old_ids,
        "superseded_collisions": superseded_collisions,
    }


def mark_request_unfilled_and_alert(conn: sqlite3.Connection, request_id: str, reason: str) -> dict[str, Any]:
    """Escalate a 0%-viable request to UNFILLED + create Leadership Alert (Variant 1F-D1 / R9)."""
    now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    req = conn.execute(
        """
        SELECT sr.*, p.customer_name, p.contract_value_usd
        FROM staffing_requests sr JOIN projects p ON p.id = sr.project_id
        WHERE sr.id = ?
        """,
        (request_id,),
    ).fetchone()
    if req is None:
        raise NotFoundError(f"Request not found: {request_id}")
    if str(req["status"]) in ("cancelled", "confirmed"):
        raise ConflictError(f"Cannot escalate request {request_id} in status '{req['status']}'.")

    if str(req["status"]) == "proposed":
        _supersede_request_active_plans(conn, request_id, now_iso)

    slot_rows = conn.execute(
        "SELECT slot_index, MAX(allocated_fte) AS slot_fte FROM allocations WHERE request_id = ? AND status = 'confirmed' GROUP BY slot_index",
        (request_id,),
    ).fetchall()
    confirmed_fte = sum(float(sr["slot_fte"] or 0.0) for sr in slot_rows)
    open_fte = round(max(0.0, float(req["headcount_needed"]) * float(req["fte_per_slot"]) - confirmed_fte), 2)
    if open_fte <= 0.0:
        open_fte = round(float(req["headcount_needed"]) * float(req["fte_per_slot"]), 2)

    target_status = "partial" if str(req["status"]) == "partial" else "unfilled"
    conn.execute(
        "UPDATE staffing_requests SET status = ?, unfilled_since = COALESCE(unfilled_since, ?), updated_at = ? WHERE id = ?",
        (target_status, now_iso, now_iso, request_id),
    )
    alert_id = f"ALERT-{uuid.uuid4().hex[:6].upper()}"
    conn.execute(
        """
        INSERT INTO leadership_alerts (id, alert_type, region, severity, summary_md, metrics_snapshot_json, status, delivered_via)
        VALUES (?, 'unfilled_threshold', ?, 'critical', ?, ?, 'open', 'web')
        """,
        (
            alert_id,
            req["region"],
            f"{req['region']} shortage on {req['customer_name']} ({open_fte} FTE, {req['skills_summary']}): {reason}",
            json.dumps({"request_id": request_id, "open_fte": open_fte, "contract_value_usd": req["contract_value_usd"]}),
        ),
    )
    log_activity(conn, entity_type="alert", entity_id=alert_id, event_type="UNFILLED_ESCALATED", actor_role="system", payload={"request_id": request_id})
    event_bus.publish("leadership_alert_created", {"alert_id": alert_id, "request_id": request_id})
    return {"request_id": request_id, "status": target_status, "alert_id": alert_id}


def patch_staffing_request(
    conn: sqlite3.Connection,
    request_id: str,
    updates: dict[str, Any],
) -> dict[str, Any]:
    """Direct manual UI edit on a staffing request (recomputes R3 completeness & supersedes stale proposals)."""
    now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    req = conn.execute("SELECT * FROM staffing_requests WHERE id = ?", (request_id,)).fetchone()
    if req is None:
        raise NotFoundError(f"Request not found: {request_id}")
    cur_status = str(req["status"])
    if cur_status == "cancelled":
        raise ConflictError(f"Cannot edit cancelled staffing request {request_id}.")

    project_id = str(req["project_id"])
    # Optional project-level manual updates (e.g. setting customer_name or contract_value_usd from UI drawer)
    proj_sets: list[str] = []
    proj_vals: list[Any] = []
    if "customer_name" in updates and updates["customer_name"] is not None:
        clean_cust = str(updates["customer_name"]).strip()
        if clean_cust:
            proj_sets.append("customer_name = ?")
            proj_vals.append(clean_cust)
    if "project_title" in updates and updates["project_title"] is not None:
        proj_sets.append("title = ?")
        proj_vals.append(str(updates["project_title"]).strip())
    if "contract_value_usd" in updates:
        val = updates["contract_value_usd"]
        if val is not None and float(val) < 0:
            raise DomainValidationError("contract_value_usd must be >= 0.")
        proj_sets.append("contract_value_usd = ?")
        proj_vals.append(float(val) if val is not None else None)
    if proj_sets:
        proj_sets.append("updated_at = ?")
        proj_vals.extend([now_iso, project_id])
        conn.execute(f"UPDATE projects SET {', '.join(proj_sets)} WHERE id = ?", proj_vals)

    # Merge request scalar fields cleanly
    kind = str(req["kind"])
    headcount = int(updates["headcount_needed"]) if updates.get("headcount_needed") is not None else int(req["headcount_needed"])
    if headcount < 1:
        raise DomainValidationError("headcount_needed must be >= 1.")

    fte = float(updates["fte_per_slot"]) if updates.get("fte_per_slot") is not None else float(req["fte_per_slot"])
    if kind == "workshop":
        if fte < 0.0 or fte > 1.0:
            raise DomainValidationError("fte_per_slot must be between 0.0 and 1.0.")
    elif fte <= 0.0 or fte > 1.0:
        raise DomainValidationError("fte_per_slot must be > 0.0 and <= 1.0 for delivery/scoping.")

    adhoc_hours = (
        float(updates["adhoc_hours"])
        if updates.get("adhoc_hours") is not None
        else float(req["adhoc_hours"] or 0.0)
    )
    if adhoc_hours < 0.0:
        raise DomainValidationError("adhoc_hours must be >= 0.")

    start_date = updates["start_date"] if "start_date" in updates else req["start_date"]
    end_date = updates["end_date"] if "end_date" in updates else req["end_date"]
    ws_dt = updates["workshop_datetime_iso"] if "workshop_datetime_iso" in updates else req["workshop_datetime_utc"]

    if ws_dt:
        ws_d = parse_iso_date(str(ws_dt))
        if ws_d is None:
            raise DomainValidationError(f"Invalid workshop_datetime_iso: {ws_dt}")
        start_date = ws_d.isoformat()
        end_date = ws_d.isoformat()
    else:
        s_d = parse_iso_date(str(start_date)) if start_date else None
        e_d = parse_iso_date(str(end_date)) if end_date else None
        if start_date and s_d is None:
            raise DomainValidationError(f"Invalid start_date: {start_date}")
        if end_date and e_d is None:
            raise DomainValidationError(f"Invalid end_date: {end_date}")
        if s_d and e_d and e_d < s_d:
            raise DomainValidationError(f"end_date ({end_date}) cannot be before start_date ({start_date}).")
        start_date = s_d.isoformat() if s_d else None
        end_date = e_d.isoformat() if e_d else None

    work_mode = updates["work_mode"] if "work_mode" in updates else req["work_mode"]
    raw_city = updates["city"] if "city" in updates else req["city"]
    city = None if work_mode == "remote_ok" else normalize_city_name(raw_city)
    region = updates["region"] if "region" in updates else req["region"]
    if (region is None or region == "GLOBAL") and city:
        inferred = infer_region_from_city(city)
        if inferred:
            region = inferred

    min_seniority = updates["min_seniority"] if "min_seniority" in updates else req["min_seniority"]
    exclusive_focus = (
        bool(updates["exclusive_focus"]) if "exclusive_focus" in updates else bool(req["exclusive_focus"])
    )

    # Optional skills replacement
    skills_summary = str(req["skills_summary"] or "")
    exp = json.loads(req["search_expansion_json"] or "{}")
    if "primary_skill_slugs" in updates and updates["primary_skill_slugs"] is not None:
        norm_skills = [normalize_slug(s) for s in updates["primary_skill_slugs"] if normalize_slug(s)]
        canonical_prim = [s for s in norm_skills if s in CANONICAL_SKILL_SLUGS]
        emerging_prim = [s for s in norm_skills if s not in CANONICAL_SKILL_SLUGS]
        conn.execute(
            "DELETE FROM request_skills WHERE request_id = ? AND requirement_type = 'must_have'",
            (request_id,),
        )
        for sk in norm_skills:
            sk_id = ensure_skill_id(conn, sk)
            conn.execute(
                "INSERT OR IGNORE INTO request_skills (request_id, skill_id, requirement_type, weight) VALUES (?, ?, 'must_have', 1.0)",
                (request_id, sk_id),
            )
        exp["explicit_primary_skills"] = canonical_prim
        exp["emerging_skills"] = emerging_prim
        exp["weighted_skills"] = {sk: 1.0 for sk in canonical_prim}
        skills_summary = ", ".join(norm_skills)

    # Optional languages replacement
    if "required_languages" in updates and updates["required_languages"] is not None:
        conn.execute("DELETE FROM request_languages WHERE request_id = ?", (request_id,))
        for lg in updates["required_languages"]:
            code = str(lg["language_code"]).strip().lower()[:2]
            level = str(lg.get("min_level", "fluent")).strip().lower()
            if code:
                conn.execute(
                    "INSERT OR IGNORE INTO request_languages (request_id, language_code, min_level) VALUES (?, ?, ?)",
                    (request_id, code, level),
                )

    # Recompute deterministic R3 missing fields
    missing: list[str] = []
    if kind == "workshop":
        if adhoc_hours <= 0.0:
            missing.append("adhoc_hours")
        if not ws_dt and not start_date:
            missing.append("workshop_datetime_iso")
    else:
        if not start_date:
            missing.append("start_date")
        if not end_date:
            missing.append("end_date")
    if not region:
        missing.append("region")
    if not work_mode:
        missing.append("work_mode")
    if work_mode in ("hard_onsite", "hybrid") and not city:
        missing.append("city")
    if not skills_summary.strip():
        missing.append("skills")

    # Determine resulting status cleanly (supersede stale unconfirmed proposals if request-level specs changed)
    request_fields_touched = bool(set(updates.keys()) - {"customer_name", "project_title", "contract_value_usd"})
    new_status = cur_status
    if cur_status in ("needs_info", "ready"):
        new_status = "needs_info" if missing else "ready"
    elif cur_status == "proposed" and request_fields_touched:
        _supersede_request_active_plans(conn, request_id, now_iso)
        restored = _restore_request_status_after_proposal_cleared(conn, request_id, now_iso)
        new_status = "needs_info" if (missing and restored == "ready") else restored

    ready_at_sql = "COALESCE(ready_at, ?)" if new_status == "ready" else "ready_at"
    params: list[Any] = [
        headcount,
        fte,
        adhoc_hours,
        start_date,
        end_date,
        ws_dt,
        region,
        city,
        work_mode,
        min_seniority,
        1 if exclusive_focus else 0,
        skills_summary,
        json.dumps(exp, ensure_ascii=False),
        json.dumps(missing, ensure_ascii=False),
        new_status,
    ]
    if new_status == "ready":
        params.append(now_iso)
    params.extend([now_iso, request_id])

    conn.execute(
        f"""
        UPDATE staffing_requests
        SET headcount_needed = ?, fte_per_slot = ?, adhoc_hours = ?,
            start_date = ?, end_date = ?, workshop_datetime_utc = ?,
            region = ?, city = ?, work_mode = ?, min_seniority = ?,
            exclusive_focus = ?, skills_summary = ?, search_expansion_json = ?,
            missing_blocking_fields_json = ?, status = ?, ready_at = {ready_at_sql},
            updated_at = ?
        WHERE id = ?
        """,
        params,
    )
    log_activity(
        conn,
        entity_type="request",
        entity_id=request_id,
        event_type="REQUEST_MANUALLY_UPDATED",
        actor_role="staffing_manager",
        payload={"updated_fields": sorted(updates.keys()), "status": new_status, "missing": missing},
    )
    event_bus.publish(
        "request_updated",
        {"request_id": request_id, "project_id": project_id, "status": new_status},
    )
    return {
        "request_id": request_id,
        "project_id": project_id,
        "status": new_status,
        "missing_blocking_fields": missing,
    }

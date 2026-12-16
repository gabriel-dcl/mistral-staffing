"""Plan proposal, withdrawal, and unfilled-demand escalation workflows."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import uuid
from typing import Any

from backend.core.db import log_activity
from backend.core.events import event_bus
from backend.core.exceptions import ConflictError, DomainValidationError, NotFoundError
from backend.domains.staffing.coverage import evaluate_request_coverage, validate_date_shift
from backend.domains.staffing.plans.lifecycle_helpers import (
    restore_request_status_after_proposal_cleared,
    supersede_request_active_plans,
)
from backend.domains.talent.capacity import compute_person_window_availability


def propose_plan_for_request(
    conn: sqlite3.Connection,
    *,
    request_id: str,
    plan_dict: dict[str, Any],
    send_to_al: bool = False,
    client_brief_draft: str | None = None,
) -> dict[str, Any]:
    """Persist a chosen nominal/Plan B option as PROPOSED soft-holds (R5).

    Sequential Staff-First flow by default (`send_to_al=False`):
    1. Notifies Specialist(s) first while `al_approval_status='draft'`.
    2. Once all specialists on the plan accept, the plan automatically promotes to `sent_to_al`.
    3. Pass `send_to_al=True` only when probing AL in parallel (e.g. client date shift).
    """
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
    if strategy == "date_shift":
        # A stale preview must never cancel a newer plan or create soft holds.
        validate_date_shift(req, plan_dict)

    # Supersede any previous draft/sent/proposed plans and soft-holds cleanly (including unconfirmed approved plans!)
    supersede_request_active_plans(conn, request_id, now_iso)

    al_status = "sent_to_al" if send_to_al else "draft"
    conn.execute(
        """
        INSERT INTO staffing_plans (
            id, request_id, strategy, title, rationale_md,
            requested_start_date, requested_end_date,
            proposed_start_date, proposed_end_date, fit_score,
            client_brief_draft, al_approval_status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            plan_id,
            request_id,
            strategy,
            str(plan_dict.get("title", "Proposed Plan")),
            str(plan_dict.get("rationale_md", "")),
            req["start_date"],
            req["end_date"],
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
    event_bus.publish(
        "plan_proposed",
        {
            "plan_id": plan_id,
            "request_id": request_id,
            "al_approval_status": al_status,
            "awaiting_staff": not send_to_al,
            "collisions": collisions_detected,
        },
    )
    if send_to_al:
        proj_id = str(req["project_id"])
        event_bus.publish(
            "plan_ready_for_al",
            {
                "plan_id": plan_id,
                "request_id": request_id,
                "project_id": proj_id,
                "customer_name": str(dict(req).get("customer_name") or "") or None,
            },
        )
    return {
        "plan_id": plan_id,
        "request_id": request_id,
        "allocation_ids": alloc_ids,
        "collisions_detected": collisions_detected,
        "al_approval_status": al_status,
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
    if str(plan["al_approval_status"]) in ("superseded", "rejected", "bypassed_by_sm"):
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
    restored_status = restore_request_status_after_proposal_cleared(conn, str(plan["request_id"]), now_iso)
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
        supersede_request_active_plans(conn, request_id, now_iso)

    cov = evaluate_request_coverage(conn, request_id)
    open_fte = (
        cov.nominal_open_fte
        if cov.nominal_open_fte > 0.0
        else round(float(req["headcount_needed"]) * float(req["fte_per_slot"]), 2)
    )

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
            json.dumps(
                {
                    "request_id": request_id,
                    "open_fte": open_fte,
                    "contract_value_usd": req["contract_value_usd"],
                    "revenue_at_risk_usd": req["contract_value_usd"],
                    "skill": req["skills_summary"],
                }
            ),
        ),
    )
    log_activity(
        conn,
        entity_type="alert",
        entity_id=alert_id,
        event_type="UNFILLED_ESCALATED",
        actor_role="system",
        payload={"request_id": request_id},
    )
    event_bus.publish("leadership_alert_created", {"alert_id": alert_id, "request_id": request_id})
    return {"request_id": request_id, "status": target_status, "alert_id": alert_id}

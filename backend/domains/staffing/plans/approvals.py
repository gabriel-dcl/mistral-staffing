"""Account Lead approval/rejection and Specialist check-in (accept / reactive decline) workflows."""

from __future__ import annotations

import datetime as dt
import sqlite3
from typing import Any

from backend.core.db import log_activity
from backend.core.events import event_bus
from backend.core.exceptions import ConflictError, DomainValidationError, NotFoundError
from backend.domains.staffing.plan_b import generate_staffing_plans
from backend.domains.staffing.plans.confirmation import confirm_plan
from backend.domains.staffing.plans.lifecycle_helpers import (
    post_al_thread_update,
    restore_request_status_after_proposal_cleared,
)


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
        restore_request_status_after_proposal_cleared(conn, str(plan["request_id"]), now_iso)

    log_activity(
        conn,
        entity_type="plan",
        entity_id=plan_id,
        event_type=f"AL_PLAN_{decision.upper()}",
        actor_role="account_lead",
        payload={"reason": reason},
    )
    event_bus.publish("al_plan_decision", {"plan_id": plan_id, "request_id": plan["request_id"], "decision": decision})

    auto_confirmed = False
    confirmation: dict[str, Any] | None = None
    auto_confirm_error: str | None = None
    if decision == "approved":
        proposed_allocs = conn.execute(
            "SELECT staff_approval_status FROM allocations WHERE plan_id = ? AND status = 'proposed'",
            (plan_id,),
        ).fetchall()
        all_staff_approved = bool(proposed_allocs) and all(
            str(a["staff_approval_status"]) == "approved" for a in proposed_allocs
        )
        if all_staff_approved:
            try:
                confirmation = confirm_plan(conn, plan_id=plan_id, force_staff_approval=False)
                auto_confirmed = True
            except ConflictError as exc:
                auto_confirm_error = str(exc)

    return {
        "plan_id": plan_id,
        "request_id": str(plan["request_id"]),
        "al_approval_status": decision,
        "reason": reason,
        "auto_confirmed": auto_confirmed,
        "confirmation": confirmation,
        "auto_confirm_error": auto_confirm_error,
    }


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

        promoted_to_al = False
        auto_confirmed = False
        confirmation: dict[str, Any] | None = None
        auto_confirm_error: str | None = None

        if plan_id:
            plan_row = conn.execute(
                """
                SELECT sp.id, sp.title, sp.al_approval_status, sr.project_id
                FROM staffing_plans sp
                JOIN staffing_requests sr ON sr.id = sp.request_id
                WHERE sp.id = ?
                """,
                (plan_id,),
            ).fetchone()
            plan_alloc_rows = conn.execute(
                """
                SELECT a.staff_approval_status, p.full_name
                FROM allocations a JOIN people p ON p.id = a.person_id
                WHERE a.plan_id = ? AND a.status = 'proposed'
                ORDER BY a.slot_index ASC, a.start_date ASC
                """,
                (plan_id,),
            ).fetchall()
            all_staff_approved = bool(plan_alloc_rows) and all(
                str(r["staff_approval_status"]) == "approved" for r in plan_alloc_rows
            )

            if plan_row is not None and all_staff_approved:
                cur_al = str(plan_row["al_approval_status"])
                team_names = list(dict.fromkeys(str(r["full_name"]) for r in plan_alloc_rows))
                if cur_al == "draft":
                    conn.execute(
                        "UPDATE staffing_plans SET al_approval_status = 'sent_to_al' WHERE id = ?",
                        (plan_id,),
                    )
                    promoted_to_al = True
                    log_activity(
                        conn,
                        entity_type="plan",
                        entity_id=plan_id,
                        event_type="PLAN_READY_FOR_AL",
                        actor_role="system",
                        payload={"request_id": request_id, "team": team_names},
                    )
                    post_al_thread_update(
                        conn,
                        project_id=str(plan_row["project_id"]),
                        content=(
                            f"✅ L'équipe pressentie ({', '.join(team_names)}) a confirmé sa disponibilité "
                            f"pour {customer_name} ! Le plan « {plan_row['title']} » est prêt dans Plans à valider."
                        ),
                        structured_payload={
                            "agent": "lifecycle_event",
                            "intent": "plan_ready_for_al",
                            "plan_id": plan_id,
                            "request_id": request_id,
                            "person_names": team_names,
                        },
                    )
                    event_bus.publish(
                        "plan_ready_for_al",
                        {
                            "plan_id": plan_id,
                            "request_id": request_id,
                            "project_id": str(plan_row["project_id"]),
                            "customer_name": customer_name,
                            "plan_title": str(plan_row["title"]),
                            "person_names": team_names,
                        },
                    )
                elif cur_al == "approved":
                    try:
                        confirmation = confirm_plan(conn, plan_id=plan_id, force_staff_approval=False)
                        auto_confirmed = True
                    except ConflictError as exc:
                        auto_confirm_error = str(exc)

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
                "promoted_to_al": promoted_to_al,
                "auto_confirmed": auto_confirmed,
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
            "promoted_to_al": promoted_to_al,
            "auto_confirmed": auto_confirmed,
            "confirmation": confirmation,
            "auto_confirm_error": auto_confirm_error,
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
    was_visible_to_al = False
    if plan_id:
        prev_plan_row = conn.execute(
            "SELECT al_approval_status, title FROM staffing_plans WHERE id = ?", (plan_id,)
        ).fetchone()
        was_visible_to_al = bool(
            prev_plan_row and str(prev_plan_row["al_approval_status"]) in ("sent_to_al", "approved")
        )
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
        if plan_superseded and was_visible_to_al:
            req_proj = conn.execute("SELECT project_id FROM staffing_requests WHERE id = ?", (request_id,)).fetchone()
            if req_proj is not None:
                post_al_thread_update(
                    conn,
                    project_id=str(req_proj["project_id"]),
                    content=(
                        f"ℹ️ Le plan proposé pour {customer_name} a été retiré suite à un changement "
                        "de disponibilité — le Staffing Manager prépare un nouveau plan de remplacement."
                    ),
                    structured_payload={
                        "agent": "lifecycle_event",
                        "intent": "plan_retracted",
                        "plan_id": plan_id,
                        "request_id": request_id,
                    },
                )

    restored_status = restore_request_status_after_proposal_cleared(conn, request_id, now_iso)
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

"""Staffing Plan Lifecycle Service — Propose, AL Approval, Staff Check-in, Withdraw, Confirm & Escalate.

Enforces:
- R2/R4/R5/PTO hard capacity invariants on confirmation (zero overbooking above 1.0 FTE)
- R5 Collision detection & surgical supersession of competing PROPOSED soft-holds
- Reactive specialist decline loop (auto-supersedes plan & returns request to SM queue)
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import uuid
from typing import Any

from backend.adapters.channel import post_thread_message
from backend.core.db import log_activity
from backend.core.events import event_bus
from backend.core.exceptions import ConflictError, DomainValidationError, NotFoundError
from backend.domains.staffing.coverage import (
    evaluate_request_coverage,
    sync_project_contract_bounds,
    validate_date_shift,
    validate_plan_for_confirmation,
)
from backend.domains.staffing.plan_b import generate_staffing_plans
from backend.domains.talent.capacity import (
    compute_person_window_availability,
    iter_working_days,
    parse_date,
)


def _post_al_thread_update(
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
    _supersede_request_active_plans(conn, request_id, now_iso)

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
                    _post_al_thread_update(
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
                _post_al_thread_update(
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


def _validate_plan_allocations_capacity(
    conn: sqlite3.Connection,
    *,
    plan_id: str,
    request_id: str,
    allocs: list[sqlite3.Row],
    is_remote_ws: bool,
) -> None:
    """Enforce R2/R4/R5/PTO hard limits & intra-plan daily FTE sums before confirming."""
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
            conn, pid, str(a["start_date"]), str(a["end_date"]), exclude_request_id=request_id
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


def confirm_plan(
    conn: sqlite3.Connection,
    *,
    plan_id: str,
    force_staff_approval: bool = False,
    reference_date: dt.date | None = None,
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
        already_conf = conn.execute(
            "SELECT id, staff_approval_status FROM allocations WHERE plan_id = ? AND status = 'confirmed'",
            (plan_id,),
        ).fetchall()
        if (
            already_conf
            and str(plan["al_approval_status"]) in ("approved", "bypassed_by_sm")
            and str(req["status"]) == "confirmed"
        ):
            overridden_ids = [
                str(a["id"]) for a in already_conf if str(a["staff_approval_status"]) != "approved"
            ]
            return {
                "plan_id": plan_id,
                "request_id": str(req["id"]),
                "project_id": str(req["project_id"]),
                "status": "confirmed",
                "already_confirmed": True,
                "al_approval_status": str(plan["al_approval_status"]),
                "forced_al_approval": str(plan["al_approval_status"]) == "bypassed_by_sm",
                "forced_staff_approval": bool(overridden_ids),
                "overridden_pending_allocation_ids": overridden_ids,
                "confirmed_allocation_ids": [str(a["id"]) for a in already_conf],
                "released_old_ids": [],
                "superseded_collisions": [],
            }
        raise ConflictError("No proposed allocations found for this plan.")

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

    if not force_staff_approval:
        pending_staff = [str(a["person_id"]) for a in allocs if str(a["staff_approval_status"]) != "approved"]
        if pending_staff:
            raise ConflictError(
                f"Cannot confirm plan {plan_id}: specialist check-in still pending for {len(pending_staff)} slot(s). "
                "Wait for specialist confirmation or set force_staff_approval=true."
            )

    new_plan_start = min(parse_date(a["start_date"]) for a in allocs)
    today_d = reference_date or dt.date.today()
    day_before_today = (today_d - dt.timedelta(days=1)).isoformat()
    is_historical_window = reference_date is None and new_plan_start < today_d
    old_conf = conn.execute(
        "SELECT * FROM allocations WHERE request_id = ? AND status = 'confirmed' AND (plan_id IS NULL OR plan_id != ?)",
        (req["id"], plan_id),
    ).fetchall()

    # Unified pre-confirmation validation (P0.5 + P0.6): block stale headcount/dates/FTE plans,
    # illegal intra-slot overlaps, and R7 historical double-counting against completed segments!
    validate_plan_for_confirmation(
        conn,
        plan_row=plan,
        req_row=req,
        proposed_allocs=allocs,
        old_confirmed_allocs=old_conf,
        today_d=today_d,
        is_historical_window=is_historical_window,
    )

    is_remote_ws = req["kind"] == "workshop" and req["work_mode"] == "remote_ok"
    _validate_plan_allocations_capacity(
        conn,
        plan_id=plan_id,
        request_id=str(req["id"]),
        allocs=allocs,
        is_remote_ws=is_remote_ws,
    )

    # Release any older confirmed allocations on the SAME request while strictly preserving R7 past history!
    released_old_ids: list[str] = []
    for oc in old_conf:
        oc_s, oc_e = parse_date(oc["start_date"]), parse_date(oc["end_date"])
        if oc_s < today_d <= oc_e:
            conn.execute(
                "UPDATE allocations SET end_date = ?, status = 'completed', updated_at = ? WHERE id = ?",
                (day_before_today, now_iso, oc["id"]),
            )
            rel_id = f"ALLOC-{uuid.uuid4().hex[:6].upper()}"
            conn.execute(
                """
                INSERT INTO allocations (
                    id, request_id, plan_id, slot_index, person_id, start_date, end_date,
                    allocated_fte, adhoc_hours, role_in_slot, status, staff_approval_status,
                    cutover_from_allocation_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'released', ?, ?)
                """,
                (
                    rel_id,
                    oc["request_id"],
                    oc["plan_id"],
                    oc["slot_index"],
                    oc["person_id"],
                    today_d.isoformat(),
                    oc["end_date"],
                    oc["allocated_fte"],
                    oc["adhoc_hours"],
                    oc["role_in_slot"],
                    oc["staff_approval_status"],
                    oc["id"],
                ),
            )
            released_old_ids.append(rel_id)
        elif not is_historical_window and oc_e < today_d:
            conn.execute(
                "UPDATE allocations SET status = 'completed', updated_at = ? WHERE id = ?",
                (now_iso, oc["id"]),
            )
        else:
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

    # Confirm allocations & arbitrate ONLY truly conflicting competing PROPOSED soft-holds (R2/R4/R5).
    # P1.5 Audit honesty: NEVER fabricate `staff_approval_status = 'approved'` when SM forces confirmation;
    # preserve the real specialist approval status (`pending`) and record explicit SM override audit trail!
    overridden_pending_alloc_ids: list[str] = []
    superseded_collisions: list[dict[str, Any]] = []
    for a in allocs:
        real_staff_status = str(a["staff_approval_status"])
        if force_staff_approval and real_staff_status != "approved":
            overridden_pending_alloc_ids.append(str(a["id"]))
        conn.execute(
            "UPDATE allocations SET status = 'confirmed', updated_at = ? WHERE id = ?",
            (now_iso, a["id"]),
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

    # P1.5: Never fabricate an Account Lead approval that never happened!
    # Keep `approved` only when AL explicitly approved; otherwise record `bypassed_by_sm`.
    prev_al_status = str(plan["al_approval_status"])
    forced_al_approval = prev_al_status != "approved"
    next_al_status = "approved" if prev_al_status == "approved" else "bypassed_by_sm"
    conn.execute(
        "UPDATE staffing_plans SET al_approval_status = ?, decided_at = COALESCE(decided_at, ?) WHERE id = ?",
        (next_al_status, now_iso, plan_id),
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
    sync_project_contract_bounds(conn, str(req["project_id"]), now_iso)
    _close_open_alerts_for_request(conn, str(req["id"]), f"Resolved by confirmed plan {plan_id}")

    confirmed_people_rows = conn.execute(
        """
        SELECT p.id, p.full_name, a.start_date, a.end_date, a.allocated_fte, a.adhoc_hours, sr.kind
        FROM allocations a
        JOIN people p ON p.id = a.person_id
        JOIN staffing_requests sr ON sr.id = a.request_id
        WHERE a.plan_id = ? AND a.status = 'confirmed'
        ORDER BY a.slot_index ASC, a.start_date ASC
        """,
        (plan_id,),
    ).fetchall()
    confirmed_names = list(dict.fromkeys(str(r["full_name"]) for r in confirmed_people_rows))
    confirmed_person_ids = list(dict.fromkeys(str(r["id"]) for r in confirmed_people_rows))

    def _fmt_confirmed_slot(row: sqlite3.Row) -> str:
        if str(row["kind"]) == "workshop" and float(row["allocated_fte"] or 0.0) <= 0.0:
            hrs = float(row["adhoc_hours"] or 1.0)
            hrs_lbl = f"{int(hrs)}h" if hrs.is_integer() else f"{hrs:g}h"
            return f"{row['full_name']} ({row['start_date']} · Workshop {hrs_lbl})"
        return f"{row['full_name']} ({row['start_date']} → {row['end_date']} · {round(float(row['allocated_fte']) * 100)}% FTE)"

    team_summary = ", ".join(_fmt_confirmed_slot(r) for r in confirmed_people_rows)
    _post_al_thread_update(
        conn,
        project_id=str(req["project_id"]),
        content=(
            f"🎉 Staffing confirmé pour {winner_customer} : {team_summary}. "
            "L'équipe est verrouillée dans les plannings et notifiée."
        ),
        structured_payload={
            "agent": "lifecycle_event",
            "intent": "plan_confirmed",
            "plan_id": plan_id,
            "request_id": str(req["id"]),
            "person_names": confirmed_names,
        },
    )

    log_activity(
        conn,
        entity_type="plan",
        entity_id=plan_id,
        event_type="PLAN_CONFIRMED",
        actor_role="staffing_manager",
        payload={
            "request_id": req["id"],
            "released_old_ids": released_old_ids,
            "team": confirmed_names,
            "al_approval_status": next_al_status,
            "previous_al_approval_status": prev_al_status,
            "forced_al_approval": forced_al_approval,
            "forced_staff_approval": bool(overridden_pending_alloc_ids),
            "overridden_pending_allocation_ids": overridden_pending_alloc_ids,
        },
    )
    if overridden_pending_alloc_ids or forced_al_approval:
        override_reasons: list[str] = []
        if overridden_pending_alloc_ids:
            override_reasons.append("pending specialist check-in approval")
        if forced_al_approval:
            override_reasons.append(f"Account Lead approval (was '{prev_al_status}')")
        log_activity(
            conn,
            entity_type="plan",
            entity_id=plan_id,
            event_type="SM_FORCED_CONFIRM_OVERRIDE",
            actor_role="staffing_manager",
            payload={
                "request_id": req["id"],
                "forced_al_approval": forced_al_approval,
                "previous_al_approval_status": prev_al_status,
                "forced_staff_approval": bool(overridden_pending_alloc_ids),
                "overridden_pending_allocation_ids": overridden_pending_alloc_ids,
                "note": f"Staffing Manager confirmed plan bypassing: {', '.join(override_reasons)}.",
            },
        )
    event_bus.publish(
        "plan_confirmed",
        {
            "plan_id": plan_id,
            "request_id": str(req["id"]),
            "project_id": str(req["project_id"]),
            "customer_name": winner_customer,
            "plan_title": str(plan["title"]),
            "person_names": confirmed_names,
            "person_ids": confirmed_person_ids,
            "al_approval_status": next_al_status,
            "forced_al_approval": forced_al_approval,
            "forced_staff_approval": bool(overridden_pending_alloc_ids),
        },
    )
    return {
        "plan_id": plan_id,
        "request_id": str(req["id"]),
        "project_id": str(req["project_id"]),
        "status": "confirmed",
        "already_confirmed": False,
        "al_approval_status": next_al_status,
        "previous_al_approval_status": prev_al_status,
        "forced_al_approval": forced_al_approval,
        "forced_staff_approval": bool(overridden_pending_alloc_ids),
        "overridden_pending_allocation_ids": overridden_pending_alloc_ids,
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

    cov = evaluate_request_coverage(conn, request_id)
    open_fte = cov.nominal_open_fte if cov.nominal_open_fte > 0.0 else round(
        float(req["headcount_needed"]) * float(req["fte_per_slot"]), 2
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
    log_activity(conn, entity_type="alert", entity_id=alert_id, event_type="UNFILLED_ESCALATED", actor_role="system", payload={"request_id": request_id})
    event_bus.publish("leadership_alert_created", {"alert_id": alert_id, "request_id": request_id})
    return {"request_id": request_id, "status": target_status, "alert_id": alert_id}

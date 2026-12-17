"""Plan confirmation workflow with R2/R4/R5/R7 capacity, coverage & audit-honesty invariants."""

from __future__ import annotations

import datetime as dt
import sqlite3
import uuid
from collections.abc import Sequence
from typing import Any

from backend.core.db import log_activity
from backend.core.events import event_bus
from backend.core.exceptions import ConflictError, NotFoundError
from backend.domains.staffing.coverage import (
    sync_project_contract_bounds,
    validate_plan_for_confirmation,
)
from backend.domains.staffing.plans.lifecycle_helpers import (
    close_open_alerts_for_request,
    post_al_thread_update,
    supersede_competing_soft_holds_for_confirmed,
)
from backend.domains.talent.capacity import (
    compute_person_window_availability,
    iter_working_days,
    parse_date,
)


def validate_plan_allocations_capacity(
    conn: sqlite3.Connection,
    *,
    plan_id: str,
    request_id: str,
    allocs: Sequence[sqlite3.Row | dict[str, Any]],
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
    """Confirm a PROPOSED plan into CONFIRMED allocations while enforcing R5 zero-overbooking."""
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
    validate_plan_allocations_capacity(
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
                supersede_competing_soft_holds_for_confirmed(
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
    close_open_alerts_for_request(conn, str(req["id"]), f"Resolved by confirmed plan {plan_id}")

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
    post_al_thread_update(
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

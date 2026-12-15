"""Staffing Domain Service — Full Workflow Persistence (Propose, AL Approve/Reject, Staff Check-in, Confirm, R7 Cutover).

Enforces:
- R5 Zero Overbooking: cannot confirm an allocation if capacity would exceed 1.0 FTE
- R5 Collision Detection: logs COLLISION_DETECTED when two PROPOSED soft-holds overlap
- R7 Past Immutability: mid-flight cutover closes past at `cutover - 1d` (`completed`) and marks future `released`
- R1/R8 Independence: scoping (`pre_sales`) confirms independently without blocking delivery (`customer_contract`)
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import uuid
from typing import Any

from backend.core.db import ensure_skill_id, log_activity
from backend.core.events import event_bus
from backend.domains.intake.schemas import EvaluatedIntakeResult
from backend.domains.staffing.plan_b import generate_staffing_plans
from backend.domains.staffing.schemas import EvaluatedChangeOfPlanResult
from backend.domains.talent.capacity import compute_person_window_availability, parse_date


def persist_intake_result(
    conn: sqlite3.Connection,
    evaluated: EvaluatedIntakeResult,
    *,
    account_lead_name: str = "Account Lead",
    project_id: str | None = None,
    thread_id: str | None = None,
) -> dict[str, Any]:
    """Create or update a Project + StaffingRequest(s) from a validated T1/T1b result."""
    if evaluated.overall_status == "no_action" or not evaluated.requests:
        return {"project_id": project_id, "request_ids": [], "status": "no_action"}

    now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    customer = evaluated.customer_name or "Unnamed Customer"
    title = evaluated.project_title or f"{customer} Staffing Engagement"

    # Compute overall contract window across customer_contract requests
    contract_starts = [r.start_date for r in evaluated.requests if r.commercial_scope == "customer_contract" and r.start_date]
    contract_ends = [r.end_date for r in evaluated.requests if r.commercial_scope == "customer_contract" and r.end_date]
    c_start = min(contract_starts) if contract_starts else None
    c_end = max(contract_ends) if contract_ends else None

    if project_id:
        conn.execute(
            """
            UPDATE projects
            SET customer_name = COALESCE(?, customer_name),
                title = COALESCE(?, title),
                contract_value_usd = COALESCE(?, contract_value_usd),
                contract_start_date = COALESCE(?, contract_start_date),
                contract_end_date = COALESCE(?, contract_end_date),
                exclusive_focus = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                evaluated.customer_name,
                evaluated.project_title,
                evaluated.contract_value_usd,
                c_start,
                c_end,
                1 if evaluated.exclusive_focus else 0,
                now_iso,
                project_id,
            ),
        )
        # Replace editable non-confirmed requests cleanly on clarification updates
        existing_reqs = conn.execute(
            "SELECT id, status FROM staffing_requests WHERE project_id = ? ORDER BY created_at ASC",
            (project_id,),
        ).fetchall()
        for er in existing_reqs:
            if er["status"] in ("needs_info", "ready"):
                conn.execute("DELETE FROM staffing_requests WHERE id = ?", (er["id"],))
    else:
        project_id = f"PRJ-{uuid.uuid4().hex[:6].upper()}"
        conn.execute(
            """
            INSERT INTO projects (
                id, customer_name, title, account_lead_name, commercial_stage,
                contract_value_usd, contract_start_date, contract_end_date, exclusive_focus
            ) VALUES (?, ?, ?, ?, 'pipeline', ?, ?, ?, ?)
            """,
            (
                project_id,
                customer,
                title,
                account_lead_name,
                evaluated.contract_value_usd,
                c_start,
                c_end,
                1 if evaluated.exclusive_focus else 0,
            ),
        )
        log_activity(
            conn,
            entity_type="project",
            entity_id=project_id,
            event_type="PROJECT_CREATED",
            actor_role="account_lead",
            payload={"customer_name": customer, "contract_value_usd": evaluated.contract_value_usd},
        )

    created_ids: list[str] = []
    for req in evaluated.requests:
        rid = f"REQ-{uuid.uuid4().hex[:6].upper()}"
        created_ids.append(rid)

    for idx, req in enumerate(evaluated.requests):
        rid = created_ids[idx]
        prev_id = (
            created_ids[req.preceded_by_index]
            if req.preceded_by_index is not None and 0 <= req.preceded_by_index < len(created_ids) and req.preceded_by_index != idx
            else None
        )
        skills_summary = ", ".join(req.primary_skill_slugs + req.emerging_skills)
        expansion = {
            "adjacent_skill_slugs": req.adjacent_skill_slugs,
            "bio_keywords": req.bio_keywords,
            "emerging_skills": req.emerging_skills,
        }
        ready_at = now_iso if req.status == "ready" else None
        conn.execute(
            """
            INSERT INTO staffing_requests (
                id, project_id, preceded_by_request_id, kind, commercial_scope, status,
                headcount_needed, fte_per_slot, adhoc_hours, start_date, end_date, workshop_datetime_utc,
                region, city, work_mode, min_seniority, skills_summary, search_expansion_json,
                missing_blocking_fields_json, assumed_defaults_json, non_blocking_warnings_json,
                exclusive_focus, ready_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rid,
                project_id,
                prev_id,
                req.kind,
                req.commercial_scope,
                req.status,
                req.headcount_needed,
                req.fte_per_slot,
                req.adhoc_hours,
                req.start_date,
                req.end_date,
                req.workshop_datetime_iso,
                req.region,
                req.city,
                req.work_mode,
                req.min_seniority,
                skills_summary,
                json.dumps(expansion, ensure_ascii=False),
                json.dumps(req.missing_blocking_fields, ensure_ascii=False),
                json.dumps(req.assumed_defaults, ensure_ascii=False),
                json.dumps(req.non_blocking_warnings, ensure_ascii=False),
                1 if req.exclusive_focus else 0,
                ready_at,
            ),
        )
        for sk in req.primary_skill_slugs:
            sk_id = ensure_skill_id(conn, sk)
            conn.execute(
                "INSERT OR IGNORE INTO request_skills (request_id, skill_id, requirement_type) VALUES (?, ?, 'must_have')",
                (rid, sk_id),
            )
        for sk in req.emerging_skills:
            sk_id = ensure_skill_id(conn, sk)
            conn.execute(
                "INSERT OR IGNORE INTO request_skills (request_id, skill_id, requirement_type) VALUES (?, ?, 'must_have')",
                (rid, sk_id),
            )
        for sk in req.adjacent_skill_slugs:
            sk_id = ensure_skill_id(conn, sk)
            conn.execute(
                "INSERT OR IGNORE INTO request_skills (request_id, skill_id, requirement_type) VALUES (?, ?, 'nice_to_have')",
                (rid, sk_id),
            )
        for lg in req.required_languages:
            conn.execute(
                "INSERT OR IGNORE INTO request_languages (request_id, language_code, min_level) VALUES (?, ?, ?)",
                (rid, lg.language_code, lg.min_level),
            )
        log_activity(
            conn,
            entity_type="request",
            entity_id=rid,
            event_type="REQUEST_UPSERTED",
            actor_role="mistral_ai",
            payload={"status": req.status, "kind": req.kind, "missing": req.missing_blocking_fields},
        )

    if thread_id:
        conn.execute(
            "UPDATE conversation_threads SET project_id = ? WHERE id = ?",
            (project_id, thread_id),
        )

    event_bus.publish("intake_updated", {"project_id": project_id, "request_ids": created_ids, "status": evaluated.overall_status})
    return {"project_id": project_id, "request_ids": created_ids, "status": evaluated.overall_status}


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
    plan_id = f"PLN-{uuid.uuid4().hex[:6].upper()}"
    strategy = str(plan_dict.get("strategy", "nominal"))

    # Mark any previous draft/sent plans on this request superseded
    conn.execute(
        "UPDATE staffing_plans SET al_approval_status = 'superseded' WHERE request_id = ? AND al_approval_status IN ('draft', 'sent_to_al')",
        (request_id,),
    )
    conn.execute(
        "UPDATE allocations SET status = 'cancelled', updated_at = ? WHERE request_id = ? AND status IN ('draft', 'proposed')",
        (now_iso, request_id),
    )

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
    for slot in plan_dict.get("slots", []):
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
        raise ValueError(f"Plan not found: {plan_id}")

    if decision not in ("approved", "rejected"):
        raise ValueError("decision must be 'approved' or 'rejected'")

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
        conn.execute(
            "UPDATE staffing_requests SET status = 'ready', updated_at = ? WHERE id = ?",
            (now_iso, plan["request_id"]),
        )
    elif decision == "approved" and plan["strategy"] == "date_shift":
        # Apply shifted dates onto request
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
    """Specialist (Staffé) accepts or declines a PROPOSED allocation in their Inbox."""
    now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    alloc = conn.execute("SELECT * FROM allocations WHERE id = ?", (allocation_id,)).fetchone()
    if alloc is None:
        raise ValueError(f"Allocation not found: {allocation_id}")
    if decision not in ("approved", "declined_with_constraint"):
        raise ValueError("decision must be 'approved' or 'declined_with_constraint'")

    conn.execute(
        "UPDATE allocations SET staff_approval_status = ?, staff_feedback = ?, updated_at = ? WHERE id = ?",
        (decision, feedback, now_iso, allocation_id),
    )
    log_activity(
        conn,
        entity_type="allocation",
        entity_id=allocation_id,
        event_type=f"STAFF_{decision.upper()}",
        actor_role="staff",
        payload={"person_id": alloc["person_id"], "feedback": feedback},
    )
    event_bus.publish("staff_checkin_updated", {"allocation_id": allocation_id, "request_id": alloc["request_id"], "decision": decision})
    return {"allocation_id": allocation_id, "staff_approval_status": decision, "feedback": feedback}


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
        raise ValueError(f"Plan not found: {plan_id}")

    req = conn.execute("SELECT * FROM staffing_requests WHERE id = ?", (plan["request_id"],)).fetchone()
    if req is None:
        raise ValueError("Request not found")

    allocs = conn.execute(
        "SELECT * FROM allocations WHERE plan_id = ? AND status = 'proposed'",
        (plan_id,),
    ).fetchall()
    if not allocs:
        raise ValueError("No proposed allocations found for this plan.")

    # R5 Hard Overbooking Check (0% overbooking > 1.0 FTE except 1h remote workshops with 0.0 FTE!)
    is_remote_ws = req["kind"] == "workshop" and req["work_mode"] == "remote_ok"
    for a in allocs:
        if not is_remote_ws and float(a["allocated_fte"]) > 0.0:
            av = compute_person_window_availability(
                conn, str(a["person_id"]), str(a["start_date"]), str(a["end_date"]), exclude_request_id=str(req["id"])
            )
            if av.min_free_fte + 1e-6 < float(a["allocated_fte"]):
                p_name = conn.execute("SELECT full_name FROM people WHERE id = ?", (a["person_id"],)).fetchone()["full_name"]
                raise ValueError(
                    f"R5 Overbooking blocked: {p_name} only has {int(av.min_free_fte * 100)}% free FTE "
                    f"for {a['start_date']} -> {a['end_date']} (requested {int(float(a['allocated_fte']) * 100)}%)."
                )

    # If upgrading pre-kickoff (Variant 1D), release old confirmed allocations on the SAME request first!
    released_old_ids: list[str] = []
    if plan["strategy"] == "upgrade_rescan":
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

    # Confirm allocations & update project/request status
    for a in allocs:
        staff_status = "approved" if force_staff_approval else a["staff_approval_status"]
        conn.execute(
            "UPDATE allocations SET status = 'confirmed', staff_approval_status = ?, updated_at = ? WHERE id = ?",
            (staff_status, now_iso, a["id"]),
        )
        # Cancel any competing PROPOSED soft-holds on the same person that now violate capacity (Variant 1F-Collision!)
        if not is_remote_ws and float(a["allocated_fte"]) > 0.0:
            other_props = conn.execute(
                """
                SELECT id, request_id FROM allocations
                WHERE person_id = ? AND status = 'proposed' AND request_id != ?
                  AND start_date <= ? AND end_date >= ?
                """,
                (a["person_id"], req["id"], a["end_date"], a["start_date"]),
            ).fetchall()
            for op in other_props:
                conn.execute(
                    "UPDATE allocations SET status = 'cancelled', updated_at = ? WHERE id = ?",
                    (now_iso, op["id"]),
                )
                conn.execute(
                    "UPDATE staffing_requests SET status = 'ready', updated_at = ? WHERE id = ? AND status = 'proposed'",
                    (now_iso, op["request_id"]),
                )
                log_activity(
                    conn,
                    entity_type="allocation",
                    entity_id=str(op["id"]),
                    event_type="COLLISION_SUPERSEDED",
                    actor_role="system",
                    payload={"winner_request_id": req["id"], "person_id": a["person_id"]},
                )

    conn.execute(
        "UPDATE staffing_plans SET al_approval_status = 'approved', decided_at = COALESCE(decided_at, ?) WHERE id = ?",
        (now_iso, plan_id),
    )
    conn.execute(
        "UPDATE staffing_requests SET status = 'confirmed', confirmed_at = ?, updated_at = ? WHERE id = ?",
        (now_iso, now_iso, req["id"]),
    )
    conn.execute(
        "UPDATE projects SET commercial_stage = CASE WHEN commercial_stage = 'pipeline' THEN 'active' ELSE commercial_stage END, updated_at = ? WHERE id = ?",
        (now_iso, req["project_id"]),
    )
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
    }


def apply_cutover_change(
    conn: sqlite3.Connection,
    *,
    project_id: str,
    evaluated: EvaluatedChangeOfPlanResult,
    reference_date: dt.date,
) -> dict[str, Any]:
    """Execute a validated T2 Change of Plan against SQLite with strict R7 past immutability!

    Supports:
    - Variant 1D (pre-kickoff shift -> triggers `upgrade_rescan` scan!)
    - Variant 1E (mid-flight replacement -> freezes past `start..cutover-1d` as `completed`, preserves Alice, scans Slot 2!)
    - Variant 1F-D2 (mid-flight cancel -> freezes past `completed`, creates `released` lineage for future, cancels project!)
    """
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
        if act.action_type == "cancel_project":
            conn.execute(
                "UPDATE projects SET commercial_stage = 'cancelled', updated_at = ? WHERE id = ?",
                (now_iso, project_id),
            )
            req_rows = conn.execute("SELECT id FROM staffing_requests WHERE project_id = ?", (project_id,)).fetchall()
            for rr in req_rows:
                rid = str(rr["id"])
                allocs = conn.execute(
                    "SELECT * FROM allocations WHERE request_id = ? AND status IN ('confirmed', 'proposed')",
                    (rid,),
                ).fetchall()
                for a in allocs:
                    a_s, a_e = parse_date(a["start_date"]), parse_date(a["end_date"])
                    if a["status"] == "proposed" or a_s >= cutover_d:
                        conn.execute(
                            "UPDATE allocations SET status = 'released', updated_at = ? WHERE id = ?",
                            (now_iso, a["id"]),
                        )
                        released_ids.append(str(a["id"]))
                    elif a_e >= cutover_d:
                        # R7 IMMUTABLE SPLIT: freeze past as 'completed', log future as 'released' via lineage!
                        conn.execute(
                            "UPDATE allocations SET end_date = ?, status = 'completed', updated_at = ? WHERE id = ?",
                            (day_before, now_iso, a["id"]),
                        )
                        completed_ids.append(str(a["id"]))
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
                                rel_id, a["request_id"], a["plan_id"], a["slot_index"], a["person_id"],
                                cutover_d.isoformat(), a["end_date"], a["allocated_fte"], a["adhoc_hours"],
                                a["role_in_slot"], a["staff_approval_status"], a["id"],
                            ),
                        )
                        released_ids.append(rel_id)
                conn.execute(
                    "UPDATE staffing_requests SET status = 'cancelled', updated_at = ? WHERE id = ?",
                    (now_iso, rid),
                )

        elif act.action_type == "replace_specialist" and act.target_person_name:
            # Find the affected confirmed allocation(s) for target_person_name
            target_allocs = conn.execute(
                """
                SELECT a.* FROM allocations a
                JOIN people p ON p.id = a.person_id
                JOIN staffing_requests sr ON sr.id = a.request_id
                WHERE sr.project_id = ?
                  AND LOWER(p.full_name) = LOWER(?)
                  AND a.status IN ('confirmed', 'proposed')
                """,
                (project_id, act.target_person_name),
            ).fetchall()
            for a in target_allocs:
                a_s, a_e = parse_date(a["start_date"]), parse_date(a["end_date"])
                # Record unavailability in time_off so the outgoing person isn't re-matched on that window!
                if a_e >= cutover_d:
                    conn.execute(
                        """
                        INSERT INTO time_off (id, person_id, start_date, end_date, fte_unavailable, reason)
                        VALUES (?, ?, ?, ?, 1.0, 'unavailable')
                        """,
                        (f"TO-{uuid.uuid4().hex[:6].upper()}", a["person_id"], cutover_d.isoformat(), a["end_date"]),
                    )
                if a_s < cutover_d <= a_e:
                    # R7 IMMUTABLE SPLIT: past frozen as completed, future marked released
                    conn.execute(
                        "UPDATE allocations SET end_date = ?, status = 'completed', updated_at = ? WHERE id = ?",
                        (day_before, now_iso, a["id"]),
                    )
                    completed_ids.append(str(a["id"]))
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
                            rel_id, a["request_id"], a["plan_id"], a["slot_index"], a["person_id"],
                            cutover_d.isoformat(), a["end_date"], a["allocated_fte"], a["adhoc_hours"],
                            a["role_in_slot"], a["staff_approval_status"], a["id"],
                        ),
                    )
                    released_ids.append(rel_id)
                else:
                    conn.execute(
                        "UPDATE allocations SET status = 'released', updated_at = ? WHERE id = ?",
                        (now_iso, a["id"]),
                    )
                    released_ids.append(str(a["id"]))

                # Compute replacement candidates for ONLY the cutover window (preserving continuing teammates!)
                from backend.domains.staffing.matcher import match_candidates_for_request

                local_repl = match_candidates_for_request(
                    conn, str(a["request_id"]), override_start_date=cutover_d, override_end_date=a_e, allow_cross_region=False
                )
                xr_repl = match_candidates_for_request(
                    conn, str(a["request_id"]), override_start_date=cutover_d, override_end_date=a_e, allow_cross_region=True
                )
                # Filter out people already confirmed on this request
                continuing_pids = {
                    str(r["person_id"])
                    for r in conn.execute(
                        "SELECT person_id FROM allocations WHERE request_id = ? AND status = 'confirmed'",
                        (a["request_id"],),
                    ).fetchall()
                }
                seen: set[str] = set()
                repl_list: list[dict[str, Any]] = []
                for c in local_repl + xr_repl:
                    if c.person_id in continuing_pids or c.person_id in seen or c.availability_status != "full":
                        continue
                    seen.add(c.person_id)
                    repl_list.append(c.to_dict())

                conn.execute(
                    "UPDATE staffing_requests SET status = 'partial', updated_at = ? WHERE id = ?",
                    (now_iso, a["request_id"]),
                )
                replan_options[str(a["request_id"])] = {
                    "mode": "midflight_slot_replacement",
                    "slot_index": int(a["slot_index"]),
                    "cutover_date": cutover_d.isoformat(),
                    "end_date": a["end_date"],
                    "outgoing_person": act.target_person_name,
                    "preserved_alloc_ids": evaluated.preserved_alloc_ids,
                    "replacement_candidates": repl_list[:10],
                }

        elif act.action_type in ("shift_dates", "extend_end_date", "shorten_end_date") and act.target_req_id:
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
            # Re-scan! If pre-kickoff + Plan B (Variant 1D), runs `is_upgrade_rescan=True`!
            replan_options[act.target_req_id] = generate_staffing_plans(
                conn, act.target_req_id, is_upgrade_rescan=evaluated.upgrade_opportunity_check
            )

        elif act.action_type == "change_contract_value" and act.new_contract_value_usd is not None:
            conn.execute(
                "UPDATE projects SET contract_value_usd = ?, updated_at = ? WHERE id = ?",
                (act.new_contract_value_usd, now_iso, project_id),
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
        raise ValueError(f"Request not found: {request_id}")

    conn.execute(
        "UPDATE staffing_requests SET status = 'unfilled', unfilled_since = COALESCE(unfilled_since, ?), updated_at = ? WHERE id = ?",
        (now_iso, now_iso, request_id),
    )
    alert_id = f"ALERT-{uuid.uuid4().hex[:6].upper()}"
    open_fte = round(float(req["headcount_needed"]) * float(req["fte_per_slot"]), 2)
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
    return {"request_id": request_id, "status": "unfilled", "alert_id": alert_id}

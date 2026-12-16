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
from backend.core.taxonomy import CANONICAL_SKILL_SLUGS
from backend.domains.intake.schemas import EvaluatedIntakeResult
from backend.domains.staffing.plan_b import generate_staffing_plans
from backend.domains.staffing.schemas import EvaluatedChangeOfPlanResult
from backend.domains.talent.capacity import (
    compute_person_window_availability,
    iter_working_days,
    parse_date,
)


def _existing_request_fingerprint(conn: sqlite3.Connection, row: sqlite3.Row) -> tuple[Any, ...]:
    """Canonical business-spec fingerprint of an existing staffing_request row for surgical T1b diffing."""
    lg_rows = conn.execute(
        "SELECT language_code, min_level FROM request_languages WHERE request_id = ?",
        (row["id"],),
    ).fetchall()
    langs = tuple(sorted((str(r["language_code"]).strip().lower(), str(r["min_level"]).strip().lower()) for r in lg_rows))
    skills = tuple(
        sorted({s.strip().lower() for s in str(row["skills_summary"] or "").split(",") if s.strip()})
    )
    return (
        str(row["kind"]),
        str(row["commercial_scope"]),
        int(row["headcount_needed"] or 1),
        round(float(row["fte_per_slot"] or 0.0), 4),
        round(float(row["adhoc_hours"] or 0.0), 4),
        str(row["start_date"]).strip() if row["start_date"] else None,
        str(row["end_date"]).strip() if row["end_date"] else None,
        str(row["workshop_datetime_utc"]).strip() if row["workshop_datetime_utc"] else None,
        str(row["region"]).strip().upper() if row["region"] else None,
        str(row["city"]).strip().lower() if row["city"] else None,
        str(row["work_mode"]).strip().lower() if row["work_mode"] else None,
        str(row["min_seniority"]).strip().lower() if row["min_seniority"] else None,
        bool(row["exclusive_focus"]),
        skills,
        langs,
    )


def _evaluated_request_fingerprint(req: Any) -> tuple[Any, ...]:
    """Canonical business-spec fingerprint of an EvaluatedRequest for surgical T1b diffing."""
    langs = tuple(
        sorted((str(lg.language_code).strip().lower(), str(lg.min_level).strip().lower()) for lg in req.required_languages)
    )
    skills = tuple(
        sorted({s.strip().lower() for s in (list(req.primary_skill_slugs) + list(req.emerging_skills)) if s.strip()})
    )
    return (
        str(req.kind),
        str(req.commercial_scope),
        int(req.headcount_needed or 1),
        round(float(req.fte_per_slot or 0.0), 4),
        round(float(req.adhoc_hours or 0.0), 4),
        str(req.start_date).strip() if req.start_date else None,
        str(req.end_date).strip() if req.end_date else None,
        str(req.workshop_datetime_iso).strip() if req.workshop_datetime_iso else None,
        str(req.region).strip().upper() if req.region else None,
        str(req.city).strip().lower() if req.city else None,
        str(req.work_mode).strip().lower() if req.work_mode else None,
        str(req.min_seniority).strip().lower() if req.min_seniority else None,
        bool(req.exclusive_focus),
        skills,
        langs,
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


def persist_intake_result(
    conn: sqlite3.Connection,
    evaluated: EvaluatedIntakeResult,
    *,
    account_lead_name: str = "Account Lead",
    project_id: str | None = None,
    thread_id: str | None = None,
) -> dict[str, Any]:
    """Create or update a Project + StaffingRequest(s) from a validated T1/T1b result."""
    if evaluated.overall_status == "cancelled" and project_id:
        now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        today_d = dt.date.today()
        day_before = (today_d - dt.timedelta(days=1)).isoformat()
        conn.execute(
            "UPDATE projects SET commercial_stage = 'cancelled', updated_at = ? WHERE id = ?",
            (now_iso, project_id),
        )
        for rr in conn.execute("SELECT id FROM staffing_requests WHERE project_id = ? AND status != 'cancelled'", (project_id,)).fetchall():
            rid = str(rr["id"])
            for ca in conn.execute("SELECT * FROM allocations WHERE request_id = ? AND status = 'confirmed'", (rid,)).fetchall():
                _r7_release_or_split_allocation(
                    conn, ca, cutover_d=today_d, day_before=day_before, now_iso=now_iso, completed_ids=[], released_ids=[]
                )
            _supersede_request_active_plans(conn, rid, now_iso)
            conn.execute("UPDATE staffing_requests SET status = 'cancelled', updated_at = ? WHERE id = ?", (now_iso, rid))
            _close_open_alerts_for_request(conn, rid, "Request cancelled in intake")
        event_bus.publish("project_cancelled", {"project_id": project_id})
        return {"project_id": project_id, "request_ids": [], "status": "cancelled"}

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
        resolved_title = evaluated.project_title
        if not resolved_title and evaluated.customer_name and evaluated.customer_name != "Unnamed Customer":
            cur_proj = conn.execute("SELECT customer_name, title FROM projects WHERE id = ?", (project_id,)).fetchone()
            if cur_proj:
                old_cust = str(cur_proj["customer_name"] or "")
                old_title = str(cur_proj["title"] or "")
                if old_title.startswith("Unnamed Customer") or old_title == f"{old_cust} Staffing Engagement":
                    resolved_title = f"{evaluated.customer_name} Staffing Engagement"
        conn.execute(
            """
            UPDATE projects
            SET customer_name = COALESCE(?, customer_name),
                title = COALESCE(?, title),
                contract_value_usd = COALESCE(?, contract_value_usd),
                contract_start_date = COALESCE(?, contract_start_date),
                contract_end_date = COALESCE(?, contract_end_date),
                commercial_stage = CASE WHEN commercial_stage = 'cancelled' THEN 'pipeline' ELSE commercial_stage END,
                exclusive_focus = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                evaluated.customer_name,
                resolved_title,
                evaluated.contract_value_usd,
                c_start,
                c_end,
                1 if evaluated.exclusive_focus else 0,
                now_iso,
                project_id,
            ),
        )
        # Surgical diff against existing non-cancelled requests:
        # Preserve confirmed requests AND untouched sibling requests in-place (keeping their request_id,
        # active PROPOSED plans in AL queue, soft-holds, and specialist decline history!).
        # Only cancel/replace requests that were actually removed or had their staffing specs modified.
        existing_reqs = conn.execute(
            "SELECT * FROM staffing_requests WHERE project_id = ? AND status != 'cancelled' ORDER BY created_at ASC",
            (project_id,),
        ).fetchall()
        existing_fps = [_existing_request_fingerprint(conn, er) for er in existing_reqs]
        evaluated_fps = [_evaluated_request_fingerprint(rq) for rq in evaluated.requests]

        preserved_by_eval_idx: dict[int, str] = {}
        matched_existing_positions: set[int] = set()

        # Pass 1: Always preserve already-confirmed phases first (exact fingerprint, else same index WITH same kind)
        for pos, er in enumerate(existing_reqs):
            if er["status"] != "confirmed":
                continue
            target_idx = next(
                (i for i, fp in enumerate(evaluated_fps) if i not in preserved_by_eval_idx and fp == existing_fps[pos]),
                pos
                if pos < len(evaluated.requests)
                and pos not in preserved_by_eval_idx
                and str(er["kind"]) == str(evaluated.requests[pos].kind)
                else None,
            )
            if target_idx is not None:
                preserved_by_eval_idx[target_idx] = str(er["id"])
                matched_existing_positions.add(pos)

        # Pass 2: Preserve any untouched non-confirmed request whose business-spec fingerprint is unchanged
        for eval_idx, eval_fp in enumerate(evaluated_fps):
            if eval_idx in preserved_by_eval_idx:
                continue
            match_pos = next(
                (
                    pos
                    for pos, ex_fp in enumerate(existing_fps)
                    if pos not in matched_existing_positions and ex_fp == eval_fp
                ),
                None,
            )
            if match_pos is not None:
                preserved_by_eval_idx[eval_idx] = str(existing_reqs[match_pos]["id"])
                matched_existing_positions.add(match_pos)

        unmatched_existing = [
            er for pos, er in enumerate(existing_reqs) if pos not in matched_existing_positions and er["status"] != "confirmed"
        ]
        unmatched_ids = {str(er["id"]) for er in unmatched_existing}
        if unmatched_ids:
            # Break intra-project preceded_by_request_id FKs referencing removed/replaced drafts before delete/cancel
            placeholders = ",".join("?" for _ in unmatched_ids)
            conn.execute(
                f"UPDATE staffing_requests SET preceded_by_request_id = NULL WHERE id IN ({placeholders}) OR preceded_by_request_id IN ({placeholders})",
                (*unmatched_ids, *unmatched_ids),
            )

        for er in unmatched_existing:
            if er["status"] in ("needs_info", "ready"):
                has_history = bool(
                    conn.execute("SELECT 1 FROM staffing_plans WHERE request_id = ? LIMIT 1", (er["id"],)).fetchone()
                    or conn.execute("SELECT 1 FROM allocations WHERE request_id = ? LIMIT 1", (er["id"],)).fetchone()
                    or conn.execute("SELECT 1 FROM briefs WHERE request_id = ? LIMIT 1", (er["id"],)).fetchone()
                )
                if has_history:
                    conn.execute(
                        "UPDATE staffing_requests SET status = 'cancelled', updated_at = ? WHERE id = ?",
                        (now_iso, er["id"]),
                    )
                else:
                    conn.execute("DELETE FROM staffing_requests WHERE id = ?", (er["id"],))
            elif er["status"] in ("proposed", "unfilled", "partial"):
                _supersede_request_active_plans(conn, str(er["id"]), now_iso)
                if er["status"] == "partial":
                    today_d = dt.date.today()
                    day_before = (today_d - dt.timedelta(days=1)).isoformat()
                    for ca in conn.execute(
                        "SELECT * FROM allocations WHERE request_id = ? AND status = 'confirmed'", (er["id"],)
                    ).fetchall():
                        _r7_release_or_split_allocation(
                            conn, ca, cutover_d=today_d, day_before=day_before, now_iso=now_iso, completed_ids=[], released_ids=[]
                        )
                conn.execute(
                    "UPDATE staffing_requests SET status = 'cancelled', updated_at = ? WHERE id = ?",
                    (now_iso, er["id"]),
                )
                _close_open_alerts_for_request(conn, str(er["id"]), "Superseded by updated intake request")
                log_activity(
                    conn,
                    entity_type="request",
                    entity_id=str(er["id"]),
                    event_type="PROPOSED_SUPERSEDED_BY_INTAKE_UPDATE",
                    actor_role="account_lead",
                    payload={"project_id": project_id},
                )
    else:
        preserved_by_eval_idx = {}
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
    for idx, _req in enumerate(evaluated.requests):
        if idx in preserved_by_eval_idx:
            created_ids.append(preserved_by_eval_idx[idx])
        else:
            created_ids.append(f"REQ-{uuid.uuid4().hex[:6].upper()}")

    for idx, req in enumerate(evaluated.requests):
        if idx in preserved_by_eval_idx:
            # Preserve confirmed or untouched sibling request in-place (keeping plans, soft-holds & decline history!)
            continue
        rid = created_ids[idx]
        prev_id = (
            created_ids[req.preceded_by_index]
            if req.preceded_by_index is not None and 0 <= req.preceded_by_index < len(created_ids) and req.preceded_by_index != idx
            else None
        )
        skills_summary = ", ".join(req.primary_skill_slugs + req.emerging_skills)
        expansion = {
            "explicit_primary_skills": req.explicit_primary_skill_slugs,
            "expanded_from_jobs": req.expanded_from_jobs,
            "weighted_skills": req.weighted_skills,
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
            w = float(req.weighted_skills.get(sk, 1.0))
            conn.execute(
                "INSERT OR IGNORE INTO request_skills (request_id, skill_id, requirement_type, weight) VALUES (?, ?, 'must_have', ?)",
                (rid, sk_id, w),
            )
        for sk in req.emerging_skills:
            sk_id = ensure_skill_id(conn, sk)
            conn.execute(
                "INSERT OR IGNORE INTO request_skills (request_id, skill_id, requirement_type, weight) VALUES (?, ?, 'must_have', 1.0)",
                (rid, sk_id),
            )
        for sk in req.adjacent_skill_slugs:
            sk_id = ensure_skill_id(conn, sk)
            conn.execute(
                "INSERT OR IGNORE INTO request_skills (request_id, skill_id, requirement_type, weight) VALUES (?, ?, 'nice_to_have', 0.5)",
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

    # Second pass after all inserts: refresh preceded_by_request_id on preserved requests if a sibling phase changed
    for idx, req in enumerate(evaluated.requests):
        if idx not in preserved_by_eval_idx:
            continue
        rid = created_ids[idx]
        prev_id = (
            created_ids[req.preceded_by_index]
            if req.preceded_by_index is not None and 0 <= req.preceded_by_index < len(created_ids) and req.preceded_by_index != idx
            else None
        )
        conn.execute(
            "UPDATE staffing_requests SET preceded_by_request_id = ? WHERE id = ? AND COALESCE(preceded_by_request_id, '') != COALESCE(?, '')",
            (prev_id, rid, prev_id),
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
    req = conn.execute("SELECT * FROM staffing_requests WHERE id = ?", (request_id,)).fetchone()
    if req is None:
        raise ValueError(f"Request not found: {request_id}")
    if str(req["status"]) in ("cancelled", "needs_info", "partial"):
        raise ValueError(
            f"Cannot propose a full plan for request {request_id} in status '{req['status']}'."
        )
    slots = plan_dict.get("slots") or []
    if not slots:
        raise ValueError("Cannot propose a plan with 0 slots.")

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
    if str(plan["al_approval_status"]) not in ("draft", "sent_to_al"):
        raise ValueError(
            f"Plan {plan_id} is already '{plan['al_approval_status']}' and is no longer awaiting AL decision."
        )
    req_row = conn.execute("SELECT status FROM staffing_requests WHERE id = ?", (plan["request_id"],)).fetchone()
    if req_row is None or str(req_row["status"]) != "proposed":
        raise ValueError(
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
        raise ValueError(f"Allocation not found: {allocation_id}")
    if decision not in ("approved", "declined_with_constraint"):
        raise ValueError("decision must be 'approved' or 'declined_with_constraint'")
    if str(alloc["status"]) != "proposed":
        raise ValueError(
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
        # Cleanly release any sibling proposed soft-holds belonging to the superseded plan
        conn.execute(
            "UPDATE allocations SET status = 'cancelled', updated_at = ? WHERE plan_id = ? AND status = 'proposed' AND id != ?",
            (now_iso, plan_id, allocation_id),
        )

    # Return request to 'ready' (or 'confirmed' if upgrading an already-confirmed request!)
    restored_status = _restore_request_status_after_proposal_cleared(conn, request_id, now_iso)

    # Immediately compute replacement plans with the declined specialist auto-excluded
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
        raise ValueError(f"Plan not found: {plan_id}")
    if str(plan["al_approval_status"]) in ("superseded", "rejected"):
        raise ValueError(f"Plan {plan_id} is already {plan['al_approval_status']}.")

    allocs = conn.execute(
        "SELECT id FROM allocations WHERE plan_id = ? AND status = 'proposed'",
        (plan_id,),
    ).fetchall()
    if not allocs:
        raise ValueError(f"Plan {plan_id} has no active proposed allocations to withdraw.")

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
        raise ValueError(f"Plan not found: {plan_id}")

    if str(plan["al_approval_status"]) in ("superseded", "rejected"):
        raise ValueError(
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
        raise ValueError(
            f"Cannot confirm plan {plan_id}: specialist(s) declined ({names}). Match and propose a replacement."
        )

    req = conn.execute("SELECT * FROM staffing_requests WHERE id = ?", (plan["request_id"],)).fetchone()
    if req is None:
        raise ValueError("Request not found")
    if str(req["status"]) == "cancelled":
        raise ValueError(f"Cannot confirm plan {plan_id}: request {req['id']} is cancelled.")

    allocs = conn.execute(
        "SELECT * FROM allocations WHERE plan_id = ? AND status = 'proposed'",
        (plan_id,),
    ).fetchall()
    if not allocs:
        raise ValueError("No proposed allocations found for this plan.")

    # Also block confirming any specialist who previously declined THIS request on an earlier plan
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
        raise ValueError(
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
                raise ValueError(
                    f"R2 Exclusive Focus blocked: {p_name} is assigned to a war-room exclusive engagement during {a['start_date']} -> {a['end_date']}."
                )
            if av.max_pto_fte >= 1.0 - 1e-6:
                raise ValueError(
                    f"PTO blocked: {p_name} is on full-day time off during {a['start_date']} -> {a['end_date']}."
                )
            if av.weekly_adhoc_hours + adhoc_a > max_adhoc + 1e-6:
                raise ValueError(
                    f"R4 Ad-hoc cap blocked: {p_name} would exceed {max_adhoc:.1f}h/week ad-hoc limit."
                )
        elif fte_a > 0.0:
            if av.min_free_fte + 1e-6 < fte_a:
                raise ValueError(
                    f"R5 Overbooking blocked: {p_name} only has {int(av.min_free_fte * 100)}% free FTE "
                    f"for {a['start_date']} -> {a['end_date']} (requested {int(fte_a * 100)}%)."
                )
            for wd in iter_working_days(parse_date(a["start_date"]), parse_date(a["end_date"])):
                key = (pid, wd)
                intra_plan_daily_fte[key] = intra_plan_daily_fte.get(key, 0.0) + fte_a
                if intra_plan_daily_fte[key] > av.min_free_fte + 1e-6:
                    raise ValueError(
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

    # 1. Check most recently released slot whose end_date is not yet covered by a confirmed allocation on that slot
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

    # 2. Fallback: headcount increased mid-flight (missing slot_index with no released allocation)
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
        raise ValueError(f"Request not found: {request_id}")

    cutover = describe_partial_cutover(conn, request_id)
    if cutover is None:
        raise ValueError(f"Request {request_id} is not in 'partial' state (current status: {req['status']}).")

    from backend.domains.staffing.matcher import match_candidates_for_request

    cutover_d = parse_date(cutover["cutover_date"])
    end_d = parse_date(cutover["end_date"])
    local_repl = match_candidates_for_request(
        conn, request_id, override_start_date=cutover_d, override_end_date=end_d, allow_cross_region=False
    )
    xr_repl = (
        match_candidates_for_request(
            conn, request_id, override_start_date=cutover_d, override_end_date=end_d, allow_cross_region=True
        )
        if str(req["work_mode"] or "") == "remote_ok"
        else []
    )
    excluded_pids = {
        str(r["person_id"])
        for r in conn.execute(
            "SELECT person_id FROM allocations WHERE request_id = ? AND status = 'confirmed'",
            (request_id,),
        ).fetchall()
    }
    if cutover.get("outgoing_person_id"):
        excluded_pids.add(str(cutover["outgoing_person_id"]))

    seen: set[str] = set()
    candidates: list[dict[str, Any]] = []
    for c in local_repl + xr_repl:
        if c.person_id in excluded_pids or c.person_id in seen or c.availability_status != "full":
            continue
        seen.add(c.person_id)
        candidates.append(c.to_dict())

    return {
        **cutover,
        "candidates": candidates[:12],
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
    """1-click confirmation of a mid-flight replacement specialist with R5 zero-overbooking & duplicate-slot guards."""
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
        raise ValueError(f"Request not found: {request_id}")
    if str(req["status"]) != "partial":
        raise ValueError(
            f"Cannot assign mid-flight replacement on request {request_id}: status is '{req['status']}' (expected 'partial')."
        )
    if parse_date(end_date) < parse_date(start_date):
        raise ValueError(f"Invalid replacement dates: end_date ({end_date}) < start_date ({start_date}).")
    if allocated_fte < 0.0 or allocated_fte > 1.0:
        raise ValueError(f"Invalid allocated_fte: {allocated_fte} (must be between 0.0 and 1.0).")

    # Guard against double-click / duplicate slot confirmation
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
        raise ValueError(f"Slot {slot_index} is already confirmed for {start_date} -> {end_date}.")

    # Guard against double-booking a teammate who is ALREADY confirmed on another slot of this request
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
        raise ValueError(
            f"Specialist is already confirmed on Slot {same_req_person['slot_index']} of this request during {start_date} -> {end_date}."
        )

    is_remote_ws = req["kind"] == "workshop" and req["work_mode"] == "remote_ok"
    if not is_remote_ws and allocated_fte > 0.0:
        av = compute_person_window_availability(
            conn, person_id, start_date, end_date, exclude_request_id=request_id
        )
        if av.min_free_fte + 1e-6 < allocated_fte:
            p_row = conn.execute("SELECT full_name FROM people WHERE id = ?", (person_id,)).fetchone()
            p_name = str(p_row["full_name"]) if p_row else person_id
            raise ValueError(
                f"R5 Overbooking blocked: {p_name} only has {int(av.min_free_fte * 100)}% free FTE "
                f"for {start_date} -> {end_date} (requested {int(allocated_fte * 100)}%)."
            )

    aid = f"ALLOC-{uuid.uuid4().hex[:6].upper()}"
    conn.execute(
        """
        INSERT INTO allocations (
            id, request_id, slot_index, person_id, start_date, end_date,
            allocated_fte, role_in_slot, is_handover_overlap, status, staff_approval_status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'relay_incoming', 1, 'confirmed', 'approved')
        """,
        (aid, request_id, slot_index, person_id, start_date, end_date, allocated_fte),
    )

    # Arbitrate any competing PROPOSED soft-holds on this replacement specialist in OTHER requests (R5)!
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

    # Transition request back to 'confirmed' once all required slots have confirmed coverage through end_date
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
        "request_status": new_req_status,
        "superseded_collisions": superseded_collisions,
    }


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
                rel_id, alloc["request_id"], alloc["plan_id"], alloc["slot_index"], alloc["person_id"],
                cutover_d.isoformat(), alloc["end_date"], alloc["allocated_fte"], alloc["adhoc_hours"],
                alloc["role_in_slot"], alloc["staff_approval_status"], alloc["id"],
            ),
        )
        released_ids.append(rel_id)
    else:
        # Allocation ended strictly before cutover_d -> mark completed cleanly
        conn.execute(
            "UPDATE allocations SET status = 'completed', updated_at = ? WHERE id = ?",
            (now_iso, alloc["id"]),
        )
        completed_ids.append(str(alloc["id"]))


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
            # Find affected allocation(s) for target_person_name (scoped to target_req_id when provided!)
            if act.target_req_id:
                target_allocs = conn.execute(
                    """
                    SELECT a.* FROM allocations a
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
                # Never overwrite already-realized past phases (R7 immutability)!
                if a_e < cutover_d:
                    conn.execute(
                        "UPDATE allocations SET status = 'completed', updated_at = ? WHERE id = ?",
                        (now_iso, a["id"]),
                    )
                    completed_ids.append(str(a["id"]))
                    continue

                # Record unavailability in time_off so outgoing person isn't re-matched on that window!
                eff_cutover_d = max(cutover_d, a_s)
                conn.execute(
                    """
                    INSERT INTO time_off (id, person_id, start_date, end_date, fte_unavailable, reason)
                    VALUES (?, ?, ?, ?, 1.0, 'unavailable')
                    """,
                    (f"TO-{uuid.uuid4().hex[:6].upper()}", a["person_id"], eff_cutover_d.isoformat(), a["end_date"]),
                )

                # If allocation was only PROPOSED (0 confirmed), cleanly supersede its plan back to 'ready'!
                if str(a["status"]) == "proposed":
                    _supersede_request_active_plans(conn, str(a["request_id"]), now_iso)
                    released_ids.append(str(a["id"]))
                    _restore_request_status_after_proposal_cleared(conn, str(a["request_id"]), now_iso)
                    replan_options[str(a["request_id"])] = generate_staffing_plans(conn, str(a["request_id"]))
                    continue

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
                    conn, str(a["request_id"]), override_start_date=eff_cutover_d, override_end_date=a_e, allow_cross_region=False
                )
                xr_repl = match_candidates_for_request(
                    conn, str(a["request_id"]), override_start_date=eff_cutover_d, override_end_date=a_e, allow_cross_region=True
                )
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
                    "cutover_date": eff_cutover_d.isoformat(),
                    "end_date": a["end_date"],
                    "allocated_fte": float(a["allocated_fte"]),
                    "outgoing_person": act.target_person_name,
                    "preserved_alloc_ids": evaluated.preserved_alloc_ids,
                    "replacement_candidates": repl_list[:10],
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
                # Changing dates on an unconfirmed PROPOSED plan supersedes the stale plan cleanly!
                _supersede_request_active_plans(conn, act.target_req_id, now_iso)
                _restore_request_status_after_proposal_cleared(conn, act.target_req_id, now_iso)
            elif act.action_type == "shorten_end_date" and act.new_end_date:
                # Trim confirmed allocation tails beyond max(reference_date - 1d, new_end_date) so R7 past stays immutable!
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
                                    next_day_iso, a["end_date"], a["allocated_fte"], a["adhoc_hours"],
                                    a["role_in_slot"], a["staff_approval_status"], a["id"],
                                ),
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
                # Never flip an unconfirmed request into 'partial'! Supersede stale proposal cleanly back to 'ready'.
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
                # If a 'partial' request dropped headcount down to already-confirmed slots, restore 'confirmed'!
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
            # Only overwrite request-wide fte_per_slot when targeting all slots (or single-person request)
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
                    cont_id = f"ALLOC-{uuid.uuid4().hex[:6].upper()}"
                    conn.execute(
                        """
                        INSERT INTO allocations (
                            id, request_id, plan_id, slot_index, person_id, start_date, end_date,
                            allocated_fte, adhoc_hours, role_in_slot, status, staff_approval_status,
                            cutover_from_allocation_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'confirmed', ?, ?)
                        """,
                        (
                            cont_id, a["request_id"], a["plan_id"], a["slot_index"], a["person_id"],
                            fte_cut.isoformat(), a["end_date"], new_fte_val, a["adhoc_hours"],
                            a["role_in_slot"], a["staff_approval_status"], a["id"],
                        ),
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
    if str(req["status"]) in ("cancelled", "confirmed"):
        raise ValueError(f"Cannot escalate request {request_id} in status '{req['status']}'.")

    # Cleanly supersede any active proposed plans & soft-holds so zero AL ghosts or zombie holds remain!
    if str(req["status"]) == "proposed":
        _supersede_request_active_plans(conn, request_id, now_iso)

    # Compute accurate open FTE (for 'partial', subtract confirmed per-slot FTE and keep status='partial'!)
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

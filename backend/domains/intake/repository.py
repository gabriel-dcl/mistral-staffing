"""Intake Repository — SQLite persistence, thread queries, and authoritative prior-state builder.

Owns:
- Account Lead intake thread queries (`list_intake_threads`, `get_intake_thread`).
- Authoritative DB -> `prior_state` projection (including AL-safe R9 `live_staffing_status`).
- T1b vs T2 stage routing check (`project_has_confirmed_staffing`).
- Surgical business-spec fingerprint diffing during T1b updates (`persist_intake_result`,
  preserving confirmed requests, untouched sibling requests, active PROPOSED AL plans,
  and specialist decline history) + R7-safe project cancellation.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import uuid
from typing import Any

from backend.core.db import ensure_skill_id, log_activity
from backend.core.events import event_bus
from backend.core.exceptions import NotFoundError
from backend.core.threads_repository import get_thread_messages
from backend.domains.intake.schemas import EvaluatedIntakeResult
from backend.domains.staffing.coverage import sync_project_contract_bounds
from backend.domains.staffing.cutover.actions import r7_release_or_split_allocation
from backend.domains.staffing.plans.lifecycle_helpers import (
    close_open_alerts_for_request,
    supersede_request_active_plans,
)


def list_intake_threads(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return all Account Lead intake threads enriched with project metadata and messages."""
    rows = conn.execute(
        """
        SELECT ct.*, pr.customer_name, pr.title AS project_title, pr.contract_value_usd
        FROM conversation_threads ct
        LEFT JOIN projects pr ON pr.id = ct.project_id
        WHERE ct.thread_purpose = 'al_intake'
        ORDER BY ct.created_at DESC
        """
    ).fetchall()
    threads: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["messages"] = get_thread_messages(conn, str(r["id"]))
        threads.append(item)
    return threads


def get_intake_thread(conn: sqlite3.Connection, thread_id: str) -> dict[str, Any]:
    """Return a single intake conversation thread and its messages or raise NotFoundError."""
    row = conn.execute(
        """
        SELECT ct.*, pr.customer_name, pr.title AS project_title, pr.contract_value_usd
        FROM conversation_threads ct
        LEFT JOIN projects pr ON pr.id = ct.project_id
        WHERE ct.id = ?
        """,
        (thread_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"Thread not found: {thread_id}")
    item = dict(row)
    item["messages"] = get_thread_messages(conn, thread_id)
    return item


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


def build_prior_state_from_db(conn: sqlite3.Connection, project_id: str) -> dict[str, Any] | None:
    """Project authoritative SQLite state into T1b `<authoritative_current_state>` (with AL-safe R9 live status)."""
    proj = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if proj is None:
        return None
    req_rows = conn.execute(
        "SELECT * FROM staffing_requests WHERE project_id = ? AND status != 'cancelled' ORDER BY created_at ASC",
        (project_id,),
    ).fetchall()
    reqs_list: list[dict[str, Any]] = []
    for r in req_rows:
        sk_rows = conn.execute(
            """
            SELECT s.slug, rs.requirement_type FROM request_skills rs
            JOIN skills s ON s.id = rs.skill_id WHERE rs.request_id = ?
            """,
            (r["id"],),
        ).fetchall()
        lg_rows = conn.execute(
            "SELECT language_code, min_level FROM request_languages WHERE request_id = ?", (r["id"],)
        ).fetchall()
        exp = json.loads(r["search_expansion_json"] or "{}")

        # Strict R9 Staff-First visibility: Account Lead's `<authoritative_current_state>` NEVER sees
        # internal SM `draft` plans or pre-acceptance specialist names before specialist check-in completes!
        active_plan_row = conn.execute(
            """
            SELECT id, strategy, title, al_approval_status, proposed_start_date, proposed_end_date
            FROM staffing_plans
            WHERE request_id = ? AND al_approval_status IN ('sent_to_al', 'approved', 'bypassed_by_sm')
            ORDER BY created_at DESC LIMIT 1
            """,
            (r["id"],),
        ).fetchone()
        has_internal_draft = (
            active_plan_row is None
            and conn.execute(
                "SELECT 1 FROM staffing_plans WHERE request_id = ? AND al_approval_status = 'draft' LIMIT 1",
                (r["id"],),
            ).fetchone()
            is not None
        )
        visible_plan_id = str(active_plan_row["id"]) if active_plan_row else None
        active_alloc_rows = conn.execute(
            """
            SELECT p.full_name, a.role_in_slot, a.status, a.allocated_fte, a.start_date, a.end_date, a.staff_approval_status
            FROM allocations a JOIN people p ON p.id = a.person_id
            WHERE a.request_id = ?
              AND (a.status = 'confirmed' OR (a.status = 'proposed' AND a.plan_id = ?))
            ORDER BY a.slot_index ASC, a.start_date ASC
            """,
            (r["id"], visible_plan_id or "__none__"),
        ).fetchall()
        req_status = str(r["status"])
        al_status_str = str(active_plan_row["al_approval_status"]) if active_plan_row else ""
        al_approved = al_status_str in ("approved", "bypassed_by_sm")
        all_staff_accepted = bool(active_alloc_rows) and all(
            str(a["staff_approval_status"]) == "approved" for a in active_alloc_rows
        )
        if req_status == "needs_info":
            next_step = "missing_intake_info"
        elif req_status == "ready":
            next_step = "staffing_manager_matching_and_proposal"
        elif req_status == "proposed":
            if has_internal_draft:
                next_step = "specialist_availability_check_in_progress"
            elif al_approved and all_staff_accepted:
                next_step = "staffing_manager_final_confirmation"
            elif not al_approved and not all_staff_accepted:
                next_step = "account_lead_and_specialist_approval"
            elif not al_approved:
                next_step = "account_lead_approval"
            else:
                next_step = "specialist_check_in"
        elif req_status == "confirmed":
            next_step = "confirmed_staffed"
        elif req_status == "partial":
            next_step = "midflight_slot_replacement_in_progress"
        elif req_status == "unfilled":
            next_step = "leadership_unfilled_escalation"
        else:
            next_step = req_status

        live_staffing_status = {
            "request_status": req_status,
            "awaiting_next_step": next_step,
            "active_plan": (
                {
                    "strategy": str(active_plan_row["strategy"]),
                    "title": str(active_plan_row["title"]),
                    "al_approval_status": str(active_plan_row["al_approval_status"]),
                    "proposed_start_date": active_plan_row["proposed_start_date"],
                    "proposed_end_date": active_plan_row["proposed_end_date"],
                }
                if active_plan_row
                else None
            ),
            "assigned_people": [
                {
                    "full_name": str(a["full_name"]),
                    "role_in_slot": str(a["role_in_slot"]),
                    "allocation_status": str(a["status"]),
                    "allocated_fte": float(a["allocated_fte"]),
                    "start_date": str(a["start_date"]),
                    "end_date": str(a["end_date"]),
                    "specialist_accepted": str(a["staff_approval_status"]) == "approved",
                }
                for a in active_alloc_rows
            ],
        }
        reqs_list.append(
            {
                "kind": r["kind"],
                "commercial_scope": r["commercial_scope"],
                "headcount_needed": r["headcount_needed"],
                "fte_per_slot": r["fte_per_slot"],
                "adhoc_hours": r["adhoc_hours"],
                "start_date": r["start_date"],
                "end_date": r["end_date"],
                "workshop_datetime_iso": r["workshop_datetime_utc"],
                "region": r["region"],
                "city": r["city"],
                "work_mode": r["work_mode"],
                "min_seniority": r["min_seniority"],
                "exclusive_focus": bool(r["exclusive_focus"]),
                "required_languages": [
                    {"language_code": lg["language_code"], "min_level": lg["min_level"]} for lg in lg_rows
                ],
                "matched_job_slugs": exp.get("expanded_from_jobs", []),
                "primary_skill_slugs": (
                    exp.get("explicit_primary_skills")
                    if "explicit_primary_skills" in exp
                    else [s["slug"] for s in sk_rows if s["requirement_type"] == "must_have"]
                ),
                "adjacent_skill_slugs": exp.get("adjacent_skill_slugs", []),
                "emerging_skills": exp.get("emerging_skills", []),
                "bio_keywords": exp.get("bio_keywords", []),
                "live_staffing_status": live_staffing_status,
            }
        )
    raw_cust = proj["customer_name"]
    clean_cust = None if raw_cust in (None, "", "Unnamed Customer") else str(raw_cust)
    return {
        "customer_name": clean_cust,
        "project_title": None if (proj["title"] or "").startswith("Unnamed Customer") else proj["title"],
        "contract_value_usd": proj["contract_value_usd"],
        "exclusive_focus": bool(proj["exclusive_focus"]),
        "requests": reqs_list,
    }


def project_has_confirmed_staffing(conn: sqlite3.Connection, project_id: str) -> bool:
    """Route to T2 when a delivery has confirmed allocations OR no incomplete draft remains."""
    rows = conn.execute(
        """
        SELECT sr.id, sr.kind, sr.status,
               SUM(CASE WHEN a.status = 'confirmed' THEN 1 ELSE 0 END) AS conf_cnt
        FROM staffing_requests sr
        LEFT JOIN allocations a ON a.request_id = sr.id
        WHERE sr.project_id = ? AND sr.status != 'cancelled'
        GROUP BY sr.id
        """,
        (project_id,),
    ).fetchall()
    if not rows:
        return False
    has_incomplete_draft = any(r["status"] == "needs_info" for r in rows)
    if has_incomplete_draft:
        return False
    has_any_confirmed = any(int(r["conf_cnt"] or 0) > 0 or str(r["status"]) == "partial" for r in rows)
    return has_any_confirmed


def persist_intake_result(
    conn: sqlite3.Connection,
    evaluated: EvaluatedIntakeResult,
    *,
    account_lead_name: str = "Account Lead",
    project_id: str | None = None,
    thread_id: str | None = None,
    reference_date: dt.date | None = None,
) -> dict[str, Any]:
    """Create or update a Project + StaffingRequest(s) from a validated T1/T1b result."""
    if evaluated.overall_status == "cancelled" and project_id:
        now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        cutover_d = reference_date or dt.date.today()
        day_before = (cutover_d - dt.timedelta(days=1)).isoformat()
        conn.execute(
            "UPDATE projects SET commercial_stage = 'cancelled', updated_at = ? WHERE id = ?",
            (now_iso, project_id),
        )
        for rr in conn.execute(
            "SELECT id FROM staffing_requests WHERE project_id = ? AND status != 'cancelled'", (project_id,)
        ).fetchall():
            rid = str(rr["id"])
            for ca in conn.execute(
                "SELECT * FROM allocations WHERE request_id = ? AND status = 'confirmed'", (rid,)
            ).fetchall():
                r7_release_or_split_allocation(
                    conn,
                    ca,
                    cutover_d=cutover_d,
                    day_before=day_before,
                    now_iso=now_iso,
                    completed_ids=[],
                    released_ids=[],
                )
            supersede_request_active_plans(conn, rid, now_iso)
            conn.execute(
                "UPDATE staffing_requests SET status = 'cancelled', updated_at = ? WHERE id = ?",
                (now_iso, rid),
            )
            close_open_alerts_for_request(conn, rid, "Request cancelled in intake")
        log_activity(
            conn,
            entity_type="project",
            entity_id=project_id,
            event_type="PROJECT_CANCELLED_IN_INTAKE",
            actor_role="account_lead",
            payload={"customer_name": evaluated.customer_name},
        )
        event_bus.publish("project_cancelled", {"project_id": project_id})
        return {"project_id": project_id, "request_ids": [], "status": "cancelled"}

    if evaluated.overall_status == "no_action" or not evaluated.requests:
        return {"project_id": project_id, "request_ids": [], "status": "no_action"}

    now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    customer = evaluated.customer_name or "Unnamed Customer"
    title = evaluated.project_title or f"{customer} Staffing Engagement"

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
                supersede_request_active_plans(conn, str(er["id"]), now_iso)
                if er["status"] == "partial":
                    cutover_d = reference_date or dt.date.today()
                    day_before = (cutover_d - dt.timedelta(days=1)).isoformat()
                    for ca in conn.execute(
                        "SELECT * FROM allocations WHERE request_id = ? AND status = 'confirmed'", (er["id"],)
                    ).fetchall():
                        r7_release_or_split_allocation(
                            conn, ca, cutover_d=cutover_d, day_before=day_before, now_iso=now_iso, completed_ids=[], released_ids=[]
                        )
                conn.execute(
                    "UPDATE staffing_requests SET status = 'cancelled', updated_at = ? WHERE id = ?",
                    (now_iso, er["id"]),
                )
                close_open_alerts_for_request(conn, str(er["id"]), "Superseded by updated intake request")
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

    sync_project_contract_bounds(conn, project_id, now_iso)

    event_bus.publish(
        "intake_updated",
        {"project_id": project_id, "request_ids": created_ids, "status": evaluated.overall_status},
    )
    return {"project_id": project_id, "request_ids": created_ids, "status": evaluated.overall_status}

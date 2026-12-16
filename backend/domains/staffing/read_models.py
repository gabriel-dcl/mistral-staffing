"""Staffing Domain Read Models — Active Plan Projection (T2) & Cockpit Staffing Queue."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from backend.core.exceptions import NotFoundError
from backend.domains.staffing.cutover.service import describe_partial_cutover

_SEED_GOLDEN_PROJECT_IDS = ("PRJ-ALPHA", "PRJ-BETA", "PRJ-GAMMA")


def build_active_plan_dict(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    include_internal: bool = False,
) -> dict[str, Any]:
    """Assemble the authoritative active staffing plan snapshot used by T2 Change-of-Plan & unavailability.

    When `include_internal=False` (default for Account Lead threads), enforces R9 Staff-First
    isolation: excludes internal SM `draft` proposed allocations and internal `rationale_md`.
    """
    proj = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if proj is None:
        raise NotFoundError(f"Project not found: {project_id}")

    reqs = conn.execute("SELECT * FROM staffing_requests WHERE project_id = ?", (project_id,)).fetchall()
    if include_internal:
        allocs = conn.execute(
            """
            SELECT a.*, p.full_name AS person_name
            FROM allocations a
            JOIN people p ON p.id = a.person_id
            JOIN staffing_requests sr ON sr.id = a.request_id
            WHERE sr.project_id = ? AND a.status IN ('confirmed', 'proposed')
            """,
            (project_id,),
        ).fetchall()
    else:
        allocs = conn.execute(
            """
            SELECT a.*, p.full_name AS person_name
            FROM allocations a
            JOIN people p ON p.id = a.person_id
            JOIN staffing_requests sr ON sr.id = a.request_id
            LEFT JOIN staffing_plans sp ON sp.id = a.plan_id
            WHERE sr.project_id = ?
              AND (
                  a.status = 'confirmed'
                  OR (
                      a.status = 'proposed'
                      AND (sp.id IS NULL OR sp.al_approval_status IN ('sent_to_al', 'approved', 'bypassed_by_sm'))
                  )
              )
            """,
            (project_id,),
        ).fetchall()
    is_plan_b = any(
        str(r["role_in_slot"]) in ("relay_outgoing", "relay_incoming", "senior_advisor") for r in allocs
    ) or bool(
        conn.execute(
            """
            SELECT 1 FROM staffing_plans sp
            JOIN staffing_requests sr ON sr.id = sp.request_id
            WHERE sr.project_id = ?
              AND sp.al_approval_status IN ('approved', 'bypassed_by_sm', 'sent_to_al')
              AND sp.strategy IN ('relay', 'senior_advisor', 'complementary_pair', 'date_shift', 'cross_region')
            LIMIT 1
            """,
            (project_id,),
        ).fetchone()
    )

    req_dicts: list[dict[str, Any]] = []
    for r in reqs:
        if str(r["status"]) == "cancelled":
            continue
        sk_rows = conn.execute(
            """
            SELECT s.slug FROM request_skills rs
            JOIN skills s ON s.id = rs.skill_id
            WHERE rs.request_id = ? AND rs.requirement_type = 'must_have'
            """,
            (r["id"],),
        ).fetchall()
        lg_rows = conn.execute(
            "SELECT language_code, min_level FROM request_languages WHERE request_id = ?",
            (r["id"],),
        ).fetchall()
        exp = json.loads(r["search_expansion_json"] or "{}")
        req_dicts.append(
            {
                "req_id": str(r["id"]),
                "kind": str(r["kind"]),
                "commercial_scope": str(r["commercial_scope"]),
                "status": str(r["status"]),
                "start_date": r["start_date"],
                "end_date": r["end_date"],
                "workshop_datetime_iso": r["workshop_datetime_utc"],
                "headcount_needed": int(r["headcount_needed"]),
                "fte_per_slot": float(r["fte_per_slot"]),
                "adhoc_hours": float(r["adhoc_hours"] or 0.0),
                "region": r["region"],
                "work_mode": r["work_mode"],
                "city": r["city"],
                "min_seniority": r["min_seniority"],
                "primary_skill_slugs": [str(s["slug"]) for s in sk_rows],
                "emerging_skills": list(exp.get("emerging_skills") or []),
                "expanded_from_jobs": list(exp.get("expanded_from_jobs") or []),
                "required_languages": [
                    {"language_code": str(lg["language_code"]), "min_level": str(lg["min_level"])}
                    for lg in lg_rows
                ],
            }
        )

    plan_summary_row = conn.execute(
        """
        SELECT sp.title, sp.rationale_md
        FROM staffing_plans sp
        JOIN staffing_requests sr ON sr.id = sp.request_id
        WHERE sr.project_id = ? AND sp.al_approval_status IN ('approved', 'bypassed_by_sm', 'sent_to_al')
        ORDER BY sp.created_at DESC LIMIT 1
        """,
        (project_id,),
    ).fetchone()
    plan_summary = (
        (
            f"{plan_summary_row['title']}: {plan_summary_row['rationale_md']}"
            if include_internal
            else str(plan_summary_row["title"])
        )
        if plan_summary_row
        else None
    )

    return {
        "project_id": str(proj["id"]),
        "customer_name": str(proj["customer_name"]),
        "contract_value_usd": proj["contract_value_usd"],
        "exclusive_focus": bool(proj["exclusive_focus"]),
        "is_plan_b": is_plan_b,
        "plan_summary": plan_summary,
        "requests": req_dicts,
        "allocations": [
            {
                "alloc_id": str(a["id"]),
                "req_id": str(a["request_id"]),
                "slot_index": int(a["slot_index"]),
                "person_name": str(a["person_name"]),
                "start_date": str(a["start_date"]),
                "end_date": str(a["end_date"]),
                "allocated_fte": float(a["allocated_fte"]),
                "status": str(a["status"]).upper(),
                "is_handover": bool(a["is_handover_overlap"]),
            }
            for a in allocs
        ],
    }


def build_staffing_queue(
    conn: sqlite3.Connection,
    *,
    include_seed: bool = False,
    include_internal_briefs: bool = True,
) -> dict[str, Any]:
    """Assemble live queue of projects, staffing requests, plans, allocations & cloisonned briefs."""
    where_seed = (
        "id NOT LIKE 'PRJ-SEED-%'"
        if include_seed
        else "id NOT LIKE 'PRJ-SEED-%' AND id NOT IN ('PRJ-ALPHA', 'PRJ-BETA', 'PRJ-GAMMA')"
    )
    projects = conn.execute(
        f"""
        SELECT * FROM projects
        WHERE {where_seed}
        ORDER BY CASE WHEN id IN ('PRJ-ALPHA', 'PRJ-BETA', 'PRJ-GAMMA') THEN 1 ELSE 0 END,
                 created_at DESC
        """
    ).fetchall()

    # Load recent COLLISION_SUPERSEDED activity once per request instead of N+1 queries inside the loop
    col_rows = conn.execute(
        """
        SELECT payload_json, created_at FROM activity_log
        WHERE event_type = 'COLLISION_SUPERSEDED'
        ORDER BY created_at DESC LIMIT 50
        """
    ).fetchall()
    parsed_collisions = [(json.loads(c["payload_json"] or "{}"), c["created_at"]) for c in col_rows]

    out_projects: list[dict[str, Any]] = []
    for prj in projects:
        pid = str(prj["id"])
        reqs = conn.execute(
            "SELECT * FROM staffing_requests WHERE project_id = ? ORDER BY created_at ASC", (pid,)
        ).fetchall()
        req_items: list[dict[str, Any]] = []
        for r in reqs:
            rid = str(r["id"])
            rd = dict(r)
            rd["exclusive_focus"] = bool(rd.get("exclusive_focus"))
            rd["workshop_datetime_iso"] = rd.get("workshop_datetime_utc")
            rd["search_expansion"] = json.loads(rd.pop("search_expansion_json", None) or "{}")
            rd["missing_blocking_fields"] = json.loads(rd.pop("missing_blocking_fields_json", None) or "[]")
            rd["assumed_defaults"] = json.loads(rd.pop("assumed_defaults_json", None) or "{}")
            rd["non_blocking_warnings"] = json.loads(rd.pop("non_blocking_warnings_json", None) or "[]")
            rd["plans"] = [
                dict(p)
                for p in conn.execute(
                    "SELECT * FROM staffing_plans WHERE request_id = ? ORDER BY created_at DESC", (rid,)
                ).fetchall()
            ]
            alloc_list: list[dict[str, Any]] = []
            for a in conn.execute(
                """
                SELECT a.*, p.full_name AS person_name, p.role_title, p.city AS person_city, p.region AS person_region
                FROM allocations a JOIN people p ON p.id = a.person_id
                WHERE a.request_id = ? AND a.status != 'cancelled'
                ORDER BY a.slot_index ASC, a.start_date ASC
                """,
                (rid,),
            ).fetchall():
                ad = dict(a)
                ad["is_handover_overlap"] = bool(ad.get("is_handover_overlap"))
                alloc_list.append(ad)
            rd["allocations"] = alloc_list

            if include_internal_briefs:
                rd["declined_allocations"] = [
                    dict(a)
                    for a in conn.execute(
                        """
                        SELECT a.id, a.request_id, a.plan_id, a.slot_index, a.person_id,
                               a.start_date, a.end_date, a.staff_approval_status, a.staff_feedback, a.updated_at,
                               p.full_name AS person_name, p.role_title, p.city AS person_city, p.region AS person_region
                        FROM allocations a JOIN people p ON p.id = a.person_id
                        WHERE a.request_id = ? AND a.staff_approval_status = 'declined_with_constraint'
                        ORDER BY a.updated_at DESC
                        """,
                        (rid,),
                    ).fetchall()
                ]
            else:
                # Strict R9 isolation: Account Lead queue NEVER receives internal specialist feedback,
                # competing client collision notices, or internal SM draft/superseded plan rationales/candidates.
                rd["declined_allocations"] = []
                rd["plans"] = [
                    {**p, "rationale_md": ""}
                    for p in rd["plans"]
                    if p.get("al_approval_status") in ("sent_to_al", "approved", "bypassed_by_sm")
                ]
                visible_plan_ids = {str(p["id"]) for p in rd["plans"]}
                rd["allocations"] = [
                    {**a, "staff_feedback": None}
                    for a in rd["allocations"]
                    if a.get("status") in ("confirmed", "completed")
                    or (a.get("status") == "proposed" and str(a.get("plan_id") or "") in visible_plan_ids)
                ]
            latest_plan = rd["plans"][0] if rd["plans"] else None
            rd["latest_rejected_plan"] = (
                {
                    "plan_id": latest_plan["id"],
                    "strategy": latest_plan["strategy"],
                    "title": latest_plan["title"],
                    "al_rejection_reason": latest_plan.get("al_rejection_reason"),
                    "decided_at": latest_plan.get("decided_at"),
                }
                if include_internal_briefs
                and rd["status"] == "ready"
                and latest_plan is not None
                and latest_plan.get("al_approval_status") == "rejected"
                else None
            )
            collision_notice = None
            if (
                include_internal_briefs
                and rd["status"] == "ready"
                and latest_plan is not None
                and latest_plan.get("al_approval_status") == "superseded"
            ):
                for cp, created_at in parsed_collisions:
                    if cp.get("loser_plan_id") == latest_plan["id"] or (
                        cp.get("loser_plan_id") is None and cp.get("loser_request_id") == rid
                    ):
                        collision_notice = {
                            "person_name": cp.get("person_name"),
                            "winner_customer": cp.get("winner_customer"),
                            "winner_request_id": cp.get("winner_request_id"),
                            "created_at": created_at,
                        }
                        break
            rd["collision_superseded_notice"] = collision_notice
            rd["partial_cutover"] = describe_partial_cutover(conn, rid) if rd["status"] == "partial" else None

            active_window_allocs = [
                a for a in rd["allocations"] if a["status"] in ("proposed", "confirmed", "completed")
            ]
            is_proposed_shift = (
                rd["status"] == "proposed"
                and latest_plan is not None
                and latest_plan.get("strategy") == "date_shift"
                and latest_plan.get("al_approval_status") in ("draft", "sent_to_al")
            )
            dates_out_of_sync = False
            if (
                rd["status"] in ("proposed", "confirmed")
                and active_window_allocs
                and not is_proposed_shift
            ):
                min_alloc_s = min(str(a["start_date"]) for a in active_window_allocs)
                max_alloc_e = max(str(a["end_date"]) for a in active_window_allocs)
                if (rd["start_date"] and min_alloc_s != str(rd["start_date"])) or (
                    rd["end_date"] and max_alloc_e != str(rd["end_date"])
                ):
                    dates_out_of_sync = True
            rd["dates_out_of_sync"] = dates_out_of_sync
            req_items.append(rd)

        brief_filter = "" if include_internal_briefs else "AND b.audience_visibility = 'external_safe'"
        briefs = [
            dict(b)
            for b in conn.execute(
                f"""
                SELECT b.*, p.full_name AS recipient_name
                FROM briefs b LEFT JOIN people p ON p.id = b.recipient_person_id
                WHERE b.project_id = ? {brief_filter}
                ORDER BY b.created_at DESC
                """,
                (pid,),
            ).fetchall()
        ]
        p_dict = dict(prj)
        p_dict["exclusive_focus"] = bool(p_dict.get("exclusive_focus"))
        p_dict["requests"] = req_items
        p_dict["briefs"] = briefs
        out_projects.append(p_dict)

    return {"projects": out_projects}

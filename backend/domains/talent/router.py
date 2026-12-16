"""Talent Domain Router — 420+ Talent Pool Search, Specialist Inbox, and Unavailability Trigger."""

from __future__ import annotations

import calendar
import datetime as dt
import sqlite3
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from backend.core.db import db_session
from backend.domains.briefs.ics import build_google_calendar_url
from backend.domains.staffing.cutover import evaluate_change_of_plan
from backend.domains.staffing.schemas import ActionParam, LLMChangeAction, LLMChangeOfPlanExtraction
from backend.domains.staffing.service import apply_cutover_change
from backend.domains.talent.capacity import compute_person_window_availability

router = APIRouter(prefix="/api/talent", tags=["talent"])


class ReportUnavailabilityRequest(BaseModel):
    project_id: str
    effective_date: str = Field(description="YYYY-MM-DD first day unavailable")
    reason: str = Field(default="unavailable", max_length=200)
    reference_date: dt.date | None = None


def _build_active_plan_dict(conn: sqlite3.Connection, project_id: str) -> dict[str, Any]:
    proj = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if proj is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}")
    reqs = conn.execute("SELECT * FROM staffing_requests WHERE project_id = ?", (project_id,)).fetchall()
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
    is_plan_b = any(
        str(r["role_in_slot"]) in ("relay_outgoing", "relay_incoming", "senior_advisor") for r in allocs
    ) or bool(
        conn.execute(
            """
            SELECT 1 FROM staffing_plans sp
            JOIN staffing_requests sr ON sr.id = sp.request_id
            WHERE sr.project_id = ?
              AND sp.al_approval_status IN ('approved', 'sent_to_al')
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
                "primary_skill_slugs": [str(s["slug"]) for s in sk_rows],
                "required_languages": [
                    {"language_code": str(lg["language_code"]), "min_level": str(lg["min_level"])}
                    for lg in lg_rows
                ],
            }
        )
    return {
        "project_id": str(proj["id"]),
        "customer_name": str(proj["customer_name"]),
        "contract_value_usd": proj["contract_value_usd"],
        "exclusive_focus": bool(proj["exclusive_focus"]),
        "is_plan_b": is_plan_b,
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


@router.get("/people")
def list_people(
    region: str | None = Query(default=None),
    search: str | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=450),
) -> dict[str, Any]:
    with db_session() as conn:
        clauses = ["is_active = 1"]
        params: list[Any] = []
        if region:
            clauses.append("region = ?")
            params.append(region.upper())
        if search:
            clauses.append("(LOWER(full_name) LIKE ? OR LOWER(role_title) LIKE ? OR LOWER(city) LIKE ?)")
            like = f"%{search.lower()}%"
            params.extend([like, like, like])
        where_sql = " AND ".join(clauses)
        # Pin anyone with pending PROPOSED options FIRST, then the 5 Golden Personas!
        rows = conn.execute(
            f"""
            SELECT p.id, p.full_name, p.email, p.role_title, p.seniority, p.region, p.city,
                   p.timezone_offset_utc, p.open_to_adhoc,
                   (SELECT COUNT(*) FROM allocations a WHERE a.person_id = p.id AND a.status = 'proposed') AS pending_options_count
            FROM people p
            WHERE {where_sql}
            ORDER BY CASE WHEN (SELECT COUNT(*) FROM allocations a WHERE a.person_id = p.id AND a.status = 'proposed') > 0 THEN 0 ELSE 1 END,
                CASE p.id
                WHEN 'P-ALICE' THEN 1
                WHEN 'P-BRUNO' THEN 2
                WHEN 'P-CLAIRE' THEN 3
                WHEN 'P-DAVID' THEN 4
                WHEN 'P-ELENA' THEN 5
                ELSE 99 END, p.full_name ASC
            LIMIT ?
            """,
            [*params, limit],
        ).fetchall()
        total = int(conn.execute("SELECT COUNT(*) FROM people WHERE is_active = 1").fetchone()[0])
        return {"total_active": total, "people": [dict(r) for r in rows]}


@router.get("/people/{person_id}/inbox")
def get_specialist_inbox(person_id: str) -> dict[str, Any]:
    with db_session() as conn:
        person = conn.execute("SELECT * FROM people WHERE id = ?", (person_id,)).fetchone()
        if person is None:
            raise HTTPException(status_code=404, detail=f"Person not found: {person_id}")

        skills = [
            dict(r)
            for r in conn.execute(
                """
                SELECT s.slug, s.display_name, ps.proficiency
                FROM person_skills ps JOIN skills s ON s.id = ps.skill_id
                WHERE ps.person_id = ? ORDER BY ps.proficiency DESC
                """,
                (person_id,),
            ).fetchall()
        ]

        allocs = conn.execute(
            """
            SELECT a.*, sr.kind, sr.work_mode, sr.city, sr.region, sr.skills_summary,
                   sr.workshop_datetime_utc, sr.project_id,
                   pr.customer_name, pr.title AS project_title, pr.exclusive_focus AS project_exclusive
            FROM allocations a
            JOIN staffing_requests sr ON sr.id = a.request_id
            JOIN projects pr ON pr.id = sr.project_id
            WHERE a.person_id = ? AND a.status != 'cancelled'
            ORDER BY CASE a.status WHEN 'proposed' THEN 0 WHEN 'confirmed' THEN 1 WHEN 'completed' THEN 2 ELSE 3 END,
                     a.start_date ASC
            """,
            (person_id,),
        ).fetchall()

        items: list[dict[str, Any]] = []
        for a in allocs:
            d = dict(a)
            start_iso = d["workshop_datetime_utc"] or d["start_date"]
            end_iso = None if d["workshop_datetime_utc"] else d["end_date"]
            loc = d["city"] or ("Remote" if d["work_mode"] == "remote_ok" else d["region"] or "Remote")
            d["ics_url"] = f"/api/briefs/allocations/{d['id']}/ics"
            d["google_calendar_url"] = build_google_calendar_url(
                title=f"{d['customer_name']} — {d['project_title']} ({d['kind']})",
                description=f"Role: {d['role_in_slot']} | {int(float(d['allocated_fte']) * 100)}% FTE | Skills: {d['skills_summary']}",
                start_iso=str(start_iso),
                end_iso=str(end_iso) if end_iso else None,
                duration_hours=float(d["adhoc_hours"] or 1.0),
                location=str(loc),
            )
            items.append(d)

        briefs = [
            dict(r)
            for r in conn.execute(
                """
                SELECT b.*, pr.customer_name
                FROM briefs b JOIN projects pr ON pr.id = b.project_id
                WHERE b.recipient_person_id = ? AND b.recipient_role IN ('staff_mission', 'staff_handover')
                ORDER BY b.created_at DESC
                """,
                (person_id,),
            ).fetchall()
        ]

        recent_declines = [
            dict(r)
            for r in conn.execute(
                """
                SELECT a.id, a.request_id, a.plan_id, a.slot_index, a.start_date, a.end_date,
                       a.allocated_fte, a.adhoc_hours, a.status, a.staff_approval_status, a.staff_feedback, a.updated_at,
                       sr.kind, sr.work_mode, sr.city, sr.region, sr.project_id,
                       pr.customer_name, pr.title AS project_title
                FROM allocations a
                JOIN staffing_requests sr ON sr.id = a.request_id
                JOIN projects pr ON pr.id = sr.project_id
                WHERE a.person_id = ? AND a.staff_approval_status = 'declined_with_constraint'
                ORDER BY a.updated_at DESC
                LIMIT 10
                """,
                (person_id,),
            ).fetchall()
        ]

        today = dt.date.today()
        m_start = dt.date(today.year, today.month, 1).isoformat()
        m_end = dt.date(today.year, today.month, calendar.monthrange(today.year, today.month)[1]).isoformat()
        av_cur = compute_person_window_availability(conn, person_id, m_start, m_end)
        return {
            "person": dict(person),
            "skills": skills,
            "march_availability": {
                "min_free_fte": av_cur.min_free_fte,
                "avg_free_fte": av_cur.avg_free_fte,
                "max_booked_fte": av_cur.max_booked_fte,
                "has_exclusive_focus": av_cur.has_exclusive_focus_conflict,
            },
            "allocations": items,
            "recent_declines": recent_declines,
            "briefs": briefs,
        }


@router.post("/people/{person_id}/unavailability")
def report_specialist_unavailability(person_id: str, payload: ReportUnavailabilityRequest) -> dict[str, Any]:
    """Specialist reports unexpected unavailability (Variant 1E) -> runs deterministic R7 cutover & replacement scan!"""
    with db_session() as conn:
        person = conn.execute("SELECT full_name FROM people WHERE id = ?", (person_id,)).fetchone()
        if person is None:
            raise HTTPException(status_code=404, detail=f"Person not found: {person_id}")

        ref = payload.reference_date or dt.date.today()
        active_plan = _build_active_plan_dict(conn, payload.project_id)
        raw = LLMChangeOfPlanExtraction(
            intent="change_of_plan",
            actions=[
                LLMChangeAction(
                    action_type="replace_specialist",
                    params=[
                        ActionParam(key="target_person_name", value=str(person["full_name"])),
                        ActionParam(key="effective_date", value=payload.effective_date),
                    ],
                    reason_summary="Specialist reported unavailability",
                )
            ],
        )
        evaluated = evaluate_change_of_plan(raw, active_plan=active_plan, reference_date=ref)
        applied = apply_cutover_change(conn, project_id=payload.project_id, evaluated=evaluated, reference_date=ref)
        return {"evaluated": evaluated.model_dump(), "applied": applied}

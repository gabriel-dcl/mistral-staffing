"""Talent & Taxonomy Repository — pure SQLite queries for the 420-profile pool, inbox & catalog."""

from __future__ import annotations

import calendar
import datetime as dt
import sqlite3
from typing import Any

from backend.core.exceptions import NotFoundError
from backend.core.taxonomy import CANONICAL_JOBS, CANONICAL_LANGUAGES
from backend.domains.briefs.ics import build_google_calendar_url
from backend.domains.talent.capacity import compute_person_window_availability


def list_active_people(
    conn: sqlite3.Connection,
    *,
    region: str | None = None,
    search: str | None = None,
    limit: int = 30,
) -> dict[str, Any]:
    """List active specialists with pending-option pinning and optional region/text filters."""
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

    total_matching = int(
        conn.execute(f"SELECT COUNT(*) FROM people p WHERE {where_sql}", params).fetchone()[0]
    )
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
    total_active = int(conn.execute("SELECT COUNT(*) FROM people WHERE is_active = 1").fetchone()[0])

    people_out = []
    for r in rows:
        pd = dict(r)
        pd["open_to_adhoc"] = bool(pd.get("open_to_adhoc"))
        people_out.append(pd)

    return {
        "total_active": total_active,
        "total_matching": total_matching,
        "people": people_out,
    }


def get_person_by_id(conn: sqlite3.Connection, person_id: str) -> dict[str, Any]:
    """Return a single person record or raise NotFoundError."""
    row = conn.execute("SELECT * FROM people WHERE id = ?", (person_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"Person not found: {person_id}")
    person = dict(row)
    person["open_to_adhoc"] = bool(person.get("open_to_adhoc"))
    person["is_active"] = bool(person.get("is_active"))
    return person


def get_specialist_inbox_payload(conn: sqlite3.Connection, person_id: str) -> dict[str, Any]:
    """Assemble a specialist's profile, verified skills, allocations, calendar links, briefs & declines."""
    person_dict = get_person_by_id(conn, person_id)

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
        d["is_handover_overlap"] = bool(d.get("is_handover_overlap"))
        d["project_exclusive"] = bool(d.get("project_exclusive"))
        d["workshop_datetime_iso"] = d.get("workshop_datetime_utc")
        start_iso = d["workshop_datetime_utc"] or d["start_date"]
        end_iso = None if d["workshop_datetime_utc"] else d["end_date"]
        loc = d["city"] or ("Remote" if d["work_mode"] == "remote_ok" else d["region"] or "Remote")
        d["ics_url"] = f"/api/briefs/allocations/{d['id']}/ics"
        fte_v = float(d["allocated_fte"] or 0.0)
        hrs_v = float(d["adhoc_hours"] or 1.0)
        load_txt = (
            f"Workshop {int(hrs_v) if hrs_v.is_integer() else hrs_v:g}h ad-hoc"
            if str(d["kind"]) == "workshop" and fte_v <= 0.0
            else f"{round(fte_v * 100)}% FTE"
        )
        d["google_calendar_url"] = build_google_calendar_url(
            title=f"{d['customer_name']} — {d['project_title']} ({d['kind']})",
            description=f"Role: {d['role_in_slot']} | {load_txt} | Skills: {d['skills_summary']}",
            start_iso=str(start_iso),
            end_iso=str(end_iso) if end_iso else None,
            duration_hours=hrs_v,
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
    availability_summary = {
        "min_free_fte": av_cur.min_free_fte,
        "avg_free_fte": av_cur.avg_free_fte,
        "max_booked_fte": av_cur.max_booked_fte,
        "has_exclusive_focus": av_cur.has_exclusive_focus_conflict,
    }

    return {
        "person": person_dict,
        "skills": skills,
        "availability_month": today.strftime("%Y-%m"),
        "current_month_availability": availability_summary,
        "march_availability": availability_summary,
        "allocations": items,
        "recent_declines": recent_declines,
        "briefs": briefs,
    }


def list_skills_catalog(
    conn: sqlite3.Connection,
    *,
    category: str | None = None,
    search: str | None = None,
    include_emerging: bool = False,
) -> dict[str, Any]:
    """Return canonical (and optionally emerging) skills catalog for UI selectors & filters."""
    clauses: list[str] = []
    params: list[Any] = []
    if not include_emerging:
        clauses.append("is_canonical = 1")
    if category:
        clauses.append("LOWER(category) = LOWER(?)")
        params.append(category.strip())
    if search:
        clauses.append("(LOWER(slug) LIKE ? OR LOWER(display_name) LIKE ? OR LOWER(category) LIKE ?)")
        like = f"%{search.strip().lower()}%"
        params.extend([like, like, like])
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"SELECT id, slug, display_name, category, is_canonical FROM skills {where_sql} ORDER BY category ASC, display_name ASC",
        params,
    ).fetchall()
    skills = [
        {
            "id": str(r["id"]),
            "slug": str(r["slug"]),
            "display_name": str(r["display_name"]),
            "category": str(r["category"]),
            "is_canonical": bool(r["is_canonical"]),
        }
        for r in rows
    ]
    categories = sorted({s["category"] for s in skills})
    return {"count": len(skills), "categories": categories, "skills": skills}


def list_jobs_catalog() -> dict[str, Any]:
    """Return canonical job profiles and their weighted skill bundles (plus supported ISO languages)."""
    jobs = [
        {
            "slug": j.slug,
            "display_name": j.display_name,
            "aliases": j.aliases,
            "skills": [{"slug": sk, "weight": w} for sk, w in j.skills],
        }
        for j in CANONICAL_JOBS
    ]
    languages = [{"code": code, "display_name": name} for code, name in CANONICAL_LANGUAGES.items()]
    return {"count": len(jobs), "jobs": jobs, "languages": languages}

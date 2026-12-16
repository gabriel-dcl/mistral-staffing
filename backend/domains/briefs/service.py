"""Briefs Domain Service — Cloisonned Project Brief Orchestration & RFC 5545 .ics Export.

Decouples SQLite transactions from synchronous Mistral LLM calls:
1. Short read session gathers non-cancelled project requests & active allocations.
2. Mistral `BriefAgent` runs outside any open DB transaction (zero lock contention).
3. Short write session persists generated briefs, logs activity, and emits post-commit SSE.
Rejected/failed briefs are returned transparently in `skipped_or_rejected` instead of being silently dropped.
"""

from __future__ import annotations

import sqlite3
import uuid
from typing import Any

from backend.core.db import db_session, log_activity
from backend.core.events import event_bus
from backend.core.exceptions import DomainValidationError, NotFoundError
from backend.domains.briefs.agent import BriefAgent, BriefRunTrace
from backend.domains.briefs.ics import build_ics_event
from backend.domains.briefs.schemas import BriefLanguage


def _record_skipped_trace(
    skipped: list[dict[str, Any]],
    *,
    brief_type: str,
    recipient_name: str | None,
    trace: BriefRunTrace,
) -> None:
    notice = (
        trace.evaluated.refusal_or_notice
        if trace.evaluated and trace.evaluated.refusal_or_notice
        else trace.error or "Brief was not generated."
    )
    skipped.append(
        {
            "brief_type": brief_type,
            "recipient_name": recipient_name,
            "status": trace.evaluated.status if trace.evaluated else "error",
            "policy_flags": trace.evaluated.policy_flags if trace.evaluated else [],
            "notice": notice,
        }
    )


def generate_and_persist_project_briefs(
    project_id: str,
    *,
    output_language: BriefLanguage = "en",
    free_text_notes: str = "",
    agent: BriefAgent | None = None,
) -> dict[str, Any]:
    """Generate and persist Client External + Staff Mission (+ Handover if relay) briefs for a project."""
    brief_agent = agent or BriefAgent()

    # Step 1: Short read-only DB session to snapshot project, requests & active allocations
    with db_session() as conn:
        proj_row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if proj_row is None:
            raise NotFoundError(f"Project not found: {project_id}")

        req_rows = conn.execute(
            "SELECT * FROM staffing_requests WHERE project_id = ? AND status != 'cancelled' ORDER BY created_at ASC",
            (project_id,),
        ).fetchall()
        alloc_rows = conn.execute(
            """
            SELECT a.*, p.full_name, p.role_title, sr.kind, sr.region, sr.work_mode, sr.city, sr.skills_summary
            FROM allocations a
            JOIN people p ON p.id = a.person_id
            JOIN staffing_requests sr ON sr.id = a.request_id
            WHERE sr.project_id = ? AND sr.status != 'cancelled' AND a.status IN ('proposed', 'confirmed')
            ORDER BY a.slot_index ASC, a.start_date ASC
            """,
            (project_id,),
        ).fetchall()
        if not alloc_rows or not req_rows:
            raise DomainValidationError("No proposed or confirmed allocations exist yet for this project.")

        proj = dict(proj_row)
        reqs = [dict(r) for r in req_rows]
        allocs = [dict(a) for a in alloc_rows]

    # Step 2: Run Mistral BriefAgent OUTSIDE any SQLite transaction!
    main_req = next((r for r in reqs if r["kind"] == "delivery"), reqs[0])
    skills = [s.strip() for s in str(main_req["skills_summary"] or "").split(",") if s.strip()]
    client_ctx = {
        "customer_name": proj["customer_name"],
        "project_title": proj["title"],
        "kind": main_req["kind"],
        "start_date": main_req["start_date"],
        "end_date": main_req["end_date"],
        "region": main_req["region"],
        "work_mode": main_req["work_mode"],
        "city": main_req["city"],
        "skills": skills,
        "allocations": [
            {
                "person_name": a["full_name"],
                "role": a["role_title"],
                "start_date": a["start_date"],
                "end_date": a["end_date"],
                "allocated_fte": float(a["allocated_fte"]),
                "status": str(a["status"]).upper(),
                "is_handover": bool(a["is_handover_overlap"]),
            }
            for a in allocs
        ],
        "free_text_notes": free_text_notes,
    }

    pending_inserts: list[tuple[str, str, str | None, str | None, str, str, str]] = []
    created: list[dict[str, Any]] = []
    skipped_or_rejected: list[dict[str, Any]] = []

    # 2a. Client External Brief (external_safe, Layer-1 whitelisted!)
    tr_client = brief_agent.run(brief_type="client_external", context=client_ctx, output_language=output_language)
    if tr_client.schema_valid and tr_client.evaluated and tr_client.evaluated.body:
        bid = f"BRF-{uuid.uuid4().hex[:6].upper()}"
        content = (
            f"**Subject:** {tr_client.evaluated.subject}\n\n{tr_client.evaluated.body}"
            if tr_client.evaluated.subject
            else tr_client.evaluated.body
        )
        pending_inserts.append((bid, project_id, main_req["id"], None, "client_external", "external_safe", content))
        created.append(
            {
                "id": bid,
                "recipient_role": "client_external",
                "audience_visibility": "external_safe",
                "content_md": content,
                "model": tr_client.model,
                "latency_ms": round(tr_client.latency_ms, 1),
            }
        )
    else:
        _record_skipped_trace(
            skipped_or_rejected, brief_type="client_external", recipient_name=None, trace=tr_client
        )

    # 2b. Staff Mission Briefs (one per distinct assigned specialist)
    seen_people: set[str] = set()
    for a in allocs:
        pid = str(a["person_id"])
        if pid in seen_people:
            continue
        seen_people.add(pid)
        teammates = [str(x["full_name"]) for x in allocs if str(x["person_id"]) != pid]
        alloc_skills = [s.strip() for s in str(a["skills_summary"] or "").split(",") if s.strip()] or skills
        m_ctx = {
            "recipient_name": a["full_name"],
            "customer_name": proj["customer_name"],
            "project_title": proj["title"],
            "kind": a["kind"],
            "start_date": a["start_date"],
            "end_date": a["end_date"],
            "allocated_fte": float(a["allocated_fte"]),
            "adhoc_hours": float(a["adhoc_hours"] or 0.0),
            "region": a["region"],
            "work_mode": a["work_mode"],
            "city": a["city"],
            "exclusive_focus": bool(proj["exclusive_focus"]),
            "skills": alloc_skills,
            "teammates": list(dict.fromkeys(teammates)),
            "free_text_notes": free_text_notes,
        }
        tr_m = brief_agent.run(brief_type="staff_mission", context=m_ctx, output_language=output_language)
        if tr_m.schema_valid and tr_m.evaluated and tr_m.evaluated.body:
            bid = f"BRF-{uuid.uuid4().hex[:6].upper()}"
            pending_inserts.append((bid, project_id, a["request_id"], pid, "staff_mission", "internal_only", tr_m.evaluated.body))
            created.append(
                {
                    "id": bid,
                    "recipient_role": "staff_mission",
                    "recipient_name": a["full_name"],
                    "content_md": tr_m.evaluated.body,
                    "model": tr_m.model,
                    "latency_ms": round(tr_m.latency_ms, 1),
                }
            )
        else:
            _record_skipped_trace(
                skipped_or_rejected, brief_type="staff_mission", recipient_name=str(a["full_name"]), trace=tr_m
            )

    # 2c. Handover Brief when relay outgoing + incoming exist on the SAME (request_id, slot_index)
    outgoing = None
    incoming = None
    for out_cand in allocs:
        if out_cand["role_in_slot"] != "relay_outgoing":
            continue
        inc_match = next(
            (
                a
                for a in allocs
                if a["role_in_slot"] == "relay_incoming"
                and a["request_id"] == out_cand["request_id"]
                and a["slot_index"] == out_cand["slot_index"]
            ),
            None,
        )
        if inc_match is not None:
            outgoing = out_cand
            incoming = inc_match
            break

    if outgoing and incoming:
        continuing = [
            str(a["full_name"])
            for a in allocs
            if str(a["person_id"]) not in (str(outgoing["person_id"]), str(incoming["person_id"]))
        ]
        ho_ctx = {
            "customer_name": proj["customer_name"],
            "project_title": proj["title"],
            "outgoing_person": outgoing["full_name"],
            "outgoing_dates": f"{outgoing['start_date']} to {outgoing['end_date']}",
            "incoming_person": incoming["full_name"],
            "incoming_dates": f"{incoming['start_date']} to {incoming['end_date']}",
            "overlap_window": f"{incoming['start_date']} to {outgoing['end_date']}",
            "continuing_teammates": continuing,
            "skills": skills,
            "free_text_notes": free_text_notes or "Transfer code repository, feature pipelines, and stakeholder notes during overlap.",
        }
        tr_ho = brief_agent.run(brief_type="staff_handover", context=ho_ctx, output_language=output_language)
        if tr_ho.schema_valid and tr_ho.evaluated and tr_ho.evaluated.body:
            bid = f"BRF-{uuid.uuid4().hex[:6].upper()}"
            pending_inserts.append(
                (bid, project_id, incoming["request_id"], incoming["person_id"], "staff_handover", "internal_only", tr_ho.evaluated.body)
            )
            created.append(
                {
                    "id": bid,
                    "recipient_role": "staff_handover",
                    "recipient_name": f"{outgoing['full_name']} -> {incoming['full_name']}",
                    "content_md": tr_ho.evaluated.body,
                    "model": tr_ho.model,
                    "latency_ms": round(tr_ho.latency_ms, 1),
                }
            )
        else:
            _record_skipped_trace(
                skipped_or_rejected,
                brief_type="staff_handover",
                recipient_name=f"{outgoing['full_name']} -> {incoming['full_name']}",
                trace=tr_ho,
            )

    # Step 3: Short transactional write session (post-commit SSE fires automatically!)
    with db_session() as conn:
        for row_vals in pending_inserts:
            conn.execute(
                """
                INSERT INTO briefs (id, project_id, request_id, recipient_person_id, recipient_role, audience_visibility, content_md)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                row_vals,
            )
        log_activity(
            conn,
            entity_type="project",
            entity_id=project_id,
            event_type="BRIEFS_GENERATED",
            actor_role="mistral_ai",
            payload={"count": len(created), "skipped_count": len(skipped_or_rejected)},
        )
        event_bus.publish("briefs_generated", {"project_id": project_id, "count": len(created)})

    return {
        "project_id": project_id,
        "briefs": created,
        "skipped_or_rejected": skipped_or_rejected,
    }


def list_briefs_for_project(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    include_internal: bool = True,
) -> dict[str, Any]:
    vis_clause = "" if include_internal else "AND b.audience_visibility = 'external_safe'"
    rows = conn.execute(
        f"""
        SELECT b.*, p.full_name AS recipient_name
        FROM briefs b LEFT JOIN people p ON p.id = b.recipient_person_id
        WHERE b.project_id = ? {vis_clause}
        ORDER BY b.created_at DESC
        """,
        (project_id,),
    ).fetchall()
    return {"project_id": project_id, "briefs": [dict(r) for r in rows]}


def build_allocation_ics_payload(conn: sqlite3.Connection, allocation_id: str) -> str:
    row = conn.execute(
        """
        SELECT a.*, p.full_name, sr.kind, sr.work_mode, sr.city, sr.region,
               sr.workshop_datetime_utc, sr.skills_summary, pr.customer_name, pr.title
        FROM allocations a
        JOIN people p ON p.id = a.person_id
        JOIN staffing_requests sr ON sr.id = a.request_id
        JOIN projects pr ON pr.id = sr.project_id
        WHERE a.id = ?
        """,
        (allocation_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"Allocation not found: {allocation_id}")

    start_iso = row["workshop_datetime_utc"] or row["start_date"]
    end_iso = None if row["workshop_datetime_utc"] else row["end_date"]
    loc = row["city"] or ("Remote" if row["work_mode"] == "remote_ok" else row["region"] or "Remote")
    return build_ics_event(
        uid=allocation_id,
        title=f"{row['customer_name']} — {row['title']} ({row['kind']})",
        description=f"Assigned: {row['full_name']} | {int(float(row['allocated_fte']) * 100)}% FTE | Skills: {row['skills_summary']}",
        start_iso=str(start_iso),
        end_iso=str(end_iso) if end_iso else None,
        duration_hours=float(row["adhoc_hours"] or 1.0),
        location=str(loc),
    )

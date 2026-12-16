"""Briefs Domain Router — T4 Cloisonned Brief Generation (R9) & RFC 5545 .ics Export."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel

from backend.core.db import db_session, log_activity
from backend.core.events import event_bus
from backend.domains.briefs.agent import BriefAgent
from backend.domains.briefs.ics import build_ics_event
from backend.domains.briefs.schemas import BriefLanguage, BriefType, EvaluatedBriefResult

router = APIRouter(prefix="/api/briefs", tags=["briefs"])


class BriefGenerateRequest(BaseModel):
    brief_type: BriefType
    context: dict[str, Any]
    output_language: BriefLanguage = "en"
    model: str | None = None
    prompt_version: str | None = None


class BriefGenerateResponse(BaseModel):
    result: EvaluatedBriefResult
    model: str
    prompt_version: str
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float


class ProjectBriefsRequest(BaseModel):
    output_language: BriefLanguage = "en"
    free_text_notes: str = ""


@router.post("/generate", response_model=BriefGenerateResponse)
def generate_brief(payload: BriefGenerateRequest) -> BriefGenerateResponse:
    try:
        agent = BriefAgent()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    trace = agent.run(
        brief_type=payload.brief_type,
        context=payload.context,
        output_language=payload.output_language,
        model=payload.model,
        prompt_version=payload.prompt_version,
    )
    if not trace.schema_valid or trace.evaluated is None:
        raise HTTPException(status_code=502, detail=trace.error or "Brief generation failed.")

    return BriefGenerateResponse(
        result=trace.evaluated,
        model=trace.model,
        prompt_version=trace.prompt_version,
        latency_ms=round(trace.latency_ms, 1),
        prompt_tokens=trace.prompt_tokens,
        completion_tokens=trace.completion_tokens,
        cost_usd=round(trace.cost_usd, 6),
    )


@router.post("/projects/{project_id}/generate-all")
def generate_project_briefs(project_id: str, payload: ProjectBriefsRequest | None = None) -> dict[str, Any]:
    """Generate and persist cloisonned Client External + Staff Mission (+ Handover if relay) briefs via T4!"""
    lang: BriefLanguage = payload.output_language if payload else "en"
    notes = payload.free_text_notes if payload else ""

    try:
        agent = BriefAgent()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    with db_session() as conn:
        proj = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if proj is None:
            raise HTTPException(status_code=404, detail=f"Project not found: {project_id}")

        reqs = conn.execute(
            "SELECT * FROM staffing_requests WHERE project_id = ? AND status != 'cancelled' ORDER BY created_at ASC",
            (project_id,),
        ).fetchall()
        allocs = conn.execute(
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
        if not allocs or not reqs:
            raise HTTPException(status_code=400, detail="No proposed or confirmed allocations exist yet for this project.")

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
            "free_text_notes": notes,
        }

        created: list[dict[str, Any]] = []

        # 1. Client External Brief (external_safe, Layer-1 whitelisted!)
        tr_client = agent.run(brief_type="client_external", context=client_ctx, output_language=lang)
        if tr_client.schema_valid and tr_client.evaluated and tr_client.evaluated.body:
            bid = f"BRF-{uuid.uuid4().hex[:6].upper()}"
            content = (
                f"**Subject:** {tr_client.evaluated.subject}\n\n{tr_client.evaluated.body}"
                if tr_client.evaluated.subject
                else tr_client.evaluated.body
            )
            conn.execute(
                """
                INSERT INTO briefs (id, project_id, request_id, recipient_role, audience_visibility, content_md)
                VALUES (?, ?, ?, 'client_external', 'external_safe', ?)
                """,
                (bid, project_id, main_req["id"], content),
            )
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

        # 2. Staff Mission Briefs (one per distinct assigned specialist)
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
                "free_text_notes": notes,
            }
            tr_m = agent.run(brief_type="staff_mission", context=m_ctx, output_language=lang)
            if tr_m.schema_valid and tr_m.evaluated and tr_m.evaluated.body:
                bid = f"BRF-{uuid.uuid4().hex[:6].upper()}"
                conn.execute(
                    """
                    INSERT INTO briefs (id, project_id, request_id, recipient_person_id, recipient_role, audience_visibility, content_md)
                    VALUES (?, ?, ?, ?, 'staff_mission', 'internal_only', ?)
                    """,
                    (bid, project_id, a["request_id"], pid, tr_m.evaluated.body),
                )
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

        # 3. Handover Brief if relay outgoing + incoming exist on the SAME (request_id, slot_index)!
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
                "free_text_notes": notes or "Transfer code repository, feature pipelines, and stakeholder notes during overlap.",
            }
            tr_ho = agent.run(brief_type="staff_handover", context=ho_ctx, output_language=lang)
            if tr_ho.schema_valid and tr_ho.evaluated and tr_ho.evaluated.body:
                bid = f"BRF-{uuid.uuid4().hex[:6].upper()}"
                conn.execute(
                    """
                    INSERT INTO briefs (id, project_id, request_id, recipient_person_id, recipient_role, audience_visibility, content_md)
                    VALUES (?, ?, ?, ?, 'staff_handover', 'internal_only', ?)
                    """,
                    (bid, project_id, incoming["request_id"], incoming["person_id"], tr_ho.evaluated.body),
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

        log_activity(conn, entity_type="project", entity_id=project_id, event_type="BRIEFS_GENERATED", actor_role="mistral_ai", payload={"count": len(created)})
        event_bus.publish("briefs_generated", {"project_id": project_id, "count": len(created)})
        return {"project_id": project_id, "briefs": created}


@router.get("/projects/{project_id}")
def list_project_briefs(project_id: str) -> dict[str, Any]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT b.*, p.full_name AS recipient_name
            FROM briefs b LEFT JOIN people p ON p.id = b.recipient_person_id
            WHERE b.project_id = ? ORDER BY b.created_at DESC
            """,
            (project_id,),
        ).fetchall()
        return {"project_id": project_id, "briefs": [dict(r) for r in rows]}


@router.get("/allocations/{allocation_id}/ics")
def download_allocation_ics(allocation_id: str) -> Response:
    with db_session() as conn:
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
            raise HTTPException(status_code=404, detail=f"Allocation not found: {allocation_id}")

        start_iso = row["workshop_datetime_utc"] or row["start_date"]
        end_iso = None if row["workshop_datetime_utc"] else row["end_date"]
        loc = row["city"] or ("Remote" if row["work_mode"] == "remote_ok" else row["region"] or "Remote")
        ics_body = build_ics_event(
            uid=allocation_id,
            title=f"{row['customer_name']} — {row['title']} ({row['kind']})",
            description=f"Assigned: {row['full_name']} | {int(float(row['allocated_fte']) * 100)}% FTE | Skills: {row['skills_summary']}",
            start_iso=str(start_iso),
            end_iso=str(end_iso) if end_iso else None,
            duration_hours=float(row["adhoc_hours"] or 1.0),
            location=str(loc),
        )
        return Response(
            content=ics_body,
            media_type="text/calendar",
            headers={"Content-Disposition": f'attachment; filename="{allocation_id}.ics"'},
        )

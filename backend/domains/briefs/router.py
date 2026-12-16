"""Briefs Domain Router — T4 Cloisonned Brief Generation (R9) & RFC 5545 .ics Export."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel

from backend.core.db import db_session
from backend.core.exceptions import DomainError, raise_http_for_domain_error
from backend.domains.briefs.agent import BriefAgent
from backend.domains.briefs.schemas import BriefLanguage, BriefType, EvaluatedBriefResult
from backend.domains.briefs.service import (
    build_allocation_ics_payload,
    generate_and_persist_project_briefs,
    list_briefs_for_project,
)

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

    with db_session() as conn:
        cur_cust = str(payload.context.get("customer_name") or "").strip().lower()
        other_customers = [
            str(r["customer_name"])
            for r in conn.execute("SELECT DISTINCT customer_name FROM projects").fetchall()
            if r["customer_name"] and str(r["customer_name"]).strip().lower() != cur_cust
        ]

    trace = agent.run(
        brief_type=payload.brief_type,
        context=payload.context,
        output_language=payload.output_language,
        other_customer_names=other_customers if payload.brief_type == "client_external" else None,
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
def generate_project_briefs(
    project_id: str,
    payload: ProjectBriefsRequest | None = None,
    include_internal: bool = Query(
        default=True,
        description="Set false for Account Lead / external-safe response filtering (R9).",
    ),
) -> dict[str, Any]:
    """Generate and persist cloisonned Client External + Staff Mission (+ Handover if relay) briefs via T4!"""
    lang: BriefLanguage = payload.output_language if payload else "en"
    notes = payload.free_text_notes if payload else ""

    try:
        agent = BriefAgent()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    try:
        res = generate_and_persist_project_briefs(
            project_id,
            output_language=lang,
            free_text_notes=notes,
            agent=agent,
            include_internal=include_internal,
        )
        if not include_internal:
            res = {
                **res,
                "briefs": [b for b in res.get("briefs", []) if b.get("audience_visibility") == "external_safe"],
            }
        return res
    except DomainError as exc:
        raise_http_for_domain_error(exc)


@router.get("/projects/{project_id}")
def list_project_briefs(
    project_id: str,
    include_internal: bool = Query(default=True, description="Set false for Account Lead / external-safe filtering (R9)."),
) -> dict[str, Any]:
    with db_session() as conn:
        return list_briefs_for_project(conn, project_id, include_internal=include_internal)


@router.get("/allocations/{allocation_id}/ics")
def download_allocation_ics(allocation_id: str) -> Response:
    with db_session() as conn:
        try:
            ics_body = build_allocation_ics_payload(conn, allocation_id)
        except DomainError as exc:
            raise_http_for_domain_error(exc)

    return Response(
        content=ics_body,
        media_type="text/calendar",
        headers={"Content-Disposition": f'attachment; filename="{allocation_id}.ics"'},
    )

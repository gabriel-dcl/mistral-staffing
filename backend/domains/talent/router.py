"""Talent & Taxonomy Domain Router — Thin HTTP layer over Talent Repository & Cutover Engine."""

from __future__ import annotations

import datetime as dt
from typing import Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from backend.core.db import db_session
from backend.core.exceptions import DomainError, raise_http_for_domain_error
from backend.domains.staffing.cutover.rules import evaluate_change_of_plan
from backend.domains.staffing.cutover.schemas import (
    ActionParam,
    LLMChangeAction,
    LLMChangeOfPlanExtraction,
)
from backend.domains.staffing.cutover.service import apply_cutover_change, public_cutover_summary
from backend.domains.staffing.read_models import build_active_plan_dict
from backend.domains.talent.repository import (
    get_person_by_id,
    get_specialist_inbox_payload,
    list_active_people,
    list_jobs_catalog,
    list_skills_catalog,
)

router = APIRouter(prefix="/api/talent", tags=["talent"])
taxonomy_router = APIRouter(prefix="/api/taxonomy", tags=["taxonomy"])


class ReportUnavailabilityRequest(BaseModel):
    project_id: str
    effective_date: str = Field(description="YYYY-MM-DD first day unavailable")
    reason: Literal["pto", "sick", "training", "unavailable"] = "unavailable"
    reference_date: dt.date | None = None


@router.get("/people")
def list_people(
    region: str | None = Query(default=None),
    search: str | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=450),
) -> dict[str, Any]:
    with db_session() as conn:
        return list_active_people(conn, region=region, search=search, limit=limit)


@router.get("/people/{person_id}/inbox")
def get_specialist_inbox(person_id: str) -> dict[str, Any]:
    with db_session() as conn:
        try:
            return get_specialist_inbox_payload(conn, person_id)
        except DomainError as exc:
            raise_http_for_domain_error(exc)


@router.post("/people/{person_id}/unavailability")
def report_specialist_unavailability(person_id: str, payload: ReportUnavailabilityRequest) -> dict[str, Any]:
    """Specialist reports unexpected unavailability (Variant 1E) -> runs deterministic R7 cutover & replacement scan!"""
    with db_session(immediate=True) as conn:
        ref = payload.reference_date or dt.date.today()
        try:
            person = get_person_by_id(conn, person_id)
            active_plan = build_active_plan_dict(conn, payload.project_id, include_internal=True)
            raw = LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="replace_specialist",
                        params=[
                            ActionParam(key="target_person_name", value=str(person["full_name"])),
                            ActionParam(key="effective_date", value=payload.effective_date),
                        ],
                        reason_summary=payload.reason,
                    )
                ],
            )
            evaluated = evaluate_change_of_plan(raw, active_plan=active_plan, reference_date=ref)
            for action in evaluated.actions:
                action.target_person_id = person_id
            applied = apply_cutover_change(conn, project_id=payload.project_id, evaluated=evaluated, reference_date=ref)
        except DomainError as exc:
            raise_http_for_domain_error(exc)
        return {"evaluated": evaluated.model_dump(), "applied": public_cutover_summary(applied)}


@taxonomy_router.get("/skills")
def list_taxonomy_skills(
    category: str | None = Query(default=None),
    search: str | None = Query(default=None),
    include_emerging: bool = Query(default=False),
) -> dict[str, Any]:
    """Return canonical (and optionally emerging) skills catalog for UI selectors & filters."""
    with db_session() as conn:
        return list_skills_catalog(conn, category=category, search=search, include_emerging=include_emerging)


@taxonomy_router.get("/jobs")
def list_taxonomy_jobs() -> dict[str, Any]:
    """Return canonical job profiles and their weighted skill bundles (plus supported ISO languages)."""
    return list_jobs_catalog()

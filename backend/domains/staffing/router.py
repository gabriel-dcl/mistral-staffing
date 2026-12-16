"""Staffing Domain Router — Cockpit Queue, 420+ Matching, Plans B, Propose, AL/Staff Approvals, Confirm, Patch & Cutover."""

from __future__ import annotations

import datetime as dt
import logging
import os
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from pydantic import BaseModel, Field

from backend.core.db import connect, db_session
from backend.core.exceptions import DomainError, raise_http_for_domain_error
from backend.core.llm import is_mistral_configured
from backend.domains.briefs.schemas import BriefLanguage
from backend.domains.briefs.service import generate_and_persist_project_briefs
from backend.domains.intake.schemas import LanguageRequirement, RegionCode, SeniorityLevel, WorkMode
from backend.domains.staffing.cutover.agent import ChangeOfPlanAgent
from backend.domains.staffing.cutover.schemas import EvaluatedChangeOfPlanResult
from backend.domains.staffing.cutover.service import (
    apply_cutover_change,
    assign_slot_replacement,
    get_partial_replacement_candidates,
)
from backend.domains.staffing.plan_b import generate_staffing_plans
from backend.domains.staffing.plan_service import (
    confirm_plan,
    decide_plan_by_account_lead,
    mark_request_unfilled_and_alert,
    propose_plan_for_request,
    respond_staff_checkin,
    withdraw_plan,
)
from backend.domains.staffing.read_models import build_active_plan_dict, build_staffing_queue
from backend.domains.staffing.request_patch_service import patch_staffing_request

logger = logging.getLogger(__name__)

_FR_LANG_MARKERS = ("bonjour", "besoin", "salut", "mission", "semaine", "mois", "client", "sur site", "équipe", "é", "è", "ê", "à")


def _detect_project_language(project_id: str) -> BriefLanguage:
    """Detect project conversation language (fr vs en) from recent user messages."""
    conn = connect()
    try:
        rows = conn.execute(
            """
            SELECT tm.content
            FROM thread_messages tm
            JOIN conversation_threads ct ON ct.id = tm.thread_id
            WHERE ct.project_id = ? AND tm.sender_role != 'assistant'
            ORDER BY tm.rowid DESC LIMIT 4
            """,
            (project_id,),
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        return "en"
    blob = " ".join(str(r["content"] or "") for r in rows).lower()
    fr_hits = sum(1 for tok in _FR_LANG_MARKERS if tok in blob)
    return "fr" if fr_hits >= 2 else "en"


def _maybe_generate_briefs_bg(project_id: str | None) -> None:
    """Auto-generate cloisonned T4 briefs in background upon plan confirmation (never blocks confirmation)."""
    if not project_id or not is_mistral_configured() or os.getenv("PYTEST_CURRENT_TEST"):
        return
    try:
        lang = _detect_project_language(project_id)
        generate_and_persist_project_briefs(project_id, output_language=lang)
    except Exception:
        logger.warning("Background T4 brief generation skipped/failed for %s", project_id, exc_info=True)

router = APIRouter(tags=["staffing"])


class ChangeOfPlanRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    active_plan: dict[str, Any]
    reference_date: dt.date | None = None
    recent_thread_messages: list[dict[str, str]] | None = None
    model: str | None = None
    prompt_version: str | None = None


class ChangeOfPlanResponse(BaseModel):
    result: EvaluatedChangeOfPlanResult
    model: str
    prompt_version: str
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float


class ProposePlanPayload(BaseModel):
    plan: dict[str, Any]
    send_to_al: bool = False
    client_brief_draft: str | None = None


class EscalateUnfilledPayload(BaseModel):
    reason: str = Field(default="0% viable internal coverage", min_length=1, max_length=1000)


class ALDecisionPayload(BaseModel):
    decision: Literal["approved", "rejected"]
    reason: str | None = Field(default=None, max_length=1000)


class StaffCheckinPayload(BaseModel):
    decision: Literal["approved", "declined_with_constraint"]
    feedback: str | None = Field(default=None, max_length=1000)


class ConfirmPlanPayload(BaseModel):
    force_staff_approval: bool = False


class WithdrawPlanPayload(BaseModel):
    reason: str | None = Field(default=None, max_length=1000)


class ApplyChangePayload(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    reference_date: dt.date | None = None


class AssignReplacementPayload(BaseModel):
    request_id: str
    slot_index: int = Field(default=2, ge=1)
    person_id: str
    start_date: dt.date
    end_date: dt.date
    allocated_fte: float = Field(default=1.0, ge=0.0, le=1.0)


class PatchStaffingRequestPayload(BaseModel):
    customer_name: str | None = Field(default=None, max_length=200)
    project_title: str | None = Field(default=None, max_length=300)
    contract_value_usd: float | None = Field(default=None, ge=0.0)
    headcount_needed: int | None = Field(default=None, ge=1)
    fte_per_slot: float | None = Field(default=None, ge=0.0, le=1.0)
    adhoc_hours: float | None = Field(default=None, ge=0.0)
    start_date: dt.date | None = None
    end_date: dt.date | None = None
    workshop_datetime_iso: str | None = None
    region: RegionCode | None = None
    city: str | None = None
    work_mode: WorkMode | None = None
    min_seniority: SeniorityLevel | None = None
    exclusive_focus: bool | None = None
    primary_skill_slugs: list[str] | None = None
    required_languages: list[LanguageRequirement] | None = None


@router.post("/api/change-of-plan/parse", response_model=ChangeOfPlanResponse)
def parse_change_of_plan(payload: ChangeOfPlanRequest) -> ChangeOfPlanResponse:
    try:
        agent = ChangeOfPlanAgent()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    trace = agent.run(
        payload.message,
        active_plan=payload.active_plan,
        reference_date=payload.reference_date,
        recent_thread_messages=payload.recent_thread_messages,
        model=payload.model,
        prompt_version=payload.prompt_version,
    )
    if not trace.schema_valid or trace.evaluated is None:
        raise HTTPException(
            status_code=502, detail=trace.error or "Change-of-plan extraction failed."
        )

    return ChangeOfPlanResponse(
        result=trace.evaluated,
        model=trace.model,
        prompt_version=trace.prompt_version,
        latency_ms=round(trace.latency_ms, 1),
        prompt_tokens=trace.prompt_tokens,
        completion_tokens=trace.completion_tokens,
        cost_usd=round(trace.cost_usd, 6),
    )


@router.get("/api/staffing/queue")
def get_staffing_queue(
    include_seed: bool = Query(default=False, description="Include background golden seed projects (PRJ-ALPHA/BETA/GAMMA)."),
    include_internal_briefs: bool = Query(default=True, description="Set false for external/Account Lead views (R9)."),
) -> dict[str, Any]:
    """Full live queue of projects, requests, plans, allocations & cloisonned briefs."""
    with db_session() as conn:
        return build_staffing_queue(
            conn,
            include_seed=include_seed,
            include_internal_briefs=include_internal_briefs,
        )


@router.patch("/api/staffing/requests/{request_id}")
def manual_patch_request(request_id: str, payload: PatchStaffingRequestPayload) -> dict[str, Any]:
    """Direct manual UI edit on a staffing request (recomputes R3 completeness & supersedes stale proposals)."""
    raw_updates = payload.model_dump(exclude_unset=True)
    if "start_date" in raw_updates and isinstance(raw_updates["start_date"], dt.date):
        raw_updates["start_date"] = raw_updates["start_date"].isoformat()
    if "end_date" in raw_updates and isinstance(raw_updates["end_date"], dt.date):
        raw_updates["end_date"] = raw_updates["end_date"].isoformat()
    with db_session() as conn:
        try:
            return patch_staffing_request(conn, request_id, raw_updates)
        except DomainError as exc:
            raise_http_for_domain_error(exc)


@router.get("/api/staffing/requests/{request_id}/plans")
def get_request_plans(request_id: str, upgrade: bool = False) -> dict[str, Any]:
    with db_session() as conn:
        try:
            return generate_staffing_plans(conn, request_id, is_upgrade_rescan=upgrade)
        except DomainError as exc:
            raise_http_for_domain_error(exc)


@router.post("/api/staffing/requests/{request_id}/propose")
def propose_plan(request_id: str, payload: ProposePlanPayload) -> dict[str, Any]:
    with db_session() as conn:
        try:
            return propose_plan_for_request(
                conn,
                request_id=request_id,
                plan_dict=payload.plan,
                send_to_al=payload.send_to_al,
                client_brief_draft=payload.client_brief_draft,
            )
        except DomainError as exc:
            raise_http_for_domain_error(exc)


@router.post("/api/staffing/requests/{request_id}/escalate-unfilled")
def escalate_unfilled(
    request_id: str,
    payload: EscalateUnfilledPayload | None = None,
    reason: str | None = Query(default=None),
) -> dict[str, Any]:
    """Escalate an unstaffable request to Leadership (accepts JSON body `{reason}` or query `?reason=...`)."""
    effective_reason = (
        payload.reason
        if payload is not None
        else (reason.strip() if reason and reason.strip() else "0% viable internal coverage")
    )
    with db_session() as conn:
        try:
            return mark_request_unfilled_and_alert(conn, request_id, effective_reason)
        except DomainError as exc:
            raise_http_for_domain_error(exc)


@router.post("/api/staffing/plans/{plan_id}/al-decision")
def al_plan_decision(
    plan_id: str, payload: ALDecisionPayload, background_tasks: BackgroundTasks
) -> dict[str, Any]:
    with db_session(immediate=True) as conn:
        try:
            res = decide_plan_by_account_lead(
                conn, plan_id=plan_id, decision=payload.decision, reason=payload.reason
            )
        except DomainError as exc:
            raise_http_for_domain_error(exc)
    if res.get("auto_confirmed"):
        conf = res.get("confirmation") or {}
        if not conf.get("already_confirmed"):
            background_tasks.add_task(_maybe_generate_briefs_bg, conf.get("project_id"))
    return res


@router.post("/api/staffing/allocations/{allocation_id}/staff-checkin")
def staff_checkin(
    allocation_id: str, payload: StaffCheckinPayload, background_tasks: BackgroundTasks
) -> dict[str, Any]:
    with db_session(immediate=True) as conn:
        try:
            res = respond_staff_checkin(
                conn, allocation_id=allocation_id, decision=payload.decision, feedback=payload.feedback
            )
        except DomainError as exc:
            raise_http_for_domain_error(exc)
    if res.get("auto_confirmed"):
        conf = res.get("confirmation") or {}
        if not conf.get("already_confirmed"):
            background_tasks.add_task(_maybe_generate_briefs_bg, conf.get("project_id"))
    return res


@router.post("/api/staffing/plans/{plan_id}/withdraw")
def withdraw_staffing_plan(plan_id: str, payload: WithdrawPlanPayload | None = None) -> dict[str, Any]:
    with db_session() as conn:
        try:
            return withdraw_plan(conn, plan_id=plan_id, reason=payload.reason if payload else None)
        except DomainError as exc:
            raise_http_for_domain_error(exc)


@router.get("/api/staffing/requests/{request_id}/replacement-candidates")
def get_request_replacement_candidates(request_id: str) -> dict[str, Any]:
    with db_session() as conn:
        try:
            return get_partial_replacement_candidates(conn, request_id)
        except DomainError as exc:
            raise_http_for_domain_error(exc)


@router.post("/api/staffing/plans/{plan_id}/confirm")
def confirm_staffing_plan(
    plan_id: str,
    background_tasks: BackgroundTasks,
    payload: ConfirmPlanPayload | None = None,
) -> dict[str, Any]:
    force = payload.force_staff_approval if payload else False
    with db_session(immediate=True) as conn:
        try:
            res = confirm_plan(conn, plan_id=plan_id, force_staff_approval=force)
        except DomainError as exc:
            raise_http_for_domain_error(exc)
    if not res.get("already_confirmed"):
        background_tasks.add_task(_maybe_generate_briefs_bg, res.get("project_id"))
    return res


@router.post("/api/staffing/projects/{project_id}/apply-change")
def apply_change_on_project(project_id: str, payload: ApplyChangePayload) -> dict[str, Any]:
    """Parse a free-text Change of Plan via T2 (`Large 4 r=low`) and execute deterministic R7 cutover!"""
    ref = payload.reference_date or dt.date.today()

    # Step 1: Read active plan in a short DB session (no lock held during Mistral inference)
    with db_session() as conn:
        try:
            active_plan = build_active_plan_dict(conn, project_id)
        except DomainError as exc:
            raise_http_for_domain_error(exc)

    # Step 2: Run T2 ChangeOfPlanAgent OUTSIDE SQLite transaction
    try:
        agent = ChangeOfPlanAgent()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    trace = agent.run(payload.message, active_plan=active_plan, reference_date=ref)
    if not trace.schema_valid or trace.evaluated is None:
        raise HTTPException(status_code=502, detail=trace.error or "Change parsing failed.")

    # Step 3: Persist deterministic R7 cutover in a short transactional write session
    with db_session() as conn:
        applied = apply_cutover_change(conn, project_id=project_id, evaluated=trace.evaluated, reference_date=ref)

    return {
        "model": trace.model,
        "latency_ms": round(trace.latency_ms, 1),
        "evaluated": trace.evaluated.model_dump(),
        "applied": applied,
    }


@router.post("/api/staffing/assign-replacement")
def assign_midflight_replacement(
    payload: AssignReplacementPayload, background_tasks: BackgroundTasks
) -> dict[str, Any]:
    """1-click confirmation of a replacement or headcount-expansion specialist on a `partial` request."""
    project_id: str | None = None
    with db_session(immediate=True) as conn:
        try:
            res = assign_slot_replacement(
                conn,
                request_id=payload.request_id,
                slot_index=payload.slot_index,
                person_id=payload.person_id,
                start_date=payload.start_date.isoformat(),
                end_date=payload.end_date.isoformat(),
                allocated_fte=payload.allocated_fte,
            )
            prj_row = conn.execute(
                "SELECT project_id FROM staffing_requests WHERE id = ?", (payload.request_id,)
            ).fetchone()
            project_id = str(prj_row["project_id"]) if prj_row else None
        except DomainError as exc:
            raise_http_for_domain_error(exc)
    if project_id:
        background_tasks.add_task(_maybe_generate_briefs_bg, project_id)
    return res

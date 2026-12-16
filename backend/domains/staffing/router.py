"""Staffing Domain Router — Cockpit Queue, 420+ Matching, Plans B, Propose, AL/Staff Approvals, Confirm, & Cutover."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.core.db import db_session
from backend.domains.staffing.change_agent import ChangeOfPlanAgent
from backend.domains.staffing.plan_b import generate_staffing_plans
from backend.domains.staffing.schemas import EvaluatedChangeOfPlanResult
from backend.domains.staffing.service import (
    apply_cutover_change,
    assign_slot_replacement,
    confirm_plan,
    decide_plan_by_account_lead,
    describe_partial_cutover,
    get_partial_replacement_candidates,
    mark_request_unfilled_and_alert,
    propose_plan_for_request,
    respond_staff_checkin,
    withdraw_plan,
)
from backend.domains.talent.router import _build_active_plan_dict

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
    send_to_al: bool = True
    client_brief_draft: str | None = None


class ALDecisionPayload(BaseModel):
    decision: str  # "approved" | "rejected"
    reason: str | None = None


class StaffCheckinPayload(BaseModel):
    decision: str  # "approved" | "declined_with_constraint"
    feedback: str | None = None


class ConfirmPlanPayload(BaseModel):
    force_staff_approval: bool = False


class WithdrawPlanPayload(BaseModel):
    reason: str | None = None


class ApplyChangePayload(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    reference_date: dt.date | None = None


class AssignReplacementPayload(BaseModel):
    request_id: str
    slot_index: int = 2
    person_id: str
    start_date: str
    end_date: str
    allocated_fte: float = 1.0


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
def get_staffing_queue() -> dict[str, Any]:
    """Full live queue of non-seed-background projects, requests, plans, allocations & briefs."""
    with db_session() as conn:
        projects = conn.execute(
            """
            SELECT * FROM projects
            WHERE id NOT LIKE 'PRJ-SEED-%'
            ORDER BY CASE WHEN id IN ('PRJ-ALPHA', 'PRJ-BETA', 'PRJ-GAMMA') THEN 1 ELSE 0 END,
                     created_at DESC
            """
        ).fetchall()

        out_projects: list[dict[str, Any]] = []
        for prj in projects:
            pid = str(prj["id"])
            reqs = conn.execute(
                "SELECT * FROM staffing_requests WHERE project_id = ? ORDER BY created_at ASC", (pid,)
            ).fetchall()
            req_items = []
            for r in reqs:
                rid = str(r["id"])
                rd = dict(r)
                rd["missing_blocking_fields"] = json.loads(r["missing_blocking_fields_json"] or "[]")
                rd["assumed_defaults"] = json.loads(r["assumed_defaults_json"] or "{}")
                rd["non_blocking_warnings"] = json.loads(r["non_blocking_warnings_json"] or "[]")
                rd["plans"] = [
                    dict(p)
                    for p in conn.execute(
                        "SELECT * FROM staffing_plans WHERE request_id = ? ORDER BY created_at DESC", (rid,)
                    ).fetchall()
                ]
                rd["allocations"] = [
                    dict(a)
                    for a in conn.execute(
                        """
                        SELECT a.*, p.full_name AS person_name, p.role_title, p.city AS person_city, p.region AS person_region
                        FROM allocations a JOIN people p ON p.id = a.person_id
                        WHERE a.request_id = ? AND a.status != 'cancelled'
                        ORDER BY a.slot_index ASC, a.start_date ASC
                        """,
                        (rid,),
                    ).fetchall()
                ]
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
                latest_plan = rd["plans"][0] if rd["plans"] else None
                rd["latest_rejected_plan"] = (
                    {
                        "plan_id": latest_plan["id"],
                        "strategy": latest_plan["strategy"],
                        "title": latest_plan["title"],
                        "al_rejection_reason": latest_plan.get("al_rejection_reason"),
                        "decided_at": latest_plan.get("decided_at"),
                    }
                    if rd["status"] == "ready"
                    and latest_plan is not None
                    and latest_plan.get("al_approval_status") == "rejected"
                    else None
                )
                collision_notice = None
                if (
                    rd["status"] == "ready"
                    and latest_plan is not None
                    and latest_plan.get("al_approval_status") == "superseded"
                ):
                    col_rows = conn.execute(
                        """
                        SELECT payload_json, created_at FROM activity_log
                        WHERE event_type = 'COLLISION_SUPERSEDED'
                        ORDER BY created_at DESC LIMIT 25
                        """
                    ).fetchall()
                    for crow in col_rows:
                        cp = json.loads(crow["payload_json"] or "{}")
                        if cp.get("loser_plan_id") == latest_plan["id"] or (
                            cp.get("loser_plan_id") is None and cp.get("loser_request_id") == rid
                        ):
                            collision_notice = {
                                "person_name": cp.get("person_name"),
                                "winner_customer": cp.get("winner_customer"),
                                "winner_request_id": cp.get("winner_request_id"),
                                "created_at": crow["created_at"],
                            }
                            break
                rd["collision_superseded_notice"] = collision_notice
                rd["partial_cutover"] = describe_partial_cutover(conn, rid) if rd["status"] == "partial" else None

                # Detect whether T2 date changes put confirmed/proposed allocations out of sync with request dates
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

            briefs = [
                dict(b)
                for b in conn.execute(
                    """
                    SELECT b.*, p.full_name AS recipient_name
                    FROM briefs b LEFT JOIN people p ON p.id = b.recipient_person_id
                    WHERE b.project_id = ? ORDER BY b.created_at DESC
                    """,
                    (pid,),
                ).fetchall()
            ]
            p_dict = dict(prj)
            p_dict["requests"] = req_items
            p_dict["briefs"] = briefs
            out_projects.append(p_dict)

        return {"projects": out_projects}


@router.get("/api/staffing/requests/{request_id}/plans")
def get_request_plans(request_id: str, upgrade: bool = False) -> dict[str, Any]:
    with db_session() as conn:
        try:
            return generate_staffing_plans(conn, request_id, is_upgrade_rescan=upgrade)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc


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
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/staffing/requests/{request_id}/escalate-unfilled")
def escalate_unfilled(request_id: str, reason: str = "0% viable internal coverage") -> dict[str, Any]:
    with db_session() as conn:
        try:
            return mark_request_unfilled_and_alert(conn, request_id, reason)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/staffing/plans/{plan_id}/al-decision")
def al_plan_decision(plan_id: str, payload: ALDecisionPayload) -> dict[str, Any]:
    with db_session() as conn:
        try:
            return decide_plan_by_account_lead(
                conn, plan_id=plan_id, decision=payload.decision, reason=payload.reason
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/staffing/allocations/{allocation_id}/staff-checkin")
def staff_checkin(allocation_id: str, payload: StaffCheckinPayload) -> dict[str, Any]:
    with db_session() as conn:
        try:
            return respond_staff_checkin(
                conn, allocation_id=allocation_id, decision=payload.decision, feedback=payload.feedback
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/staffing/plans/{plan_id}/withdraw")
def withdraw_staffing_plan(plan_id: str, payload: WithdrawPlanPayload | None = None) -> dict[str, Any]:
    with db_session() as conn:
        try:
            return withdraw_plan(conn, plan_id=plan_id, reason=payload.reason if payload else None)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/staffing/requests/{request_id}/replacement-candidates")
def get_request_replacement_candidates(request_id: str) -> dict[str, Any]:
    with db_session() as conn:
        try:
            return get_partial_replacement_candidates(conn, request_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/staffing/plans/{plan_id}/confirm")
def confirm_staffing_plan(plan_id: str, payload: ConfirmPlanPayload | None = None) -> dict[str, Any]:
    force = payload.force_staff_approval if payload else False
    with db_session() as conn:
        try:
            return confirm_plan(conn, plan_id=plan_id, force_staff_approval=force)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/staffing/projects/{project_id}/apply-change")
def apply_change_on_project(project_id: str, payload: ApplyChangePayload) -> dict[str, Any]:
    """Parse a free-text Change of Plan via T2 (`Large 4 r=low`) and execute deterministic R7 cutover!"""
    ref = payload.reference_date or dt.date.today()
    with db_session() as conn:
        active_plan = _build_active_plan_dict(conn, project_id)
        try:
            agent = ChangeOfPlanAgent()
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        trace = agent.run(payload.message, active_plan=active_plan, reference_date=ref)
        if not trace.schema_valid or trace.evaluated is None:
            raise HTTPException(status_code=502, detail=trace.error or "Change parsing failed.")

        applied = apply_cutover_change(conn, project_id=project_id, evaluated=trace.evaluated, reference_date=ref)
        return {
            "model": trace.model,
            "latency_ms": round(trace.latency_ms, 1),
            "evaluated": trace.evaluated.model_dump(),
            "applied": applied,
        }


@router.post("/api/staffing/assign-replacement")
def assign_midflight_replacement(payload: AssignReplacementPayload) -> dict[str, Any]:
    """1-click confirmation of a replacement specialist on a mid-flight cutover slot (Variant 1E)."""
    with db_session() as conn:
        try:
            return assign_slot_replacement(
                conn,
                request_id=payload.request_id,
                slot_index=payload.slot_index,
                person_id=payload.person_id,
                start_date=payload.start_date,
                end_date=payload.end_date,
                allocated_fte=payload.allocated_fte,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

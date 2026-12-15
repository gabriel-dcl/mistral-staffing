"""Intake Domain Router — T1/T1b Parsing + Full Conversational Web Thread Simulator Orchestrator."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.adapters.channel import create_thread, get_thread_messages, post_thread_message
from backend.core.db import db_session
from backend.domains.intake.agent import IntakeAgent
from backend.domains.intake.schemas import EvaluatedIntakeResult, ThreadMessage
from backend.domains.staffing.change_agent import ChangeOfPlanAgent
from backend.domains.staffing.service import apply_cutover_change, persist_intake_result
from backend.domains.talent.router import _build_active_plan_dict

router = APIRouter(prefix="/api/intake", tags=["intake"])


class IntakeParseRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    reference_date: dt.date | None = None
    prior_state: dict[str, Any] | None = None
    recent_thread_messages: list[ThreadMessage] | None = None
    model: str | None = None
    prompt_version: str | None = None


class IntakeParseResponse(BaseModel):
    result: EvaluatedIntakeResult
    model: str
    prompt_version: str
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float


class CreateThreadRequest(BaseModel):
    account_lead_name: str = "Gabriel (Account Lead)"


class ThreadMessageInput(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    sender_name: str = "Gabriel (Account Lead)"
    reference_date: dt.date | None = None


def _build_prior_state_from_db(conn: sqlite3.Connection, project_id: str) -> dict[str, Any] | None:
    proj = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if proj is None:
        return None
    req_rows = conn.execute(
        "SELECT * FROM staffing_requests WHERE project_id = ? ORDER BY created_at ASC", (project_id,)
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
                "primary_skill_slugs": [s["slug"] for s in sk_rows if s["requirement_type"] == "must_have"],
                "adjacent_skill_slugs": exp.get("adjacent_skill_slugs", []),
                "emerging_skills": exp.get("emerging_skills", []),
                "bio_keywords": exp.get("bio_keywords", []),
            }
        )
    return {
        "customer_name": proj["customer_name"],
        "project_title": proj["title"],
        "contract_value_usd": proj["contract_value_usd"],
        "exclusive_focus": bool(proj["exclusive_focus"]),
        "requests": reqs_list,
    }


def _project_has_confirmed_staffing(conn: sqlite3.Connection, project_id: str) -> bool:
    row = conn.execute(
        """
        SELECT COUNT(*) AS cnt FROM allocations a
        JOIN staffing_requests sr ON sr.id = a.request_id
        WHERE sr.project_id = ? AND a.status = 'confirmed'
        """,
        (project_id,),
    ).fetchone()
    return bool(row and int(row["cnt"]) > 0)


@router.post("/parse", response_model=IntakeParseResponse)
def parse_intake(payload: IntakeParseRequest) -> IntakeParseResponse:
    try:
        agent = IntakeAgent()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    trace = agent.run(
        payload.message,
        reference_date=payload.reference_date,
        prior_state=payload.prior_state,
        recent_thread_messages=(
            [m.model_dump() for m in payload.recent_thread_messages]
            if payload.recent_thread_messages
            else None
        ),
        model=payload.model,
        prompt_version=payload.prompt_version,
    )
    if not trace.schema_valid or trace.evaluated is None:
        raise HTTPException(status_code=502, detail=trace.error or "Intake extraction failed.")

    return IntakeParseResponse(
        result=trace.evaluated,
        model=trace.model,
        prompt_version=trace.prompt_version,
        latency_ms=round(trace.latency_ms, 1),
        prompt_tokens=trace.prompt_tokens,
        completion_tokens=trace.completion_tokens,
        cost_usd=round(trace.cost_usd, 6),
    )


@router.get("/threads")
def list_threads() -> dict[str, Any]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT ct.*, pr.customer_name, pr.title AS project_title, pr.contract_value_usd
            FROM conversation_threads ct
            LEFT JOIN projects pr ON pr.id = ct.project_id
            WHERE ct.thread_purpose = 'al_intake'
            ORDER BY ct.created_at DESC
            """
        ).fetchall()
        threads = []
        for r in rows:
            item = dict(r)
            item["messages"] = get_thread_messages(conn, str(r["id"]))
            threads.append(item)
        return {"threads": threads}


@router.post("/threads")
def create_intake_thread(payload: CreateThreadRequest) -> dict[str, Any]:
    with db_session() as conn:
        tid = create_thread(conn, thread_purpose="al_intake")
        return {"thread_id": tid, "account_lead_name": payload.account_lead_name, "messages": []}


@router.post("/threads/{thread_id}/message")
def send_thread_message(thread_id: str, payload: ThreadMessageInput) -> dict[str, Any]:
    """End-to-end conversational thread handler routing seamlessly across T1 -> T1b -> T2!"""
    ref = payload.reference_date or dt.date(2026, 2, 16)

    with db_session() as conn:
        thread = conn.execute("SELECT * FROM conversation_threads WHERE id = ?", (thread_id,)).fetchone()
        if thread is None:
            raise HTTPException(status_code=404, detail=f"Thread not found: {thread_id}")

        project_id = str(thread["project_id"]) if thread["project_id"] else None
        prior_msgs = get_thread_messages(conn, thread_id)
        recent_for_llm = [
            {
                "role": "assistant" if m["sender_role"] == "assistant" else "user",
                "content": str(m["content"]),
            }
            for m in prior_msgs[-4:]
        ]

        # Record user message immediately
        post_thread_message(
            conn,
            thread_id=thread_id,
            sender_role="account_lead",
            sender_name=payload.sender_name,
            content=payload.message,
        )

        # Route 1: Project ALREADY has confirmed staffing -> T2 Change of Plan / Plan Q&A (`Large 4 r=low`)
        if project_id and _project_has_confirmed_staffing(conn, project_id):
            active_plan = _build_active_plan_dict(conn, project_id)
            try:
                t2_agent = ChangeOfPlanAgent()
            except RuntimeError as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc

            trace = t2_agent.run(
                payload.message,
                active_plan=active_plan,
                reference_date=ref,
                recent_thread_messages=recent_for_llm or None,
            )
            if not trace.schema_valid or trace.evaluated is None:
                raise HTTPException(status_code=502, detail=trace.error or "Change of plan parsing failed.")

            ev = trace.evaluated
            applied = None
            if ev.overall_status == "ready_for_replan":
                applied = apply_cutover_change(conn, project_id=project_id, evaluated=ev, reference_date=ref)
                parts = [
                    f"Change of plan applied (`{ev.timing_regime}`, cutover `{ev.cutover_date}`)."
                ]
                if ev.upgrade_opportunity_check:
                    parts.append("Pre-kickoff upgrade scan triggered — check the Staffing Manager cockpit for direct-pair upgrade options!")
                if ev.requires_handover_brief:
                    parts.append("Mid-flight replacement ready — past work frozen as completed; check Cockpit to assign replacement & generate handover brief.")
                if ev.warnings:
                    parts.append("Warnings: " + "; ".join(ev.warnings))
                reply_text = " ".join(parts)
            else:
                reply_text = ev.clarification_question or ev.assistant_reply or "No change applied to the active plan."

            bot_msg = post_thread_message(
                conn,
                thread_id=thread_id,
                sender_role="assistant",
                sender_name="Mistral Staffing AI (T2)",
                content=reply_text,
                structured_payload={
                    "agent": "t2_change_of_plan",
                    "model": trace.model,
                    "latency_ms": round(trace.latency_ms, 1),
                    "intent": ev.intent,
                    "overall_status": ev.overall_status,
                    "cutover_date": ev.cutover_date,
                    "applied": applied,
                },
            )
            return {
                "route": "t2_change_of_plan",
                "project_id": project_id,
                "bot_message": bot_msg,
                "evaluated": ev.model_dump(),
                "applied": applied,
                "model": trace.model,
                "latency_ms": round(trace.latency_ms, 1),
            }

        # Route 2: Initial Intake (T1 Small 4) or Follow-up Clarification / Offer Q&A (T1b Large 4 r=low)
        prior_state = _build_prior_state_from_db(conn, project_id) if project_id else None
        try:
            t1_agent = IntakeAgent()
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        trace = t1_agent.run(
            payload.message,
            reference_date=ref,
            prior_state=prior_state,
            recent_thread_messages=recent_for_llm or None,
        )
        if not trace.schema_valid or trace.evaluated is None:
            raise HTTPException(status_code=502, detail=trace.error or "Intake parsing failed.")

        ev = trace.evaluated
        persisted = None
        if ev.overall_status != "no_action" and ev.requests:
            persisted = persist_intake_result(
                conn,
                ev,
                account_lead_name=payload.sender_name,
                project_id=project_id,
                thread_id=thread_id,
            )
            project_id = persisted["project_id"]

        if ev.overall_status == "no_action":
            reply_text = ev.assistant_reply or "I left your current request unchanged."
        elif ev.clarification_question:
            reply_text = ev.clarification_question
        else:
            summaries = []
            for idx, r in enumerate(ev.requests, start=1):
                dates = r.workshop_datetime_iso or f"{r.start_date} → {r.end_date}"
                loc = f"{r.region} {r.work_mode}" + (f" ({r.city})" if r.city else "")
                summaries.append(
                    f"#{idx} {r.kind.upper()} ({r.headcount_needed}x @ {int(r.fte_per_slot * 100)}% FTE, {dates}, {loc}, skills: {', '.join(r.primary_skill_slugs + r.emerging_skills)})"
                )
            budget = f" · ${int(ev.contract_value_usd):,}" if ev.contract_value_usd else ""
            reply_text = (
                f"**{ev.customer_name or 'Request'}**{budget} is **READY** for matching in the Staffing Manager cockpit:\n- "
                + "\n- ".join(summaries)
            )

        route_label = "t1b_intake_patch" if prior_state else "t1_intake"
        bot_msg = post_thread_message(
            conn,
            thread_id=thread_id,
            sender_role="assistant",
            sender_name=f"Mistral Staffing AI ({trace.model})",
            content=reply_text,
            structured_payload={
                "agent": route_label,
                "model": trace.model,
                "latency_ms": round(trace.latency_ms, 1),
                "intent": ev.intent,
                "overall_status": ev.overall_status,
                "project_id": project_id,
                "request_ids": persisted["request_ids"] if persisted else [],
                "requests": [r.model_dump() for r in ev.requests],
            },
        )
        return {
            "route": route_label,
            "project_id": project_id,
            "bot_message": bot_msg,
            "evaluated": ev.model_dump(),
            "persisted": persisted,
            "model": trace.model,
            "latency_ms": round(trace.latency_ms, 1),
        }

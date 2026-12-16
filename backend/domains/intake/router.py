"""Intake Domain Router — T1/T1b Parsing + Full Conversational Web Thread Simulator Orchestrator."""

from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.adapters.channel import create_thread, get_thread_messages
from backend.core.db import db_session
from backend.core.exceptions import DomainError, raise_http_for_domain_error
from backend.domains.intake.agent import IntakeAgent
from backend.domains.intake.persistence import (
    build_prior_state_from_db,
    project_has_confirmed_staffing,
)
from backend.domains.intake.responder import compose_natural_thread_reply
from backend.domains.intake.schemas import EvaluatedIntakeResult, ThreadMessage
from backend.domains.intake.service import (
    AgentConfigurationError,
    AgentInferenceError,
    process_intake_thread_message,
)

# Backwards-compatible aliases for tests referencing internal helper names
_build_prior_state_from_db = build_prior_state_from_db
_project_has_confirmed_staffing = project_has_confirmed_staffing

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


@router.get("/threads/{thread_id}")
def get_thread(thread_id: str) -> dict[str, Any]:
    """Fetch a single intake conversation thread and its messages."""
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT ct.*, pr.customer_name, pr.title AS project_title, pr.contract_value_usd
            FROM conversation_threads ct
            LEFT JOIN projects pr ON pr.id = ct.project_id
            WHERE ct.id = ?
            """,
            (thread_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail=f"Thread not found: {thread_id}")
        item = dict(row)
        item["messages"] = get_thread_messages(conn, thread_id)
        return item


@router.post("/threads")
def create_intake_thread(payload: CreateThreadRequest) -> dict[str, Any]:
    with db_session() as conn:
        tid = create_thread(conn, thread_purpose="al_intake")
        return {"thread_id": tid, "account_lead_name": payload.account_lead_name, "messages": []}


@router.post("/threads/{thread_id}/message")
def send_thread_message(thread_id: str, payload: ThreadMessageInput) -> dict[str, Any]:
    """End-to-end conversational thread handler routing seamlessly across T1 -> T1b -> T2!"""
    try:
        return process_intake_thread_message(
            thread_id,
            message=payload.message,
            sender_name=payload.sender_name,
            reference_date=payload.reference_date,
            reply_composer=compose_natural_thread_reply,
        )
    except AgentConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AgentInferenceError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except DomainError as exc:
        raise_http_for_domain_error(exc)

"""Analytics Domain Router — Leadership KPIs (R8/R9), Alerts, Demo Reset & Live SSE Stream."""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from backend.core.db import db_session, log_activity
from backend.core.events import event_bus
from backend.core.exceptions import DomainError, raise_http_for_domain_error
from backend.core.seed import seed_database
from backend.domains.analytics.kpis import get_leadership_dashboard_snapshot
from backend.domains.analytics.qa_agent import LeadershipQAAgent
from backend.domains.slack.bridge import slack_bridge

router = APIRouter(tags=["analytics"])

DemoScenario = Literal["golden_1b", "golden_1a", "golden_2b"]


class LeadershipQAPayload(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    model: str | None = None


class AlertDirectivePayload(BaseModel):
    status: Literal["open", "acknowledged", "actioned"] = "actioned"
    directive_note: str = Field(min_length=1, max_length=2000)


class DemoResetPayload(BaseModel):
    scenario: DemoScenario = "golden_1b"


@router.post("/api/analytics/qa")
def leadership_qa(payload: LeadershipQAPayload) -> dict[str, Any]:
    """T5 Leadership Q&A — Mistral Function Calling over deterministic SQL KPI tools."""
    try:
        agent = LeadershipQAAgent()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    trace = agent.run(payload.question, conn=None, model=payload.model)

    if not trace.schema_valid or trace.result is None:
        raise HTTPException(status_code=502, detail=trace.error or "Leadership Q&A failed.")

    return {
        "result": trace.result.model_dump(),
        "tool_calls": trace.tool_calls,
        "model": trace.model,
        "latency_ms": round(trace.latency_ms, 1),
        "cost_usd": round(trace.cost_usd, 6),
    }


@router.get("/api/analytics/dashboard")
def leadership_dashboard(
    month: str | None = Query(default=None),
    region: str | None = Query(default=None),
) -> dict[str, Any]:
    target_month = month or dt.date.today().strftime("%Y-%m")
    with db_session() as conn:
        try:
            return get_leadership_dashboard_snapshot(conn, month=target_month, region=region or None)
        except DomainError as exc:
            raise_http_for_domain_error(exc)


@router.post("/api/analytics/alerts/{alert_id}/directive")
def action_leadership_alert(alert_id: str, payload: AlertDirectivePayload) -> dict[str, Any]:
    with db_session() as conn:
        row = conn.execute("SELECT id FROM leadership_alerts WHERE id = ?", (alert_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail=f"Alert not found: {alert_id}")
        conn.execute(
            "UPDATE leadership_alerts SET status = ?, directive_note = ? WHERE id = ?",
            (payload.status, payload.directive_note, alert_id),
        )
        log_activity(
            conn,
            entity_type="alert",
            entity_id=alert_id,
            event_type="LEADERSHIP_DIRECTIVE",
            actor_role="leadership",
            payload=payload.model_dump(),
        )
        event_bus.publish("leadership_alert_updated", {"alert_id": alert_id, "status": payload.status})
        return {"alert_id": alert_id, "status": payload.status, "directive_note": payload.directive_note}


@router.post("/api/demo/reset")
def reset_demo_database(
    payload: DemoResetPayload | None = None,
    scenario: Annotated[DemoScenario | None, Query()] = None,
) -> dict[str, Any]:
    """Reset SQLite database to a clean 420-profile demo scenario (accepts JSON body `{scenario}` or query `?scenario=...`)."""
    effective_scenario: DemoScenario = payload.scenario if payload is not None else (scenario or "golden_1b")
    with db_session() as conn:
        stats = seed_database(
            conn,
            scenario=effective_scenario,
            include_showcase_queue=True,
            anchor_date=dt.date.today(),
        )
        event_bus.publish("demo_reset", {"scenario": effective_scenario, "stats": stats})
    slack_bridge.reset_dedup()
    return {"scenario": effective_scenario, "stats": stats}


@router.get("/api/events/stream")
async def sse_events_stream(
    role: Literal["al", "sm", "staff", "lead"] = Query(default="al"),
) -> StreamingResponse:
    return StreamingResponse(
        event_bus.subscribe(role=role),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )

"""Slack Status & Interactive Dry-Run Simulator HTTP Router (`/api/slack/*`)."""

from __future__ import annotations

import datetime as dt
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from backend.domains.slack.handlers import (
    handle_slack_action,
    handle_slack_message,
    handle_slack_view_submission,
    handle_slash_command,
)
from backend.domains.slack.socket_worker import get_slack_runtime_status
from backend.domains.slack.transport import get_slack_transport

router = APIRouter(prefix="/api/slack", tags=["slack"])


class SimulateMessagePayload(BaseModel):
    channel_id: str = Field(default="C-STAFFING-REQ", min_length=1)
    text: str = Field(min_length=1, max_length=8000)
    thread_ts: str | None = None
    message_ts: str | None = None
    user_name: str = "Gabriel Moreau"
    reference_date: dt.date | None = None


class SimulateActionPayload(BaseModel):
    action_id: Literal[
        "staff_checkin_accept",
        "staff_checkin_decline",
        "al_plan_approve",
        "al_plan_reject",
        "sm_propose_top1",
        "leadership_alert_ack",
    ]
    value: str = Field(min_length=1)
    channel_id: str = ""
    message_ts: str = ""
    trigger_id: str | None = None
    feedback: str | None = None
    reason: str | None = None


class SimulateViewSubmitPayload(BaseModel):
    callback_id: Literal["modal_staff_decline_submit", "modal_al_reject_submit"]
    private_metadata: str = "{}"
    reason: str = Field(min_length=1, max_length=2000)


class SimulateCommandPayload(BaseModel):
    command: Literal["/staffing", "/staffing-qa"] = "/staffing"
    text: str = ""
    channel_id: str = "C-STAFFING-REQ"
    user_name: str = "Gabriel Moreau"
    reference_date: dt.date | None = None


@router.get("/status")
def slack_status() -> dict[str, Any]:
    """Return live Socket Mode vs Dry-Run Simulator status and channel configuration."""
    return get_slack_runtime_status()


_LIVE_PUBLIC_OUTBOX_KINDS = frozenset(
    {
        "al_approval",
        "al_decision_resolved",
        "plan_confirmed",
        "client_brief",
        "intake_thinking",
        "intake_reply",
        "slash_command_anchor",
    }
)


def _require_simulator_mode() -> None:
    tx = get_slack_transport()
    if tx.mode == "live_socket_mode":
        raise HTTPException(
            status_code=403,
            detail="Slack simulator endpoints are disabled while live_socket_mode is active.",
        )


@router.get("/outbox")
def slack_outbox(limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    """Inspect recorded outbound Slack Block Kit messages (strict public allowlist in live mode)."""
    tx = get_slack_transport()
    if tx.mode == "live_socket_mode":
        items = [
            m
            for m in tx.list_outbox(limit=200)
            if str((m.get("metadata") or {}).get("kind") or "") in _LIVE_PUBLIC_OUTBOX_KINDS
        ][-limit:]
    else:
        items = tx.list_outbox(limit=limit)
    return {"mode": tx.mode, "count": len(items), "messages": items}


@router.post("/outbox/clear")
def clear_slack_outbox() -> dict[str, Any]:
    """Clear recorded outbound Slack simulator history."""
    _require_simulator_mode()
    tx = get_slack_transport()
    tx.clear_outbox()
    return {"cleared": True, "mode": tx.mode}


@router.post("/simulate/message")
def simulate_slack_message(payload: SimulateMessagePayload) -> dict[str, Any]:
    """Inject a Slack channel/DM/thread message through the exact same Socket Mode handler."""
    _require_simulator_mode()
    ts = payload.message_ts or f"1700000001.{abs(hash((payload.channel_id, payload.text, payload.thread_ts))) % 999999:06d}"
    return handle_slack_message(
        {
            "channel": payload.channel_id,
            "ts": ts,
            "thread_ts": payload.thread_ts or ts,
            "text": payload.text,
            "user_name": payload.user_name,
        },
        reference_date=payload.reference_date,
    )


@router.post("/simulate/action")
def simulate_slack_action(payload: SimulateActionPayload) -> dict[str, Any]:
    """Simulate clicking any Slack Block Kit interactive button (Specialist / AL / Leadership)."""
    _require_simulator_mode()
    return handle_slack_action(payload.model_dump())


@router.post("/simulate/view")
def simulate_slack_view(payload: SimulateViewSubmitPayload) -> dict[str, Any]:
    """Simulate submitting a Slack decline/rejection modal."""
    _require_simulator_mode()
    return handle_slack_view_submission(
        {
            "view": {
                "callback_id": payload.callback_id,
                "private_metadata": payload.private_metadata,
                "state": {
                    "values": {
                        "reason_block": {"reason_input": {"value": payload.reason}},
                    }
                },
            }
        }
    )


@router.post("/simulate/command")
def simulate_slack_command(payload: SimulateCommandPayload) -> dict[str, Any]:
    """Simulate `/staffing` or `/staffing-qa` Slack slash commands."""
    _require_simulator_mode()
    return handle_slash_command(
        command=payload.command,
        text=payload.text,
        channel_id=payload.channel_id,
        user_name=payload.user_name,
        reference_date=payload.reference_date,
    )

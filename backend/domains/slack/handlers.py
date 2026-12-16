"""Transport-Agnostic Slack Event, Block Kit Action, Modal & Slash Command Handlers.

Works identically with:
- Real Slack Socket Mode (`slack_bolt` -> `LiveSlackWebTransport`)
- Offline Dry-Run Simulator (`/api/slack/simulate/*` & pytest -> `RecordingDryRunTransport`)
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import threading
from collections import deque
from typing import Any

from backend.adapters.channel import find_or_create_slack_thread
from backend.core.config import get_settings
from backend.core.db import db_session, log_activity
from backend.core.events import event_bus
from backend.core.exceptions import DomainError
from backend.domains.analytics.qa_agent import LeadershipQAAgent
from backend.domains.intake import router as intake_router_mod
from backend.domains.intake.service import (
    AgentConfigurationError,
    AgentInferenceError,
    process_intake_thread_message,
)
from backend.domains.slack.blocks import (
    ACTION_AL_APPROVE,
    ACTION_AL_REJECT,
    ACTION_LEADERSHIP_ACK,
    ACTION_SM_PROPOSE_TOP1,
    ACTION_STAFF_ACCEPT,
    ACTION_STAFF_DECLINE,
    MODAL_AL_REJECT,
    MODAL_STAFF_DECLINE,
    build_al_approval_resolved_blocks,
    build_intake_status_blocks,
    build_leadership_qa_blocks,
    build_reason_modal,
    build_sm_ready_resolved_blocks,
    build_staff_checkin_resolved_blocks,
)
from backend.domains.slack.transport import SlackTransport, get_slack_transport
from backend.domains.staffing.plan_b import generate_staffing_plans
from backend.domains.staffing.plan_service import (
    decide_plan_by_account_lead,
    propose_plan_for_request,
    respond_staff_checkin,
)
from backend.domains.staffing.router import _maybe_generate_briefs_bg

logger = logging.getLogger(__name__)

_MENTION_RE = re.compile(r"<@[A-Z0-9]+(?:\|[^>]+)?>")
_SEEN_LOCK = threading.Lock()
_SEEN_EVENTS: deque[str] = deque(maxlen=512)
_SEEN_SET: set[str] = set()


def _mark_event_seen(event_key: str) -> bool:
    """Return True if this Slack event was ALREADY processed (idempotency guard for Slack retries)."""
    with _SEEN_LOCK:
        if event_key in _SEEN_SET:
            return True
        if len(_SEEN_EVENTS) >= _SEEN_EVENTS.maxlen:
            oldest = _SEEN_EVENTS.popleft()
            _SEEN_SET.discard(oldest)
        _SEEN_EVENTS.append(event_key)
        _SEEN_SET.add(event_key)
        return False


def clear_seen_events() -> None:
    """Reset deduplication cache (used in tests)."""
    with _SEEN_LOCK:
        _SEEN_EVENTS.clear()
        _SEEN_SET.clear()


def _clean_slack_text(raw_text: str) -> str:
    return _MENTION_RE.sub("", raw_text or "").strip()


def _is_leadership_channel(channel_id: str) -> bool:
    settings = get_settings()
    if settings.slack_leadership_channel and channel_id == settings.slack_leadership_channel:
        return True
    return channel_id.lower() in ("#leadership-staffing", "leadership-staffing", "c-leadership", "#demo-leadership-staffing")


def _is_leadership_query(channel_id: str, text: str) -> tuple[bool, str, bool]:
    """Return `(is_qa, clean_question, is_authorized_channel)` enforcing R9 channel isolation."""
    low = text.strip().lower()
    if _is_leadership_channel(channel_id):
        return True, text.strip(), True
    for prefix in ("kpi:", "leadership:", "/staffing-qa"):
        if low.startswith(prefix):
            return True, text.strip()[len(prefix) :].strip(), False
    return False, text.strip(), False


def _run_leadership_qa_to_slack(
    *,
    question: str,
    channel_id: str,
    thread_ts: str | None,
    transport: SlackTransport,
) -> dict[str, Any]:
    try:
        agent = LeadershipQAAgent()
    except RuntimeError as exc:
        msg = f"⚠️ Leadership Q&A indisponible : {exc}"
        posted = transport.post_message(channel=channel_id, thread_ts=thread_ts, text=msg)
        return {"route": "leadership_qa_error", "error": str(exc), "slack_message": posted}

    trace = agent.run(question, conn=None)

    if not trace.schema_valid or trace.result is None:
        msg = f"⚠️ Impossible de répondre à la question KPI : {trace.error or 'erreur LLM'}."
        posted = transport.post_message(channel=channel_id, thread_ts=thread_ts, text=msg)
        return {"route": "leadership_qa_error", "error": trace.error, "slack_message": posted}

    res_dict = trace.result.model_dump()
    blocks = build_leadership_qa_blocks(
        question=question,
        result_dict=res_dict,
        tool_calls=trace.tool_calls,
        model=trace.model,
        latency_ms=trace.latency_ms,
    )
    fallback_text = str(res_dict.get("answer_md") or "Réponse KPI prête.")
    posted = transport.post_message(
        channel=channel_id,
        thread_ts=thread_ts,
        text=fallback_text,
        blocks=blocks,
        metadata={"kind": "leadership_qa", "model": trace.model},
    )
    return {
        "route": "t5_leadership_qa",
        "result": res_dict,
        "tool_calls": trace.tool_calls,
        "slack_message": posted,
    }


def handle_slack_message(
    event: dict[str, Any],
    *,
    transport: SlackTransport | None = None,
    reference_date: dt.date | None = None,
) -> dict[str, Any]:
    """Process an inbound Slack message (`message` or `app_mention`) into T1 / T1b / T2 or T5."""
    tx = transport or get_slack_transport()
    if event.get("bot_id") or event.get("subtype") in ("bot_message", "message_changed", "message_deleted"):
        return {"ignored": True, "reason": "bot_or_subtype"}

    channel_id = str(event.get("channel") or "").strip()
    message_ts = str(event.get("ts") or "").strip()
    thread_ts = str(event.get("thread_ts") or message_ts).strip()
    text = _clean_slack_text(str(event.get("text") or ""))
    sender_name = str(event.get("user_name") or event.get("user") or "Slack Account Lead")

    if not channel_id or not text:
        return {"ignored": True, "reason": "empty_channel_or_text"}

    if message_ts and _mark_event_seen(f"msg:{channel_id}:{message_ts}"):
        return {"ignored": True, "reason": "duplicate_retry"}

    if message_ts:
        tx.add_reaction(channel=channel_id, timestamp=message_ts, name="eyes")

    # Leadership channel / KPI prefix -> T5 Leadership Q&A (strict R9 channel gate!)
    is_qa, clean_q, qa_allowed = _is_leadership_query(channel_id, text)
    if is_qa and clean_q:
        if not qa_allowed:
            refusal = "🔒 Les requêtes KPI Leadership (données agrégées multi-clients) sont réservées au canal `#leadership-staffing`."
            posted = tx.post_message(channel=channel_id, thread_ts=thread_ts or None, text=refusal)
            return {"route": "leadership_qa_forbidden_channel", "slack_message": posted}
        return _run_leadership_qa_to_slack(
            question=clean_q,
            channel_id=channel_id,
            thread_ts=thread_ts or None,
            transport=tx,
        )

    # Immediate feedback placeholder in live Socket Mode so users never face 15-30s silent dead air
    placeholder_ts: str | None = None
    if tx.mode == "live_socket_mode":
        ph = tx.post_message(
            channel=channel_id,
            thread_ts=thread_ts or None,
            text="⏳ Mistral Staffing AI analyse votre message…",
            metadata={"kind": "intake_thinking"},
        )
        placeholder_ts = str(ph.get("ts") or "") or None

    # Intake / Clarification / T2 Change of Plan -> 1:1 SQLite conversation_thread
    with db_session() as conn:
        internal_tid = find_or_create_slack_thread(
            conn,
            channel_id=channel_id,
            thread_ts=thread_ts or f"slack-{channel_id}",
            thread_purpose="al_intake",
        )

    try:
        outcome = process_intake_thread_message(
            internal_tid,
            message=text,
            sender_name=sender_name,
            reference_date=reference_date,
            external_message_ts=message_ts or None,
            reply_composer=intake_router_mod.compose_natural_thread_reply,
        )
    except (AgentConfigurationError, AgentInferenceError, DomainError) as exc:
        err_msg = f"⚠️ Mistral Staffing AI n'a pas pu traiter ce message : {exc}"
        if placeholder_ts:
            posted = tx.update_message(channel=channel_id, ts=placeholder_ts, text=err_msg)
        else:
            posted = tx.post_message(channel=channel_id, thread_ts=thread_ts or None, text=err_msg)
        return {"route": "error", "thread_id": internal_tid, "error": str(exc), "slack_message": posted}

    settings = get_settings()
    reply_text = str(outcome["bot_message"]["content"])
    blocks = build_intake_status_blocks(
        reply_text=reply_text,
        route=str(outcome["route"]),
        evaluated=outcome.get("evaluated"),
        project_id=outcome.get("project_id"),
        app_url=settings.app_public_url,
    )
    meta = {
        "kind": "intake_reply",
        "route": outcome["route"],
        "thread_id": internal_tid,
        "project_id": outcome.get("project_id"),
    }
    if placeholder_ts:
        posted = tx.update_message(
            channel=channel_id,
            ts=placeholder_ts,
            text=reply_text,
            blocks=blocks,
            metadata=meta,
        )
    else:
        posted = tx.post_message(
            channel=channel_id,
            thread_ts=thread_ts or None,
            text=reply_text,
            blocks=blocks,
            metadata=meta,
        )
    return {
        **outcome,
        "thread_id": internal_tid,
        "slack_message": posted,
    }


def _extract_action_context(payload: dict[str, Any]) -> tuple[str, str, str, str, str | None, str | None]:
    """Normalize either a raw Slack Bolt block_actions payload OR a flat simulator dict."""
    if "actions" in payload and isinstance(payload["actions"], list) and payload["actions"]:
        act = payload["actions"][0]
        action_id = str(act.get("action_id") or "")
        value = str(act.get("value") or "")
        channel_id = str((payload.get("channel") or {}).get("id") or (payload.get("container") or {}).get("channel_id") or "")
        message_ts = str((payload.get("message") or {}).get("ts") or (payload.get("container") or {}).get("message_ts") or "")
        trigger_id = str(payload.get("trigger_id") or "") or None
        feedback = payload.get("feedback") or payload.get("reason")
        return action_id, value, channel_id, message_ts, trigger_id, (str(feedback) if feedback else None)

    return (
        str(payload.get("action_id") or ""),
        str(payload.get("value") or ""),
        str(payload.get("channel_id") or ""),
        str(payload.get("message_ts") or ""),
        str(payload.get("trigger_id") or "") or None,
        (str(payload["feedback"]) if payload.get("feedback") else (str(payload["reason"]) if payload.get("reason") else None)),
    )


def _apply_staff_checkin_and_update_card(
    *,
    allocation_id: str,
    decision: str,
    feedback: str | None,
    channel_id: str,
    message_ts: str,
    transport: SlackTransport,
) -> dict[str, Any]:
    with db_session() as conn:
        res = respond_staff_checkin(
            conn,
            allocation_id=allocation_id,
            decision=decision,  # type: ignore[arg-type]
            feedback=feedback,
        )
        meta = conn.execute(
            """
            SELECT p.full_name, pr.customer_name
            FROM allocations a
            JOIN people p ON p.id = a.person_id
            JOIN staffing_requests sr ON sr.id = a.request_id
            JOIN projects pr ON pr.id = sr.project_id
            WHERE a.id = ?
            """,
            (allocation_id,),
        ).fetchone()
        person_name = str(meta["full_name"]) if meta else "Spécialiste"
        customer_name = str(meta["customer_name"]) if meta else "Projet"

    blocks = build_staff_checkin_resolved_blocks(
        allocation_id=allocation_id,
        person_name=person_name,
        customer_name=customer_name,
        decision=decision,
        feedback=feedback,
        promoted_to_al=bool(res.get("promoted_to_al")),
    )
    text = f"{person_name} : {decision} ({customer_name})"
    slack_res: dict[str, Any] | None = None
    if channel_id and message_ts:
        slack_res = transport.update_message(
            channel=channel_id,
            ts=message_ts,
            text=text,
            blocks=blocks,
            metadata={"kind": "staff_checkin_resolved", "allocation_id": allocation_id, "decision": decision},
        )

    if res.get("auto_confirmed") and res.get("confirmation"):
        pid = str(res["confirmation"]["project_id"])
        if transport.mode == "live_socket_mode":
            threading.Thread(
                target=_maybe_generate_briefs_bg,
                args=(pid,),
                daemon=True,
                name=f"t4-briefs-{pid[:8]}",
            ).start()
        else:
            _maybe_generate_briefs_bg(pid)

    return {"action": f"staff_{decision}", "result": res, "slack_update": slack_res}


def _apply_al_decision_and_update_card(
    *,
    plan_id: str,
    decision: str,
    reason: str | None,
    channel_id: str,
    message_ts: str,
    transport: SlackTransport,
) -> dict[str, Any]:
    with db_session() as conn:
        meta = conn.execute(
            """
            SELECT sp.title, pr.customer_name, pr.id AS project_id
            FROM staffing_plans sp
            JOIN staffing_requests sr ON sr.id = sp.request_id
            JOIN projects pr ON pr.id = sr.project_id
            WHERE sp.id = ?
            """,
            (plan_id,),
        ).fetchone()
        plan_title = str(meta["title"]) if meta else plan_id
        customer_name = str(meta["customer_name"]) if meta else "Projet"
        res = decide_plan_by_account_lead(
            conn,
            plan_id=plan_id,
            decision=decision,  # type: ignore[arg-type]
            reason=reason,
        )

    blocks = build_al_approval_resolved_blocks(
        plan_id=plan_id,
        plan_title=plan_title,
        customer_name=customer_name,
        decision=decision,
        reason=reason,
        auto_confirmed=bool(res.get("auto_confirmed")),
    )
    text = f"Plan {plan_title} ({customer_name}) : {decision}"
    slack_res: dict[str, Any] | None = None
    if channel_id and message_ts:
        slack_res = transport.update_message(
            channel=channel_id,
            ts=message_ts,
            text=text,
            blocks=blocks,
            metadata={"kind": "al_decision_resolved", "plan_id": plan_id, "decision": decision},
        )

    if res.get("auto_confirmed") and res.get("confirmation"):
        pid = str(res["confirmation"]["project_id"])
        if transport.mode == "live_socket_mode":
            threading.Thread(
                target=_maybe_generate_briefs_bg,
                args=(pid,),
                daemon=True,
                name=f"t4-briefs-{pid[:8]}",
            ).start()
        else:
            _maybe_generate_briefs_bg(pid)

    return {"action": f"al_{decision}", "result": res, "slack_update": slack_res}


def handle_slack_action(
    payload: dict[str, Any],
    *,
    transport: SlackTransport | None = None,
) -> dict[str, Any]:
    """Handle interactive Block Kit button clicks across Specialist, Account Lead & Leadership."""
    tx = transport or get_slack_transport()
    action_id, value, channel_id, message_ts, trigger_id, feedback = _extract_action_context(payload)

    try:
        if action_id == ACTION_STAFF_ACCEPT:
            return _apply_staff_checkin_and_update_card(
                allocation_id=value,
                decision="approved",
                feedback=feedback,
                channel_id=channel_id,
                message_ts=message_ts,
                transport=tx,
            )

        if action_id == ACTION_STAFF_DECLINE:
            if trigger_id and not feedback:
                view = build_reason_modal(
                    callback_id=MODAL_STAFF_DECLINE,
                    private_metadata=json.dumps(
                        {"allocation_id": value, "channel_id": channel_id, "message_ts": message_ts}
                    ),
                    title="Décliner l'affectation",
                    label="Motif ou contrainte d'agenda",
                    placeholder="Ex: En congés cette semaine / conflit client / préfère remote...",
                )
                modal_res = tx.open_modal(trigger_id=trigger_id, view=view)
                return {"action": "modal_opened", "modal": MODAL_STAFF_DECLINE, "slack_modal": modal_res}
            return _apply_staff_checkin_and_update_card(
                allocation_id=value,
                decision="declined_with_constraint",
                feedback=feedback or "Décliné via Slack",
                channel_id=channel_id,
                message_ts=message_ts,
                transport=tx,
            )

        if action_id == ACTION_AL_APPROVE:
            return _apply_al_decision_and_update_card(
                plan_id=value,
                decision="approved",
                reason=None,
                channel_id=channel_id,
                message_ts=message_ts,
                transport=tx,
            )

        if action_id == ACTION_AL_REJECT:
            if trigger_id and not feedback:
                view = build_reason_modal(
                    callback_id=MODAL_AL_REJECT,
                    private_metadata=json.dumps(
                        {"plan_id": value, "channel_id": channel_id, "message_ts": message_ts}
                    ),
                    title="Refuser le plan",
                    label="Pourquoi demander un autre profil ?",
                    placeholder="Ex: Le client veut un profil plus senior ou francophone natif...",
                )
                modal_res = tx.open_modal(trigger_id=trigger_id, view=view)
                return {"action": "modal_opened", "modal": MODAL_AL_REJECT, "slack_modal": modal_res}
            return _apply_al_decision_and_update_card(
                plan_id=value,
                decision="rejected",
                reason=feedback or "Autre profil demandé via Slack",
                channel_id=channel_id,
                message_ts=message_ts,
                transport=tx,
            )

        if action_id == ACTION_SM_PROPOSE_TOP1:
            settings = get_settings()
            with db_session() as conn:
                req_row = conn.execute(
                    """
                    SELECT sr.id, sr.project_id, pr.customer_name
                    FROM staffing_requests sr JOIN projects pr ON pr.id = sr.project_id
                    WHERE sr.id = ?
                    """,
                    (value,),
                ).fetchone()
                if req_row is None:
                    if channel_id:
                        tx.post_message(channel=channel_id, thread_ts=message_ts or None, text=f"⚠️ Demande introuvable : `{value}`.")
                    return {"action": "sm_propose_top1", "error": f"Demande introuvable : {value}"}
                plans = generate_staffing_plans(conn, value).get("plans") or []
                if not plans:
                    if channel_id:
                        tx.post_message(
                            channel=channel_id,
                            thread_ts=message_ts or None,
                            text="⚠️ Aucun plan disponible à cet instant — ouvrez le Cockpit SM pour arbitrer ou escalader.",
                        )
                    return {"action": "sm_propose_top1", "error": "Aucun plan disponible — ouvrir le Cockpit SM."}
                top_plan = plans[0]
                prop = propose_plan_for_request(conn, request_id=value, plan_dict=top_plan)
                team_names = list(
                    dict.fromkeys(str(s.get("person_name") or "") for s in (top_plan.get("slots") or []) if s.get("person_name"))
                )
                customer_name = str(req_row["customer_name"])
                project_id = str(req_row["project_id"])
                plan_title = str(top_plan.get("title") or prop["plan_id"])

            slack_res = None
            if channel_id and message_ts:
                slack_res = tx.update_message(
                    channel=channel_id,
                    ts=message_ts,
                    text=f"Plan {plan_title} proposé pour {customer_name}",
                    blocks=build_sm_ready_resolved_blocks(
                        request_id=value,
                        project_id=project_id,
                        customer_name=customer_name,
                        plan_title=plan_title,
                        team_names=team_names,
                        app_url=settings.app_public_url,
                    ),
                    metadata={"kind": "sm_top1_proposed", "request_id": value, "plan_id": prop["plan_id"]},
                )
            return {"action": "sm_propose_top1", "result": prop, "slack_update": slack_res}

        if action_id == ACTION_LEADERSHIP_ACK:
            with db_session() as conn:
                conn.execute(
                    "UPDATE leadership_alerts SET status = 'acknowledged', directive_note = COALESCE(directive_note, ?) WHERE id = ?",
                    (feedback or "Pris en compte via Slack", value),
                )
                log_activity(
                    conn,
                    entity_type="alert",
                    entity_id=value,
                    event_type="LEADERSHIP_DIRECTIVE",
                    actor_role="leadership",
                    payload={"status": "acknowledged", "source": "slack"},
                )
                event_bus.publish("leadership_alert_updated", {"alert_id": value, "status": "acknowledged"})
            slack_res = None
            if channel_id and message_ts:
                slack_res = tx.update_message(
                    channel=channel_id,
                    ts=message_ts,
                    text=f"✓ Alerte {value} prise en compte.",
                    blocks=[
                        {
                            "type": "section",
                            "text": {"type": "mrkdwn", "text": f"✅ Alerte `{value}` prise en compte par Leadership."},
                        }
                    ],
                    metadata={"kind": "leadership_alert_acked", "alert_id": value},
                )
            return {"action": "leadership_ack", "alert_id": value, "slack_update": slack_res}

        return {"ignored": True, "reason": f"unknown_action:{action_id}"}
    except DomainError as exc:
        if channel_id:
            tx.post_message(
                channel=channel_id,
                thread_ts=message_ts or None,
                text=f"⚠️ Action impossible : {exc}",
            )
        return {"action": action_id, "error": str(exc)}


def handle_slack_view_submission(
    payload: dict[str, Any],
    *,
    transport: SlackTransport | None = None,
) -> dict[str, Any]:
    """Process Slack modal submissions for Specialist decline & AL plan rejection."""
    tx = transport or get_slack_transport()
    view = payload.get("view") or {}
    callback_id = str(view.get("callback_id") or "")
    try:
        meta = json.loads(str(view.get("private_metadata") or "{}"))
    except json.JSONDecodeError:
        meta = {}

    values = (view.get("state") or {}).get("values") or {}
    reason = (
        ((values.get("reason_block") or {}).get("reason_input") or {}).get("value")
        or payload.get("reason")
        or ""
    )
    reason_str = str(reason).strip() or None

    if callback_id == MODAL_STAFF_DECLINE:
        return _apply_staff_checkin_and_update_card(
            allocation_id=str(meta.get("allocation_id") or ""),
            decision="declined_with_constraint",
            feedback=reason_str or "Décliné via modal Slack",
            channel_id=str(meta.get("channel_id") or ""),
            message_ts=str(meta.get("message_ts") or ""),
            transport=tx,
        )
    if callback_id == MODAL_AL_REJECT:
        return _apply_al_decision_and_update_card(
            plan_id=str(meta.get("plan_id") or ""),
            decision="rejected",
            reason=reason_str or "Refusé via modal Slack",
            channel_id=str(meta.get("channel_id") or ""),
            message_ts=str(meta.get("message_ts") or ""),
            transport=tx,
        )
    return {"ignored": True, "reason": f"unknown_modal:{callback_id}"}


def handle_slash_command(
    *,
    command: str,
    text: str,
    channel_id: str,
    user_name: str = "Gabriel (Account Lead)",
    transport: SlackTransport | None = None,
    reference_date: dt.date | None = None,
) -> dict[str, Any]:
    """Handle `/staffing <demande>` and `/staffing-qa <question>` Slack slash commands."""
    tx = transport or get_slack_transport()
    cmd = command.strip().lower()
    clean = text.strip()
    if not clean:
        help_txt = (
            "Usage :\n"
            "• `/staffing Besoin d'un Applied AI Engineer RAG pour BNP avril-mai EMEA`\n"
            "• `/staffing-qa Quel est notre taux de staffing EMEA ce mois-ci ?`"
        )
        posted = tx.post_message(channel=channel_id, text=help_txt)
        return {"route": "help", "slack_message": posted}

    if cmd == "/staffing-qa" or clean.lower().startswith("kpi "):
        if not _is_leadership_channel(channel_id):
            refusal = "🔒 `/staffing-qa` est réservé au canal `#leadership-staffing` (cloisonnement R9)."
            posted = tx.post_message(channel=channel_id, text=refusal)
            return {"route": "leadership_qa_forbidden_channel", "slack_message": posted}
        q = clean[4:].strip() if clean.lower().startswith("kpi ") else clean
        return _run_leadership_qa_to_slack(question=q, channel_id=channel_id, thread_ts=None, transport=tx)

    # Create a root Slack anchor message so follow-ups in the thread stay linked 1:1!
    anchor = tx.post_message(
        channel=channel_id,
        text=f"📨 Nouvelle demande Staffing de *{user_name}* : {clean}",
        metadata={"kind": "slash_command_anchor"},
    )
    anchor_ts = str(anchor.get("ts") or "")
    return handle_slack_message(
        {
            "channel": channel_id,
            "ts": anchor_ts,
            "thread_ts": anchor_ts,
            "text": clean,
            "user_name": user_name,
        },
        transport=tx,
        reference_date=reference_date,
    )

"""Shared Conversational Thread Orchestrator (T1 -> T1b -> T2) for Web Simulator & Slack."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

from backend.adapters.channel import get_thread_messages, post_thread_message
from backend.core.db import db_session
from backend.core.exceptions import ConflictError, DomainError, NotFoundError
from backend.domains.intake.agent import IntakeAgent
from backend.domains.intake.persistence import (
    build_prior_state_from_db,
    persist_intake_result,
    project_has_confirmed_staffing,
)
from backend.domains.intake.responder import compose_natural_thread_reply
from backend.domains.staffing.coverage import compute_project_state_version
from backend.domains.staffing.cutover.agent import ChangeOfPlanAgent
from backend.domains.staffing.cutover.service import apply_cutover_change
from backend.domains.staffing.read_models import build_active_plan_dict


class AgentConfigurationError(DomainError):
    """Raised when Mistral API configuration is missing or agent fails to initialize (HTTP 503)."""


class AgentInferenceError(DomainError):
    """Raised when the upstream LLM returns an invalid schema or fails inference (HTTP 502)."""


def process_intake_thread_message(
    thread_id: str,
    *,
    message: str,
    sender_name: str = "Gabriel (Account Lead)",
    reference_date: dt.date | None = None,
    external_message_ts: str | None = None,
    reply_composer: Callable[..., tuple[str, float]] = compose_natural_thread_reply,
) -> dict[str, Any]:
    """End-to-end conversational thread handler routing seamlessly across T1 -> T1b -> T2!

    Used identically by BOTH the Web Thread Simulator HTTP endpoint AND the Slack Socket Mode bot.
    Synchronous Mistral LLM calls run strictly OUTSIDE SQLite transactions so concurrent
    requests never block on SQLite write locks during inference.
    """
    ref = reference_date or dt.date.today()

    # Phase 1: Short DB session — validate thread, snapshot context, and record user message
    with db_session() as conn:
        thread = conn.execute("SELECT * FROM conversation_threads WHERE id = ?", (thread_id,)).fetchone()
        if thread is None:
            raise NotFoundError(f"Thread not found: {thread_id}")

        project_id = str(thread["project_id"]) if thread["project_id"] else None
        prior_msgs = get_thread_messages(conn, thread_id)
        recent_for_llm = [
            {
                "role": "assistant" if m["sender_role"] == "assistant" else "user",
                "content": str(m["content"]),
            }
            for m in prior_msgs[-4:]
        ]

        post_thread_message(
            conn,
            thread_id=thread_id,
            sender_role="account_lead",
            sender_name=sender_name,
            content=message,
            external_message_ts=external_message_ts,
        )

        is_t2_route = bool(project_id and project_has_confirmed_staffing(conn, project_id))
        snapshot_version = compute_project_state_version(conn, project_id) if project_id else ""
        active_plan: dict[str, Any] | None = None
        prior_state: dict[str, Any] | None = None
        if is_t2_route and project_id:
            active_plan = build_active_plan_dict(conn, project_id)
        elif project_id:
            prior_state = build_prior_state_from_db(conn, project_id)

    # Route 1: Project ALREADY has confirmed staffing -> T2 Change of Plan / Plan Q&A
    if is_t2_route and project_id and active_plan is not None:
        try:
            t2_agent = ChangeOfPlanAgent()
        except RuntimeError as exc:
            raise AgentConfigurationError(str(exc)) from exc

        trace = t2_agent.run(
            message,
            active_plan=active_plan,
            reference_date=ref,
            recent_thread_messages=recent_for_llm or None,
        )
        if not trace.schema_valid or trace.evaluated is None:
            raise AgentInferenceError(trace.error or "Change of plan parsing failed.")

        ev = trace.evaluated
        applied = None
        if ev.intent == "change_of_plan" and ev.overall_status == "ready_for_replan":
            with db_session(immediate=True) as conn:
                if snapshot_version and compute_project_state_version(conn, project_id) != snapshot_version:
                    raise ConflictError(
                        "Project state changed concurrently while AI inference was running "
                        "(another user updated the request or staffing plan). Please retry on the latest state."
                    )
                applied = apply_cutover_change(conn, project_id=project_id, evaluated=ev, reference_date=ref)

        responder_ms = 0.0
        if ev.intent == "change_of_plan" and ev.overall_status == "ready_for_replan":
            fallback_parts = [f"Change of plan applied ({ev.timing_regime}, cutover {ev.cutover_date})."]
            if ev.upgrade_opportunity_check:
                fallback_parts.append("Pre-kickoff upgrade scan triggered in Staffing Manager cockpit.")
            if ev.requires_handover_brief:
                fallback_parts.append("Mid-flight replacement ready in cockpit (past work frozen).")
            replan_opts = (applied or {}).get("replan_options") or {}
            r5_fte_blocks = [
                rid for rid, opt in replan_opts.items() if isinstance(opt, dict) and opt.get("fte_raise_blocked_r5")
            ]
            if r5_fte_blocks:
                fallback_parts.append("FTE increase blocked by R5 capacity limit; Staffing Manager alerted.")
            ex_conflict_count = sum(
                len(opt["exclusive_focus_conflicts"])
                for opt in replan_opts.values()
                if isinstance(opt, dict) and isinstance(opt.get("exclusive_focus_conflicts"), list)
            )
            reply_text, responder_ms = reply_composer(
                latest_user_message=message,
                recent_thread_messages=recent_for_llm,
                verified_state={
                    "mode": "change_of_plan_applied",
                    "customer_name": ev.customer_name,
                    "timing_regime": ev.timing_regime,
                    "cutover_date": ev.cutover_date,
                    "actions": [a.model_dump(exclude_none=True) for a in ev.actions],
                    "upgrade_opportunity_check": ev.upgrade_opportunity_check,
                    "requires_handover_brief": ev.requires_handover_brief,
                    "warnings": ev.warnings,
                    "policy_or_contradiction_flags": ev.policy_or_contradiction_flags,
                    "fte_raise_blocked_r5": r5_fte_blocks,
                    "exclusive_focus_conflicts_count": ex_conflict_count,
                },
                fallback_text=" ".join(fallback_parts),
            )
        elif ev.clarification_question:
            reply_text, responder_ms = reply_composer(
                latest_user_message=message,
                recent_thread_messages=recent_for_llm,
                verified_state={
                    "mode": "change_of_plan_needs_info",
                    "customer_name": ev.customer_name,
                    "missing_blocking_fields": ev.missing_blocking_fields,
                    "policy_or_contradiction_flags": ev.policy_or_contradiction_flags,
                    "fallback_question": ev.clarification_question,
                },
                fallback_text=ev.clarification_question,
            )
        else:
            reply_text = ev.assistant_reply or "No change applied to the active plan."

        # Strict R9 sanitization: NEVER store internal `replan_options` (competing clients /
        # collision values / declined specialist names) in the Account Lead's thread message payload!
        safe_applied_for_thread = (
            {k: v for k, v in applied.items() if k != "replan_options"}
            if isinstance(applied, dict)
            else applied
        )
        total_ms = round(trace.latency_ms + responder_ms, 1)
        with db_session() as conn:
            bot_msg = post_thread_message(
                conn,
                thread_id=thread_id,
                sender_role="assistant",
                sender_name="Mistral Staffing AI (T2)",
                content=reply_text,
                structured_payload={
                    "agent": "t2_change_of_plan",
                    "model": trace.model,
                    "latency_ms": total_ms,
                    "intent": ev.intent,
                    "overall_status": ev.overall_status,
                    "cutover_date": ev.cutover_date,
                    "applied": safe_applied_for_thread,
                },
            )
        return {
            "route": "t2_change_of_plan",
            "project_id": project_id,
            "bot_message": bot_msg,
            "evaluated": ev.model_dump(),
            "applied": safe_applied_for_thread,
            "model": trace.model,
            "latency_ms": total_ms,
        }

    # Route 2: Initial Intake (T1) or Follow-up Clarification / Offer Q&A (T1b)
    try:
        t1_agent = IntakeAgent()
    except RuntimeError as exc:
        raise AgentConfigurationError(str(exc)) from exc

    trace = t1_agent.run(
        message,
        reference_date=ref,
        prior_state=prior_state,
        recent_thread_messages=recent_for_llm or None,
    )
    if not trace.schema_valid or trace.evaluated is None:
        raise AgentInferenceError(trace.error or "Intake parsing failed.")

    ev = trace.evaluated
    persisted = None
    will_mutate_existing = bool(
        project_id
        and (
            ev.overall_status == "cancelled"
            or (
                ev.overall_status != "no_action"
                and ev.requests
                and "no_op_confirmation" not in ev.policy_or_contradiction_flags
            )
        )
    )
    with db_session(immediate=will_mutate_existing) as conn:
        if will_mutate_existing and snapshot_version and compute_project_state_version(conn, project_id) != snapshot_version:
            raise ConflictError(
                "Project state changed concurrently while AI inference was running "
                "(another user updated the request or staffing plan). Please retry on the latest state."
            )
        if ev.overall_status == "cancelled" and project_id:
            persisted = persist_intake_result(
                conn,
                ev,
                account_lead_name=sender_name,
                project_id=project_id,
                thread_id=thread_id,
                reference_date=ref,
            )
        elif "no_op_confirmation" in ev.policy_or_contradiction_flags and project_id:
            existing_ids = [
                str(r["id"])
                for r in conn.execute(
                    "SELECT id FROM staffing_requests WHERE project_id = ? AND status != 'cancelled' ORDER BY created_at ASC",
                    (project_id,),
                ).fetchall()
            ]
            persisted = {"project_id": project_id, "request_ids": existing_ids, "status": "unchanged"}
        elif ev.overall_status != "no_action" and ev.requests:
            persisted = persist_intake_result(
                conn,
                ev,
                account_lead_name=sender_name,
                project_id=project_id,
                thread_id=thread_id,
                reference_date=ref,
            )
            project_id = persisted["project_id"]

    responder_ms = 0.0
    if ev.overall_status == "no_action":
        reply_text = ev.assistant_reply or "I left your current request unchanged."
    elif "no_op_confirmation" in ev.policy_or_contradiction_flags and project_id:
        reply_text, responder_ms = reply_composer(
            latest_user_message=message,
            recent_thread_messages=recent_for_llm,
            verified_state={
                "mode": "confirmation_ack",
                "customer_name": ev.customer_name,
                "overall_status": ev.overall_status,
            },
            fallback_text="All set — leaving your staffing request as-is in the Staffing Manager cockpit!",
        )
    elif ev.overall_status == "cancelled":
        reply_text, responder_ms = reply_composer(
            latest_user_message=message,
            recent_thread_messages=recent_for_llm,
            verified_state={
                "mode": "project_cancelled",
                "customer_name": ev.customer_name,
                "overall_status": "cancelled",
            },
            fallback_text=f"Cancelled the staffing request for {ev.customer_name or 'this project'} and removed it from the queue.",
        )
    else:
        fallback_text = ev.clarification_question or f"{ev.customer_name or 'Request'} is ready for matching."
        is_all_internal = bool(ev.requests) and all(r.commercial_scope == "internal" for r in ev.requests)
        customer_missing = (not ev.customer_name or ev.customer_name == "Unnamed Customer") and not is_all_internal
        reply_text, responder_ms = reply_composer(
            latest_user_message=message,
            recent_thread_messages=recent_for_llm,
            verified_state={
                "mode": "intake_update",
                "customer_name": None if customer_missing else ev.customer_name,
                "customer_name_missing": customer_missing,
                "project_title": ev.project_title,
                "contract_value_usd": ev.contract_value_usd,
                "overall_status": ev.overall_status,
                "policy_or_contradiction_flags": ev.policy_or_contradiction_flags,
                "requests": [
                    {
                        "kind": r.kind,
                        "status": r.status,
                        "headcount_needed": r.headcount_needed,
                        "fte_per_slot": r.fte_per_slot,
                        "adhoc_hours": r.adhoc_hours,
                        "start_date": r.start_date,
                        "end_date": r.end_date,
                        "workshop_datetime_iso": r.workshop_datetime_iso,
                        "region": r.region,
                        "work_mode": r.work_mode,
                        "city": r.city,
                        "skills": r.primary_skill_slugs + r.emerging_skills,
                        "weighted_skills": r.weighted_skills,
                        "expanded_from_jobs": r.expanded_from_jobs,
                        "missing_blocking_fields": r.missing_blocking_fields,
                        "assumed_defaults": r.assumed_defaults,
                    }
                    for r in ev.requests
                ],
            },
            fallback_text=fallback_text,
        )

    route_label = "t1b_intake_patch" if prior_state else "t1_intake"
    total_ms = round(trace.latency_ms + responder_ms, 1)
    with db_session() as conn:
        bot_msg = post_thread_message(
            conn,
            thread_id=thread_id,
            sender_role="assistant",
            sender_name=f"Mistral Staffing AI ({trace.model})",
            content=reply_text,
            structured_payload={
                "agent": route_label,
                "model": trace.model,
                "latency_ms": total_ms,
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
        "latency_ms": total_ms,
    }

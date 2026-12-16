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
from backend.domains.intake.responder import compose_natural_thread_reply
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
        "SELECT * FROM staffing_requests WHERE project_id = ? AND status != 'cancelled' ORDER BY created_at ASC",
        (project_id,),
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
        # Read-only AL-safe (R9) live staffing status so T1b can accurately answer "Is it staffed?" / "Who's proposed?"
        # Strictly omits private specialist decline feedback, daily rates, PTO, and other-client R5 collisions!
        active_plan_row = conn.execute(
            """
            SELECT strategy, title, al_approval_status, proposed_start_date, proposed_end_date
            FROM staffing_plans
            WHERE request_id = ? AND al_approval_status NOT IN ('superseded', 'rejected')
            ORDER BY created_at DESC LIMIT 1
            """,
            (r["id"],),
        ).fetchone()
        active_alloc_rows = conn.execute(
            """
            SELECT p.full_name, a.role_in_slot, a.status, a.allocated_fte, a.start_date, a.end_date, a.staff_approval_status
            FROM allocations a JOIN people p ON p.id = a.person_id
            WHERE a.request_id = ? AND a.status IN ('proposed', 'confirmed')
            ORDER BY a.slot_index ASC, a.start_date ASC
            """,
            (r["id"],),
        ).fetchall()
        req_status = str(r["status"])
        al_approved = bool(active_plan_row and str(active_plan_row["al_approval_status"]) == "approved")
        all_staff_accepted = bool(active_alloc_rows) and all(
            str(a["staff_approval_status"]) == "approved" for a in active_alloc_rows
        )
        if req_status == "needs_info":
            next_step = "missing_intake_info"
        elif req_status == "ready":
            next_step = "staffing_manager_matching_and_proposal"
        elif req_status == "proposed":
            if al_approved and all_staff_accepted:
                next_step = "staffing_manager_final_confirmation"
            elif not al_approved and not all_staff_accepted:
                next_step = "account_lead_and_specialist_approval"
            elif not al_approved:
                next_step = "account_lead_approval"
            else:
                next_step = "specialist_check_in"
        elif req_status == "confirmed":
            next_step = "confirmed_staffed"
        elif req_status == "partial":
            next_step = "midflight_slot_replacement_in_progress"
        elif req_status == "unfilled":
            next_step = "leadership_unfilled_escalation"
        else:
            next_step = req_status

        live_staffing_status = {
            "request_status": req_status,
            "awaiting_next_step": next_step,
            "active_plan": (
                {
                    "strategy": str(active_plan_row["strategy"]),
                    "title": str(active_plan_row["title"]),
                    "al_approval_status": str(active_plan_row["al_approval_status"]),
                    "proposed_start_date": active_plan_row["proposed_start_date"],
                    "proposed_end_date": active_plan_row["proposed_end_date"],
                }
                if active_plan_row
                else None
            ),
            "assigned_people": [
                {
                    "full_name": str(a["full_name"]),
                    "role_in_slot": str(a["role_in_slot"]),
                    "allocation_status": str(a["status"]),
                    "allocated_fte": float(a["allocated_fte"]),
                    "start_date": str(a["start_date"]),
                    "end_date": str(a["end_date"]),
                    "specialist_accepted": str(a["staff_approval_status"]) == "approved",
                }
                for a in active_alloc_rows
            ],
        }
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
                "matched_job_slugs": exp.get("expanded_from_jobs", []),
                "primary_skill_slugs": (
                    exp.get("explicit_primary_skills")
                    if "explicit_primary_skills" in exp
                    else [s["slug"] for s in sk_rows if s["requirement_type"] == "must_have"]
                ),
                "adjacent_skill_slugs": exp.get("adjacent_skill_slugs", []),
                "emerging_skills": exp.get("emerging_skills", []),
                "bio_keywords": exp.get("bio_keywords", []),
                "live_staffing_status": live_staffing_status,
            }
        )
    raw_cust = proj["customer_name"]
    clean_cust = None if raw_cust in (None, "", "Unnamed Customer") else str(raw_cust)
    return {
        "customer_name": clean_cust,
        "project_title": None if (proj["title"] or "").startswith("Unnamed Customer") else proj["title"],
        "contract_value_usd": proj["contract_value_usd"],
        "exclusive_focus": bool(proj["exclusive_focus"]),
        "requests": reqs_list,
    }


def _project_has_confirmed_staffing(conn: sqlite3.Connection, project_id: str) -> bool:
    """Route to T2 when a delivery has confirmed allocations OR no incomplete draft remains.

    Prevents a confirmed pre-sales scoping/workshop from trapping an incomplete draft delivery
    inside T2 before intake completes!
    """
    rows = conn.execute(
        """
        SELECT sr.id, sr.kind, sr.status,
               SUM(CASE WHEN a.status = 'confirmed' THEN 1 ELSE 0 END) AS conf_cnt
        FROM staffing_requests sr
        LEFT JOIN allocations a ON a.request_id = sr.id
        WHERE sr.project_id = ? AND sr.status != 'cancelled'
        GROUP BY sr.id
        """,
        (project_id,),
    ).fetchall()
    if not rows:
        return False
    has_confirmed_delivery = any(
        r["kind"] == "delivery" and (int(r["conf_cnt"] or 0) > 0 or str(r["status"]) == "partial") for r in rows
    )
    if has_confirmed_delivery:
        return True
    has_incomplete_draft = any(r["status"] == "needs_info" for r in rows)
    has_any_confirmed = any(int(r["conf_cnt"] or 0) > 0 or str(r["status"]) == "partial" for r in rows)
    return has_any_confirmed and not has_incomplete_draft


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
            responder_ms = 0.0
            if ev.overall_status == "ready_for_replan":
                applied = apply_cutover_change(conn, project_id=project_id, evaluated=ev, reference_date=ref)
                fallback_parts = [
                    f"Change of plan applied ({ev.timing_regime}, cutover {ev.cutover_date})."
                ]
                if ev.upgrade_opportunity_check:
                    fallback_parts.append("Pre-kickoff upgrade scan triggered in Staffing Manager cockpit.")
                if ev.requires_handover_brief:
                    fallback_parts.append("Mid-flight replacement ready in cockpit (past work frozen).")
                fallback_text = " ".join(fallback_parts)
                reply_text, responder_ms = compose_natural_thread_reply(
                    latest_user_message=payload.message,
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
                    },
                    fallback_text=fallback_text,
                )
            elif ev.clarification_question:
                reply_text, responder_ms = compose_natural_thread_reply(
                    latest_user_message=payload.message,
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

            total_ms = round(trace.latency_ms + responder_ms, 1)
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
                "latency_ms": total_ms,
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
        if ev.overall_status == "cancelled" and project_id:
            now_iso = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
            from backend.domains.staffing.service import _r7_release_or_split_allocation

            # Apply R7 immutability to any confirmed allocations on mixed projects (zero confirmed leak on cancelled reqs!)
            conf_allocs = conn.execute(
                """
                SELECT a.* FROM allocations a
                JOIN staffing_requests sr ON sr.id = a.request_id
                WHERE sr.project_id = ? AND a.status = 'confirmed'
                """,
                (project_id,),
            ).fetchall()
            day_before = (ref - dt.timedelta(days=1)).isoformat()
            for ca in conf_allocs:
                _r7_release_or_split_allocation(
                    conn,
                    ca,
                    cutover_d=ref,
                    day_before=day_before,
                    now_iso=now_iso,
                    completed_ids=[],
                    released_ids=[],
                )
            conn.execute(
                "UPDATE projects SET commercial_stage = 'cancelled', updated_at = ? WHERE id = ?",
                (now_iso, project_id),
            )
            conn.execute(
                "UPDATE staffing_requests SET status = 'cancelled', updated_at = ? WHERE project_id = ? AND status != 'cancelled'",
                (now_iso, project_id),
            )
            conn.execute(
                """
                UPDATE staffing_plans SET al_approval_status = 'superseded'
                WHERE request_id IN (SELECT id FROM staffing_requests WHERE project_id = ?)
                  AND al_approval_status IN ('draft', 'sent_to_al', 'approved')
                """,
                (project_id,),
            )
            conn.execute(
                """
                UPDATE allocations SET status = 'cancelled', updated_at = ?
                WHERE request_id IN (SELECT id FROM staffing_requests WHERE project_id = ?)
                  AND status IN ('draft', 'proposed')
                """,
                (now_iso, project_id),
            )
            from backend.core.db import log_activity
            from backend.core.events import event_bus

            log_activity(
                conn,
                entity_type="project",
                entity_id=project_id,
                event_type="PROJECT_CANCELLED_IN_INTAKE",
                actor_role="account_lead",
                payload={"customer_name": ev.customer_name},
            )
            event_bus.publish("project_cancelled", {"project_id": project_id})
            persisted = {"project_id": project_id, "request_ids": [], "status": "cancelled"}
        elif "no_op_confirmation" in ev.policy_or_contradiction_flags and project_id:
            # Pure acknowledgement ("ok", "naon on peut y aller") with 0 mutations:
            # preserve existing request IDs and any PROPOSED plan/hold untouched!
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
                account_lead_name=payload.sender_name,
                project_id=project_id,
                thread_id=thread_id,
            )
            project_id = persisted["project_id"]

        responder_ms = 0.0
        if ev.overall_status == "no_action":
            reply_text = ev.assistant_reply or "I left your current request unchanged."
        elif "no_op_confirmation" in ev.policy_or_contradiction_flags and project_id:
            reply_text, responder_ms = compose_natural_thread_reply(
                latest_user_message=payload.message,
                recent_thread_messages=recent_for_llm,
                verified_state={
                    "mode": "confirmation_ack",
                    "customer_name": ev.customer_name,
                    "overall_status": ev.overall_status,
                },
                fallback_text="All set — leaving your staffing request as-is in the Staffing Manager cockpit!",
            )
        elif ev.overall_status == "cancelled":
            reply_text, responder_ms = compose_natural_thread_reply(
                latest_user_message=payload.message,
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
            reply_text, responder_ms = compose_natural_thread_reply(
                latest_user_message=payload.message,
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

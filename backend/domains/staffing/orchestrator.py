"""Shared Transactional Staffing Orchestrator for Web API & Slack Socket Mode (P1.3).

Single source of truth for:
- `BEGIN IMMEDIATE` write transactions on AL decisions, Specialist check-ins, Confirmations, and SM 1-click Propose
- Post-confirmation background T4 brief generation (consistent deduplication across Web & Slack)
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Any

from fastapi import BackgroundTasks

from backend.core.db import connect, db_session
from backend.core.llm import is_mistral_configured
from backend.domains.briefs.schemas import BriefLanguage
from backend.domains.briefs.service import generate_and_persist_project_briefs
from backend.domains.staffing.plan_b import (
    generate_staffing_plans,
    load_preview_request,
    plan_preview_token,
)
from backend.domains.staffing.plan_service import (
    confirm_plan,
    decide_plan_by_account_lead,
    propose_plan_for_request,
    respond_staff_checkin,
)

logger = logging.getLogger(__name__)

_FR_LANG_MARKERS = (
    "bonjour",
    "besoin",
    "salut",
    "mission",
    "semaine",
    "mois",
    "client",
    "sur site",
    "équipe",
    "é",
    "è",
    "ê",
    "à",
)


def detect_project_language(project_id: str) -> BriefLanguage:
    """Detect project conversation language (`fr` vs `en`) from recent user messages."""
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


def maybe_generate_briefs_bg(project_id: str | None) -> None:
    """Auto-generate cloisonned T4 briefs upon plan confirmation (never blocks confirmation)."""
    if not project_id or not is_mistral_configured() or os.getenv("PYTEST_CURRENT_TEST"):
        return
    try:
        lang = detect_project_language(project_id)
        generate_and_persist_project_briefs(project_id, output_language=lang)
    except Exception:
        logger.warning("Background T4 brief generation skipped/failed for %s", project_id, exc_info=True)


def schedule_project_briefs_generation(
    project_id: str | None,
    *,
    background_tasks: BackgroundTasks | None = None,
    async_thread: bool = False,
) -> None:
    """Dispatch T4 brief generation consistently for Web (`BackgroundTasks`) and Slack (`Thread` / dry-run)."""
    if not project_id:
        return
    if background_tasks is not None:
        background_tasks.add_task(maybe_generate_briefs_bg, project_id)
    elif async_thread:
        threading.Thread(
            target=maybe_generate_briefs_bg,
            args=(project_id,),
            daemon=True,
            name=f"t4-briefs-{project_id[:8]}",
        ).start()
    else:
        maybe_generate_briefs_bg(project_id)


def execute_al_plan_decision(
    *,
    plan_id: str,
    decision: str,
    reason: str | None = None,
    background_tasks: BackgroundTasks | None = None,
    async_briefs_thread: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Atomically apply AL approval/rejection under `BEGIN IMMEDIATE` and schedule T4 briefs on auto-confirm."""
    with db_session(immediate=True) as conn:
        meta_row = conn.execute(
            """
            SELECT sp.title, pr.customer_name, pr.id AS project_id
            FROM staffing_plans sp
            JOIN staffing_requests sr ON sr.id = sp.request_id
            JOIN projects pr ON pr.id = sr.project_id
            WHERE sp.id = ?
            """,
            (plan_id,),
        ).fetchone()
        meta = {
            "plan_title": str(meta_row["title"]) if meta_row else plan_id,
            "customer_name": str(meta_row["customer_name"]) if meta_row else "Projet",
            "project_id": str(meta_row["project_id"]) if meta_row else None,
        }
        res = decide_plan_by_account_lead(
            conn, plan_id=plan_id, decision=decision, reason=reason
        )

    if res.get("auto_confirmed"):
        conf = res.get("confirmation") or {}
        if not conf.get("already_confirmed"):
            schedule_project_briefs_generation(
                conf.get("project_id"),
                background_tasks=background_tasks,
                async_thread=async_briefs_thread,
            )
    return res, meta


def execute_staff_checkin(
    *,
    allocation_id: str,
    decision: str,
    feedback: str | None = None,
    background_tasks: BackgroundTasks | None = None,
    async_briefs_thread: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Atomically apply Specialist check-in under `BEGIN IMMEDIATE` and schedule T4 briefs on auto-confirm."""
    with db_session(immediate=True) as conn:
        res = respond_staff_checkin(
            conn, allocation_id=allocation_id, decision=decision, feedback=feedback
        )
        meta_row = conn.execute(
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
        meta = {
            "person_name": str(meta_row["full_name"]) if meta_row else "Spécialiste",
            "customer_name": str(meta_row["customer_name"]) if meta_row else "Projet",
        }

    if res.get("auto_confirmed"):
        conf = res.get("confirmation") or {}
        if not conf.get("already_confirmed"):
            schedule_project_briefs_generation(
                conf.get("project_id"),
                background_tasks=background_tasks,
                async_thread=async_briefs_thread,
            )
    return res, meta


def execute_confirm_plan(
    *,
    plan_id: str,
    force_staff_approval: bool = False,
    background_tasks: BackgroundTasks | None = None,
    async_briefs_thread: bool = False,
) -> dict[str, Any]:
    """Atomically confirm a plan under `BEGIN IMMEDIATE` and schedule T4 briefs when newly confirmed."""
    with db_session(immediate=True) as conn:
        res = confirm_plan(conn, plan_id=plan_id, force_staff_approval=force_staff_approval)
    if not res.get("already_confirmed"):
        schedule_project_briefs_generation(
            res.get("project_id"),
            background_tasks=background_tasks,
            async_thread=async_briefs_thread,
        )
    return res


def execute_sm_propose_top1(
    request_id: str, *, preview_token: str
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Revalidate the exact nominal team shown on the card under the proposal lock."""
    stale = {
        "error": "Cette proposition a changé ou a déjà été traitée. Vérifiez le plan dans le Cockpit SM.",
        "stale_preview": True,
    }
    with db_session(immediate=True) as conn:
        req_row = load_preview_request(conn, request_id)
        if req_row is None:
            return None, {"error": f"Demande introuvable : {request_id}", "not_found": True}
        if not preview_token or req_row["status"] != "ready":
            return None, stale
        plans = generate_staffing_plans(conn, request_id).get("plans") or []
        if not plans:
            return None, {
                "error": "Aucun plan disponible — ouvrir le Cockpit SM.",
                "no_plans": True,
                "project_id": str(req_row["project_id"]),
                "customer_name": str(req_row["customer_name"]),
            }
        top_plan = plans[0]
        if top_plan["strategy"] != "nominal" or plan_preview_token(req_row, top_plan) != preview_token:
            return None, stale
        prop = propose_plan_for_request(conn, request_id=request_id, plan_dict=top_plan)
        team_names = list(
            dict.fromkeys(
                str(s.get("person_name") or "")
                for s in (top_plan.get("slots") or [])
                if s.get("person_name")
            )
        )
        return prop, {
            "project_id": str(req_row["project_id"]),
            "customer_name": str(req_row["customer_name"]),
            "plan_title": str(top_plan.get("title") or prop["plan_id"]),
            "team_names": team_names,
        }

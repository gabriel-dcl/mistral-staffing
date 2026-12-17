"""Post-Commit EventBus -> Outbound Slack Block Kit Bridge.

Automatically mirrors domain lifecycle transitions into Slack in real time:
- `plan_proposed`            -> Specialist Check-in DM(s) with Accept/Decline Block Kit buttons
- `plan_ready_for_al`        -> R9-safe Account Lead Approval card with Approve/Reject buttons
- `plan_confirmed`           -> Confirmation recap in AL Slack thread
- `briefs_generated`         -> R9-safe Client Brief in AL thread + Mission/Handover Brief DM to staff
- `leadership_alert_created` -> Proactive alert card in `#leadership-staffing`
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from backend.core.config import get_settings
from backend.core.db import connect
from backend.core.threads_repository import find_project_slack_thread
from backend.domains.slack.blocks import (
    build_al_approval_blocks,
    build_client_brief_blocks,
    build_leadership_alert_blocks,
    build_plan_confirmed_blocks,
    build_sm_action_required_blocks,
    build_sm_ready_request_blocks,
    build_staff_brief_blocks,
    build_staff_checkin_blocks,
)
from backend.domains.slack.transport import SlackTransport, get_slack_transport
from backend.domains.staffing.plan_b import (
    generate_staffing_plans,
    load_preview_request,
    plan_preview_token,
)

logger = logging.getLogger(__name__)


class SlackEventBridge:
    """Post-commit listener translating EventBus events into Slack Block Kit cards.

    - In `live_socket_mode`, dispatches outbound Slack API calls on a bounded background
      ThreadPoolExecutor so network I/O NEVER blocks FastAPI request threads.
    - In `dry_run_simulator`, runs synchronously for deterministic tests and simulator UX.
    """

    def __init__(self, transport_provider: Any = get_slack_transport) -> None:
        self._get_transport = transport_provider
        self._notified_ready_reqs: set[str] = set()
        self._posted_brief_ids: set[str] = set()
        self._dedup_lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="slack-bridge")

    def reset_dedup(self) -> None:
        with self._dedup_lock:
            self._notified_ready_reqs.clear()
            self._posted_brief_ids.clear()

    def _resolve_sm_destination(self, tx: SlackTransport) -> tuple[str | None, bool]:
        """Return `(channel_id, needs_demo_prefix)` for Staffing Manager Ops notifications."""
        settings = get_settings()
        if settings.slack_sm_channel:
            return settings.slack_sm_channel, False
        if settings.slack_demo_mirror_channel:
            return settings.slack_demo_mirror_channel, True
        if tx.mode == "dry_run_simulator":
            return "#demo-staffing-ops", False
        return None, False

    def _resolve_al_destination(
        self,
        conn: Any,
        project_id: str,
        tx: SlackTransport,
    ) -> tuple[str | None, str | None]:
        """Return `(channel_id, thread_ts)` for AL notifications (never invents fake live channels)."""
        thread = find_project_slack_thread(conn, project_id)
        if thread:
            return thread["channel_id"], thread["thread_ts"]
        settings = get_settings()
        if settings.slack_requests_channel:
            return settings.slack_requests_channel, None
        if settings.slack_demo_mirror_channel:
            return settings.slack_demo_mirror_channel, None
        if tx.mode == "dry_run_simulator":
            return "#demo-staffing-requests", None
        return None, None

    def _resolve_specialist_destination(
        self,
        conn: Any = None,
        *,
        person_slack_id: str | None,
        person_name: str,
        project_id: str = "",
        tx: SlackTransport,
    ) -> tuple[str | None, str | None]:
        """Return `(channel_id, demo_target_label)` with strict R9 isolation.

        NEVER falls back to the Account Lead's project thread or `#staffing-requests` —
        private specialist check-ins and internal mission/handover briefs must stay strictly
        isolated from client-facing / AL channels.
        """
        _ = conn, project_id
        if person_slack_id:
            return person_slack_id, None
        settings = get_settings()
        if settings.slack_demo_mirror_channel:
            return settings.slack_demo_mirror_channel, person_name
        if tx.mode == "dry_run_simulator":
            return "#demo-specialist-dms", person_name
        logger.warning(
            "Skipping specialist Slack DM for %s: no person slack_user_id and SLACK_DEMO_MIRROR_CHANNEL not configured (R9 isolation enforced).",
            person_name,
        )
        return None, None

    def on_event(self, event_type: str, payload: dict[str, Any]) -> None:
        if event_type not in (
            "intake_updated",
            "plan_proposed",
            "plan_ready_for_al",
            "plan_confirmed",
            "staff_checkin_updated",
            "al_plan_decision",
            "change_of_plan_applied",
            "briefs_generated",
            "leadership_alert_created",
        ):
            return

        tx: SlackTransport = self._get_transport()
        app_url = get_settings().app_public_url
        if tx.mode == "live_socket_mode":
            self._executor.submit(self._dispatch_event, event_type, dict(payload), tx, app_url)
        else:
            self._dispatch_event(event_type, payload, tx, app_url)

    def _dispatch_event(
        self,
        event_type: str,
        payload: dict[str, Any],
        tx: SlackTransport,
        app_url: str,
    ) -> None:
        conn = connect()
        try:
            if event_type == "intake_updated":
                self._on_intake_updated(conn, payload, tx, app_url)
            elif event_type == "plan_proposed":
                self._on_plan_proposed(conn, payload, tx, app_url)
            elif event_type == "plan_ready_for_al":
                self._on_plan_ready_for_al(conn, payload, tx, app_url)
            elif event_type == "plan_confirmed":
                self._on_plan_confirmed(conn, payload, tx, app_url)
            elif event_type == "staff_checkin_updated":
                self._on_staff_checkin_updated(conn, payload, tx, app_url)
            elif event_type == "al_plan_decision":
                self._on_al_plan_decision(conn, payload, tx, app_url)
            elif event_type == "change_of_plan_applied":
                self._on_change_of_plan_applied(conn, payload, tx, app_url)
            elif event_type == "briefs_generated":
                self._on_briefs_generated(conn, payload, tx, app_url)
            elif event_type == "leadership_alert_created":
                self._on_leadership_alert_created(conn, payload, tx, app_url)
        except Exception:
            logger.exception("SlackEventBridge failed handling event=%s", event_type)
        finally:
            conn.close()

    def _on_intake_updated(
        self, conn: Any, payload: dict[str, Any], tx: SlackTransport, app_url: str
    ) -> None:
        dest_ch, demo_prefix = self._resolve_sm_destination(tx)
        if not dest_ch:
            return
        req_ids = [str(r) for r in (payload.get("request_ids") or []) if r]
        for rid in req_ids:
            with self._dedup_lock:
                if rid in self._notified_ready_reqs:
                    continue
            row = load_preview_request(conn, rid)
            if row is None or str(row["status"]) != "ready":
                continue
            with self._dedup_lock:
                if rid in self._notified_ready_reqs:
                    continue
                self._notified_ready_reqs.add(rid)
            top_plan: dict[str, Any] | None = None
            try:
                plans = generate_staffing_plans(conn, rid).get("plans") or []
                if plans:
                    top_plan = plans[0]
            except Exception:
                logger.debug("Top #1 match preview skipped for %s", rid, exc_info=True)
            blocks = build_sm_ready_request_blocks(
                request_id=rid,
                project_id=str(row["project_id"]),
                customer_name=str(row["customer_name"]),
                kind=str(row["kind"]),
                headcount_needed=int(row["headcount_needed"] or 1),
                fte_per_slot=float(row["fte_per_slot"] or 0.0),
                adhoc_hours=float(row["adhoc_hours"] or 0.0),
                start_date=row["start_date"],
                end_date=row["end_date"],
                region=row["region"],
                city=row["city"],
                work_mode=row["work_mode"],
                skills_summary=str(row["skills_summary"] or ""),
                top_plan=top_plan,
                preview_token=plan_preview_token(row, top_plan) if top_plan else None,
                app_url=app_url,
                demo_prefix=demo_prefix,
            )
            tx.post_message(
                channel=dest_ch,
                text=f"Demande prête à staffer pour {row['customer_name']} ({rid})",
                blocks=blocks,
                metadata={"kind": "sm_ready_request", "request_id": rid, "project_id": str(row["project_id"])},
            )

    def _on_staff_checkin_updated(
        self, conn: Any, payload: dict[str, Any], tx: SlackTransport, app_url: str
    ) -> None:
        if str(payload.get("decision") or "") != "declined_with_constraint":
            return
        dest_ch, demo_prefix = self._resolve_sm_destination(tx)
        if not dest_ch:
            return
        req_id = str(payload.get("request_id") or "")
        person_name = str(payload.get("person_name") or "Un spécialiste")
        customer_name = str(payload.get("customer_name") or "Projet")
        feedback = str(payload.get("feedback") or "").strip()
        row = conn.execute("SELECT project_id FROM staffing_requests WHERE id = ?", (req_id,)).fetchone() if req_id else None
        project_id = str(row["project_id"]) if row else ""
        reason_line = f"\n> _« {feedback} »_" if feedback else ""
        blocks = build_sm_action_required_blocks(
            event_kind="staff_declined",
            customer_name=customer_name,
            project_id=project_id,
            request_id=req_id or None,
            headline=f"❌ Refus spécialiste · {customer_name}",
            details=(
                f"*{person_name}* a décliné l'affectation sur *{customer_name}*.{reason_line}\n"
                "Le plan a été annulé et ce profil est exclu du prochain re-match."
            ),
            cta_label="🔗 Re-matcher dans le Cockpit SM",
            app_url=app_url,
            demo_prefix=demo_prefix,
        )
        tx.post_message(
            channel=dest_ch,
            text=f"Refus spécialiste : {person_name} sur {customer_name}",
            blocks=blocks,
            metadata={"kind": "sm_action_required", "event_kind": "staff_declined", "request_id": req_id},
        )

    def _on_al_plan_decision(
        self, conn: Any, payload: dict[str, Any], tx: SlackTransport, app_url: str
    ) -> None:
        if str(payload.get("decision") or "") != "rejected":
            return
        dest_ch, demo_prefix = self._resolve_sm_destination(tx)
        if not dest_ch:
            return
        plan_id = str(payload.get("plan_id") or "")
        row = conn.execute(
            """
            SELECT sp.title, sp.al_rejection_reason, sr.id AS request_id, sr.project_id, pr.customer_name
            FROM staffing_plans sp
            JOIN staffing_requests sr ON sr.id = sp.request_id
            JOIN projects pr ON pr.id = sr.project_id
            WHERE sp.id = ?
            """,
            (plan_id,),
        ).fetchone()
        if row is None:
            return
        why = str(row["al_rejection_reason"] or "").strip()
        why_line = f"\n> _« {why} »_" if why else ""
        blocks = build_sm_action_required_blocks(
            event_kind="al_rejected",
            customer_name=str(row["customer_name"]),
            project_id=str(row["project_id"]),
            request_id=str(row["request_id"]),
            headline=f"↩️ Plan refusé par l'AL · {row['customer_name']}",
            details=f"L'Account Lead a demandé une alternative au plan *{row['title']}*.{why_line}",
            cta_label="🔗 Choisir un autre plan dans le Cockpit SM",
            app_url=app_url,
            demo_prefix=demo_prefix,
        )
        tx.post_message(
            channel=dest_ch,
            text=f"Plan refusé par l'AL sur {row['customer_name']} ({row['title']})",
            blocks=blocks,
            metadata={"kind": "sm_action_required", "event_kind": "al_rejected", "request_id": str(row["request_id"])},
        )

    def _on_change_of_plan_applied(
        self, conn: Any, payload: dict[str, Any], tx: SlackTransport, app_url: str
    ) -> None:
        dest_ch, demo_prefix = self._resolve_sm_destination(tx)
        if not dest_ch:
            return
        project_id = str(payload.get("project_id") or "")
        if not project_id:
            return
        proj = conn.execute("SELECT customer_name FROM projects WHERE id = ?", (project_id,)).fetchone()
        customer_name = str(proj["customer_name"]) if proj else project_id
        req_row = conn.execute(
            """
            SELECT id, status FROM staffing_requests
            WHERE project_id = ? AND status IN ('ready', 'partial', 'proposed', 'confirmed')
            ORDER BY CASE status WHEN 'partial' THEN 0 WHEN 'ready' THEN 1 ELSE 2 END, updated_at DESC
            LIMIT 1
            """,
            (project_id,),
        ).fetchone()
        req_id = str(req_row["id"]) if req_row else None
        cut_date = str(payload.get("cutover_date") or "immédiat")
        regime = str(payload.get("timing_regime") or "pre_kickoff")
        partial = payload.get("status") == "partial"
        outcome = "partiellement appliqué" if partial else "appliqué"
        instruction = (
            "La hausse de charge est bloquée faute de capacité disponible (R5)."
            if partial else "Vérifie les créneaux libérés ou le re-match dans le Cockpit SM."
        )
        blocks = build_sm_action_required_blocks(
            event_kind="t2_cutover",
            customer_name=customer_name,
            project_id=project_id,
            request_id=req_id,
            headline=f"🔄 Change of Plan (T2) · {customer_name}",
            details=(
                f"Un changement de plan a été {outcome} sur *{customer_name}* (régime `{regime}`, cutover `{cut_date}`).\n"
                f"{instruction}"
            ),
            cta_label="🔗 Re-staffer dans le Cockpit SM",
            app_url=app_url,
            demo_prefix=demo_prefix,
        )
        tx.post_message(
            channel=dest_ch,
            text=f"Change of Plan (T2) {outcome} sur {customer_name} (cutover {cut_date})",
            blocks=blocks,
            metadata={"kind": "sm_action_required", "event_kind": "t2_cutover", "project_id": project_id, "request_id": req_id},
        )

    def _on_plan_proposed(
        self, conn: Any, payload: dict[str, Any], tx: SlackTransport, app_url: str
    ) -> None:
        plan_id = str(payload.get("plan_id") or "")
        if not plan_id:
            return
        plan = conn.execute(
            """
            SELECT sp.id, sp.title, sp.request_id, sr.project_id, sr.kind, sr.work_mode, sr.city, sr.region,
                   pr.customer_name, pr.title AS project_title
            FROM staffing_plans sp
            JOIN staffing_requests sr ON sr.id = sp.request_id
            JOIN projects pr ON pr.id = sr.project_id
            WHERE sp.id = ?
            """,
            (plan_id,),
        ).fetchone()
        if plan is None:
            return
        allocs = conn.execute(
            """
            SELECT a.id, a.start_date, a.end_date, a.allocated_fte, a.adhoc_hours, a.role_in_slot,
                   p.full_name, p.slack_user_id
            FROM allocations a
            JOIN people p ON p.id = a.person_id
            WHERE a.plan_id = ? AND a.status = 'proposed'
            ORDER BY a.slot_index ASC, a.start_date ASC
            """,
            (plan_id,),
        ).fetchall()
        for a in allocs:
            dest_ch, demo_label = self._resolve_specialist_destination(
                conn,
                person_slack_id=a["slack_user_id"],
                person_name=str(a["full_name"]),
                project_id=str(plan["project_id"]),
                tx=tx,
            )
            if not dest_ch:
                continue
            blocks = build_staff_checkin_blocks(
                allocation_id=str(a["id"]),
                person_name=str(a["full_name"]),
                customer_name=str(plan["customer_name"]),
                project_title=str(plan["project_title"]),
                kind=str(plan["kind"]),
                work_mode=plan["work_mode"],
                city=plan["city"],
                region=plan["region"],
                start_date=str(a["start_date"]),
                end_date=str(a["end_date"]),
                allocated_fte=float(a["allocated_fte"] or 0.0),
                adhoc_hours=float(a["adhoc_hours"] or 0.0),
                role_in_slot=str(a["role_in_slot"] or "primary"),
                plan_title=str(plan["title"]),
                app_url=app_url,
                demo_target_label=demo_label,
            )
            tx.post_message(
                channel=dest_ch,
                text=f"Check-in staffing pour {a['full_name']} sur {plan['customer_name']} ({a['start_date']} -> {a['end_date']})",
                blocks=blocks,
                metadata={
                    "kind": "staff_checkin",
                    "allocation_id": str(a["id"]),
                    "plan_id": plan_id,
                    "person_name": str(a["full_name"]),
                },
            )

    def _on_plan_ready_for_al(
        self, conn: Any, payload: dict[str, Any], tx: SlackTransport, app_url: str
    ) -> None:
        plan_id = str(payload.get("plan_id") or "")
        project_id = str(payload.get("project_id") or "")
        if not plan_id:
            return
        plan = conn.execute(
            """
            SELECT sp.id, sp.title, sp.strategy, sr.project_id, sr.kind, sr.work_mode, pr.customer_name
            FROM staffing_plans sp
            JOIN staffing_requests sr ON sr.id = sp.request_id
            JOIN projects pr ON pr.id = sr.project_id
            WHERE sp.id = ?
            """,
            (plan_id,),
        ).fetchone()
        if plan is None:
            return
        pid = project_id or str(plan["project_id"])
        dest_ch, thread_ts = self._resolve_al_destination(conn, pid, tx)
        if not dest_ch:
            return
        slots = [
            dict(r)
            for r in conn.execute(
                """
                SELECT p.full_name, a.role_in_slot, a.start_date, a.end_date, a.allocated_fte, a.adhoc_hours
                FROM allocations a JOIN people p ON p.id = a.person_id
                WHERE a.plan_id = ? AND a.status = 'proposed'
                ORDER BY a.slot_index ASC, a.start_date ASC
                """,
                (plan_id,),
            ).fetchall()
        ]
        blocks = build_al_approval_blocks(
            plan_id=plan_id,
            plan_title=str(plan["title"]),
            strategy=str(plan["strategy"]),
            customer_name=str(plan["customer_name"]),
            kind=str(plan["kind"]),
            work_mode=plan["work_mode"],
            slots=slots,
            app_url=app_url,
        )
        tx.post_message(
            channel=dest_ch,
            thread_ts=thread_ts,
            text=f"Équipe disponible pour {plan['customer_name']} — plan {plan['title']} prêt à valider.",
            blocks=blocks,
            metadata={"kind": "al_approval", "plan_id": plan_id, "project_id": pid},
        )

    def _on_plan_confirmed(
        self, conn: Any, payload: dict[str, Any], tx: SlackTransport, app_url: str
    ) -> None:
        plan_id = str(payload.get("plan_id") or "")
        project_id = str(payload.get("project_id") or "")
        if not plan_id:
            return
        plan = conn.execute(
            """
            SELECT sp.id, sp.title, sr.id AS request_id, sr.project_id, sr.kind, sr.work_mode, pr.customer_name
            FROM staffing_plans sp
            JOIN staffing_requests sr ON sr.id = sp.request_id
            JOIN projects pr ON pr.id = sr.project_id
            WHERE sp.id = ?
            """,
            (plan_id,),
        ).fetchone()
        if plan is None:
            return
        pid = project_id or str(plan["project_id"])
        dest_ch, thread_ts = self._resolve_al_destination(conn, pid, tx)
        if not dest_ch:
            return
        slots = [
            dict(r)
            for r in conn.execute(
                """
                SELECT p.full_name, a.start_date, a.end_date, a.allocated_fte, a.adhoc_hours
                FROM allocations a JOIN people p ON p.id = a.person_id
                WHERE a.plan_id = ? AND a.status = 'confirmed'
                ORDER BY a.slot_index ASC, a.start_date ASC
                """,
                (plan_id,),
            ).fetchall()
        ]
        blocks = build_plan_confirmed_blocks(
            customer_name=str(plan["customer_name"]),
            plan_title=str(plan["title"]),
            kind=str(plan["kind"]),
            work_mode=plan["work_mode"],
            slots=slots,
            request_id=str(plan["request_id"]),
            app_url=app_url,
        )
        tx.post_message(
            channel=dest_ch,
            thread_ts=thread_ts,
            text=f"Staffing confirmé pour {plan['customer_name']} — {plan['title']}",
            blocks=blocks,
            metadata={"kind": "plan_confirmed", "plan_id": plan_id, "project_id": pid},
        )

    def _on_briefs_generated(
        self, conn: Any, payload: dict[str, Any], tx: SlackTransport, app_url: str
    ) -> None:
        project_id = str(payload.get("project_id") or "")
        if not project_id:
            return
        proj = conn.execute("SELECT customer_name FROM projects WHERE id = ?", (project_id,)).fetchone()
        if proj is None:
            return
        customer_name = str(proj["customer_name"])
        briefs = conn.execute(
            """
            SELECT b.id, b.recipient_role, b.content_md, p.full_name, p.slack_user_id
            FROM briefs b
            LEFT JOIN people p ON p.id = b.recipient_person_id
            WHERE b.project_id = ?
            ORDER BY b.created_at ASC
            """,
            (project_id,),
        ).fetchall()
        include_internal = bool(payload.get("include_internal", True))
        al_ch, al_ts = self._resolve_al_destination(conn, project_id, tx)
        for b in briefs:
            role = str(b["recipient_role"])
            if not include_internal and role != "client_external":
                continue
            bid = str(b["id"])
            with self._dedup_lock:
                if bid in self._posted_brief_ids:
                    continue
                self._posted_brief_ids.add(bid)
            if role == "client_external" and al_ch:
                blocks = build_client_brief_blocks(
                    customer_name=customer_name,
                    content_md=str(b["content_md"]),
                    project_id=project_id,
                    app_url=app_url,
                )
                tx.post_message(
                    channel=al_ch,
                    thread_ts=al_ts,
                    text=f"Client Brief prêt pour {customer_name}",
                    blocks=blocks,
                    metadata={"kind": "client_brief", "brief_id": str(b["id"]), "project_id": project_id},
                )
            elif role in ("staff_mission", "staff_handover"):
                p_name = str(b["full_name"] or "Spécialiste")
                sp_ch, demo_label = self._resolve_specialist_destination(
                    conn,
                    person_slack_id=b["slack_user_id"],
                    person_name=p_name,
                    project_id=project_id,
                    tx=tx,
                )
                if sp_ch:
                    blocks = build_staff_brief_blocks(
                        person_name=p_name,
                        customer_name=customer_name,
                        recipient_role=role,
                        content_md=str(b["content_md"]),
                        app_url=app_url,
                        demo_target_label=demo_label,
                    )
                    tx.post_message(
                        channel=sp_ch,
                        text=f"Brief {role} pour {p_name} ({customer_name})",
                        blocks=blocks,
                        metadata={"kind": role, "brief_id": str(b["id"]), "person_name": p_name},
                    )

    def _on_leadership_alert_created(
        self, conn: Any, payload: dict[str, Any], tx: SlackTransport, app_url: str
    ) -> None:
        alert_id = str(payload.get("alert_id") or "")
        if not alert_id:
            return
        row = conn.execute(
            "SELECT id, alert_type, severity, region, summary_md FROM leadership_alerts WHERE id = ?",
            (alert_id,),
        ).fetchone()
        if row is None:
            return
        settings = get_settings()
        dest_ch = settings.slack_leadership_channel or (
            "#demo-leadership-staffing" if tx.mode == "dry_run_simulator" else ""
        )
        if not dest_ch:
            return
        blocks = build_leadership_alert_blocks(
            alert_id=str(row["id"]),
            alert_type=str(row["alert_type"]),
            severity=str(row["severity"]),
            region=row["region"],
            summary_md=str(row["summary_md"]),
            app_url=app_url,
        )
        tx.post_message(
            channel=dest_ch,
            text=f"Alerte Staffing ({row['alert_type']}) : {row['summary_md']}",
            blocks=blocks,
            metadata={"kind": "leadership_alert", "alert_id": alert_id},
        )


slack_bridge = SlackEventBridge()

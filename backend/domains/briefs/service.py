"""Briefs Domain Service — Cloisonned Project Brief Orchestration & RFC 5545 .ics Export.

Decouples SQLite transactions from synchronous Mistral LLM calls:
1. Short read session gathers non-cancelled project requests & active allocations.
2. Mistral `BriefAgent` runs outside any open DB transaction (zero lock contention).
3. Short write session persists generated briefs, logs activity, and emits post-commit SSE.
Rejected/failed briefs are returned transparently in `skipped_or_rejected` instead of being silently dropped.
"""

from __future__ import annotations

import logging
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from backend.core.db import db_session, log_activity
from backend.core.events import event_bus
from backend.core.exceptions import DomainValidationError, NotFoundError
from backend.domains.briefs.agent import BriefAgent, BriefRunTrace
from backend.domains.briefs.ics import build_ics_event
from backend.domains.briefs.sanitizer import scan_external_brief_for_leaks
from backend.domains.briefs.schemas import BriefLanguage

logger = logging.getLogger(__name__)


def _record_skipped_trace(
    skipped: list[dict[str, Any]],
    *,
    brief_type: str,
    recipient_name: str | None,
    trace: BriefRunTrace,
) -> None:
    notice = (
        trace.evaluated.refusal_or_notice
        if trace.evaluated and trace.evaluated.refusal_or_notice
        else trace.error or "Brief was not generated."
    )
    skipped.append(
        {
            "brief_type": brief_type,
            "recipient_name": recipient_name,
            "status": trace.evaluated.status if trace.evaluated else "error",
            "policy_flags": trace.evaluated.policy_flags if trace.evaluated else [],
            "notice": notice,
        }
    )


def generate_and_persist_project_briefs(
    project_id: str,
    *,
    output_language: BriefLanguage = "en",
    free_text_notes: str = "",
    agent: BriefAgent | None = None,
    include_internal: bool = True,
) -> dict[str, Any]:
    """Generate and persist cloisonned briefs for a project.

    Enforces R9 Staff-First isolation:
    - Excludes unaccepted internal SM `draft` plans from ALL brief contexts before LLM invocation.
    - When `include_internal=False` (Account Lead client-draft trigger), generates ONLY `client_external`
      without creating/overwriting internal `staff_mission`/`staff_handover` briefs or triggering staff Slack DMs.
    """
    brief_agent = agent or BriefAgent()

    # Step 1: Short read-only DB session to snapshot project, requests & active allocations
    with db_session() as conn:
        proj_row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if proj_row is None:
            raise NotFoundError(f"Project not found: {project_id}")

        req_rows = conn.execute(
            "SELECT * FROM staffing_requests WHERE project_id = ? AND status != 'cancelled' ORDER BY created_at ASC",
            (project_id,),
        ).fetchall()
        alloc_rows = conn.execute(
            """
            SELECT a.*, p.full_name, p.role_title, sr.kind, sr.region, sr.work_mode, sr.city, sr.skills_summary
            FROM allocations a
            JOIN people p ON p.id = a.person_id
            JOIN staffing_requests sr ON sr.id = a.request_id
            LEFT JOIN staffing_plans sp ON sp.id = a.plan_id
            WHERE sr.project_id = ?
              AND sr.status != 'cancelled'
              AND (
                  a.status = 'confirmed'
                  OR (
                      a.status = 'proposed'
                      AND (sp.id IS NULL OR sp.al_approval_status IN ('sent_to_al', 'approved', 'bypassed_by_sm'))
                  )
              )
            ORDER BY CASE sr.kind WHEN 'delivery' THEN 0 WHEN 'scoping' THEN 1 ELSE 2 END,
                     a.slot_index ASC, a.start_date ASC
            """,
            (project_id,),
        ).fetchall()
        historical_outgoing_rows = conn.execute(
            """
            SELECT a.*, p.full_name, p.role_title, sr.kind
            FROM allocations a
            JOIN people p ON p.id = a.person_id
            JOIN staffing_requests sr ON sr.id = a.request_id
            WHERE sr.project_id = ? AND sr.status != 'cancelled'
              AND a.status = 'completed' AND a.role_in_slot != 'senior_advisor'
            ORDER BY a.end_date DESC, a.rowid DESC
            """,
            (project_id,),
        ).fetchall()
        if not alloc_rows or not req_rows:
            raise DomainValidationError("No proposed or confirmed allocations exist yet for this project.")

        proj = dict(proj_row)
        reqs = [dict(r) for r in req_rows]
        allocs = [dict(a) for a in alloc_rows]
        historical_outgoing = [dict(a) for a in historical_outgoing_rows]
        other_customers = [
            str(r["customer_name"])
            for r in conn.execute(
                "SELECT DISTINCT customer_name FROM projects WHERE id != ? AND customer_name IS NOT NULL",
                (project_id,),
            ).fetchall()
            if str(r["customer_name"]).strip().lower() != str(proj["customer_name"]).strip().lower()
        ]

    # Step 2: Run Mistral BriefAgent OUTSIDE any SQLite transaction!
    main_req = next((r for r in reqs if r["kind"] == "delivery"), reqs[0])
    all_skills = list(
        dict.fromkeys(
            s.strip()
            for r in reqs
            for s in str(r["skills_summary"] or "").split(",")
            if s.strip()
        )
    )
    skills = all_skills or [s.strip() for s in str(main_req["skills_summary"] or "").split(",") if s.strip()]
    client_ctx = {
        "customer_name": proj["customer_name"],
        "project_title": proj["title"],
        "kind": main_req["kind"],
        "start_date": main_req["start_date"],
        "end_date": main_req["end_date"],
        "region": main_req["region"],
        "work_mode": main_req["work_mode"],
        "city": main_req["city"],
        "skills": skills,
        "roles": [
            {
                "kind": r["kind"],
                "headcount": r["headcount_needed"],
                "fte_per_slot": float(r["fte_per_slot"]),
                "adhoc_hours": float(r["adhoc_hours"] or 0.0),
                "start_date": r["start_date"],
                "end_date": r["end_date"],
                "city": r["city"],
                "work_mode": r["work_mode"],
                "skills": r["skills_summary"],
            }
            for r in reqs
        ],
        "allocations": [
            {
                "person_name": a["full_name"],
                "role": a["role_title"],
                "kind": a["kind"],
                "start_date": a["start_date"],
                "end_date": a["end_date"],
                "allocated_fte": float(a["allocated_fte"]),
                "adhoc_hours": float(a["adhoc_hours"] or 0.0),
                "status": str(a["status"]).upper(),
                "is_handover": bool(a["is_handover_overlap"]),
            }
            for a in allocs
        ],
        "free_text_notes": free_text_notes,
    }

    pending_inserts: list[tuple[str, str, str | None, str | None, str, str, str]] = []
    created: list[dict[str, Any]] = []
    skipped_or_rejected: list[dict[str, Any]] = []

    # Prepare all brief generation jobs upfront, then run concurrently in a bounded thread pool!
    # (Cuts multi-brief wall latency from ~55s sequential to ~14s parallel.)
    jobs: list[dict[str, Any]] = [
        {
            "brief_type": "client_external",
            "context": client_ctx,
            "request_id": main_req["id"],
            "recipient_person_id": None,
            "recipient_name": None,
            "visibility": "external_safe",
        }
    ]

    # 2b & 2c. Internal Staff Mission & Handover Briefs ONLY when `include_internal=True` (never triggered by AL draft!)
    if include_internal:
        seen_person_reqs: set[tuple[str, str]] = set()
        for a in allocs:
            pid = str(a["person_id"])
            rid_a = str(a["request_id"])
            if (pid, rid_a) in seen_person_reqs:
                continue
            seen_person_reqs.add((pid, rid_a))
            teammates = [str(x["full_name"]) for x in allocs if str(x["person_id"]) != pid]
            alloc_skills = [s.strip() for s in str(a["skills_summary"] or "").split(",") if s.strip()] or skills
            m_ctx = {
                "recipient_name": a["full_name"],
                "customer_name": proj["customer_name"],
                "project_title": proj["title"],
                "kind": a["kind"],
                "start_date": a["start_date"],
                "end_date": a["end_date"],
                "allocated_fte": float(a["allocated_fte"]),
                "adhoc_hours": float(a["adhoc_hours"] or 0.0),
                "region": a["region"],
                "work_mode": a["work_mode"],
                "city": a["city"],
                "exclusive_focus": bool(proj["exclusive_focus"]),
                "skills": alloc_skills,
                "teammates": list(dict.fromkeys(teammates)),
                "free_text_notes": free_text_notes,
            }
            jobs.append(
                {
                    "brief_type": "staff_mission",
                    "context": m_ctx,
                    "request_id": a["request_id"],
                    "recipient_person_id": pid,
                    "recipient_name": str(a["full_name"]),
                    "visibility": "internal_only",
                }
            )

        # 2c. Handover Briefs for Plan B1 relays AND Variant 1E mid-flight replacements (all relayed slots!)
        handover_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        seen_ho_keys: set[tuple[str, int, str]] = set()
        for inc in allocs:
            if inc["role_in_slot"] != "relay_incoming":
                continue
            ho_key = (str(inc["request_id"]), int(inc["slot_index"]), str(inc["person_id"]))
            if ho_key in seen_ho_keys:
                continue
            out_match = next(
                (
                    o
                    for o in allocs
                    if o["role_in_slot"] == "relay_outgoing"
                    and o["plan_id"] == inc["plan_id"]
                    and o["start_date"] <= inc["start_date"]
                    and o["request_id"] == inc["request_id"]
                    and o["slot_index"] == inc["slot_index"]
                    and str(o["person_id"]) != str(inc["person_id"])
                ),
                None,
            )
            if out_match is None:
                out_match = next(
                    (
                        o
                        for o in historical_outgoing
                        if o["request_id"] == inc["request_id"]
                        and o["slot_index"] == inc["slot_index"]
                        and o["start_date"] <= inc["start_date"]
                        and (not inc["cutover_from_allocation_id"] or o["id"] == inc["cutover_from_allocation_id"])
                        and str(o["person_id"]) != str(inc["person_id"])
                    ),
                    None,
                )
            if out_match is not None:
                seen_ho_keys.add(ho_key)
                handover_pairs.append((out_match, inc))

        for outgoing, incoming in handover_pairs:
            continuing = [
                str(a["full_name"])
                for a in allocs
                if str(a["person_id"]) not in (str(outgoing["person_id"]), str(incoming["person_id"]))
            ]
            overlap_start = max(incoming["start_date"], outgoing["start_date"])
            overlap_end = min(incoming["end_date"], outgoing["end_date"])
            overlap_txt = (
                f"{overlap_start} to {overlap_end}"
                if overlap_start <= overlap_end
                else f"Cutover on {incoming['start_date']} (handover from {outgoing['full_name']})"
            )
            ho_ctx = {
                "customer_name": proj["customer_name"],
                "project_title": proj["title"],
                "outgoing_person": outgoing["full_name"],
                "outgoing_dates": f"{outgoing['start_date']} to {outgoing['end_date']}",
                "incoming_person": incoming["full_name"],
                "incoming_dates": f"{incoming['start_date']} to {incoming['end_date']}",
                "overlap_window": overlap_txt,
                "continuing_teammates": continuing,
                "skills": skills,
                "free_text_notes": free_text_notes or "Transfer code repository, feature pipelines, and stakeholder notes during handover.",
            }
            jobs.append(
                {
                    "brief_type": "staff_handover",
                    "context": ho_ctx,
                    "request_id": incoming["request_id"],
                    "recipient_person_id": incoming["person_id"],
                    "recipient_name": f"{outgoing['full_name']} -> {incoming['full_name']}",
                    "visibility": "internal_only",
                }
            )

    def _run_job(j: dict[str, Any]) -> Any:
        return brief_agent.run(
            brief_type=j["brief_type"],
            context=j["context"],
            output_language=output_language,
            other_customer_names=other_customers if j["brief_type"] == "client_external" else None,
        )

    if len(jobs) > 1:
        with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as pool:
            traces = list(pool.map(_run_job, jobs))
    else:
        traces = [_run_job(j) for j in jobs]

    for j, tr in zip(jobs, traces, strict=True):
        btype = str(j["brief_type"])
        if tr.schema_valid and tr.evaluated and tr.evaluated.body:
            content = (
                f"**Subject:** {tr.evaluated.subject}\n\n{tr.evaluated.body}"
                if btype == "client_external" and tr.evaluated.subject
                else tr.evaluated.body
            )
            # Layer-3 deterministic post-LLM DLP check on external client briefs!
            if btype == "client_external":
                dlp_hits = scan_external_brief_for_leaks(content, other_customer_names=other_customers)
                if dlp_hits:
                    logger.warning("R9 DLP blocked client_external brief on %s: %s", project_id, dlp_hits)
                    skipped_or_rejected.append(
                        {
                            "brief_type": btype,
                            "recipient_name": None,
                            "status": "dlp_blocked",
                            "policy_flags": dlp_hits,
                            "notice": f"Blocked by deterministic R9 DLP scanner: {', '.join(dlp_hits)}",
                        }
                    )
                    continue
            bid = f"BRF-{uuid.uuid4().hex[:6].upper()}"
            pending_inserts.append(
                (bid, project_id, j["request_id"], j["recipient_person_id"], btype, j["visibility"], content)
            )
            item: dict[str, Any] = {
                "id": bid,
                "recipient_role": btype,
                "content_md": content,
                "model": tr.model,
                "latency_ms": round(tr.latency_ms, 1),
            }
            if j["visibility"] == "external_safe":
                item["audience_visibility"] = "external_safe"
            if j["recipient_name"]:
                item["recipient_name"] = j["recipient_name"]
            created.append(item)
        else:
            _record_skipped_trace(
                skipped_or_rejected, brief_type=btype, recipient_name=j["recipient_name"], trace=tr
            )

    # Step 3: Short transactional write session — supersede stale briefs including departed specialists!
    active_mission_pids = {
        str(row_vals[3])
        for row_vals in pending_inserts
        if row_vals[4] == "staff_mission" and row_vals[3] is not None
    }
    with db_session() as conn:
        if active_mission_pids:
            placeholders = ",".join("?" for _ in active_mission_pids)
            conn.execute(
                f"DELETE FROM briefs WHERE project_id = ? AND recipient_role = 'staff_mission' AND recipient_person_id NOT IN ({placeholders})",
                (project_id, *active_mission_pids),
            )
        for row_vals in pending_inserts:
            _, p_id, r_id, rec_pid, rec_role, _, _ = row_vals
            if rec_pid is None:
                conn.execute(
                    "DELETE FROM briefs WHERE project_id = ? AND recipient_role = ? AND recipient_person_id IS NULL",
                    (p_id, rec_role),
                )
            else:
                conn.execute(
                    "DELETE FROM briefs WHERE project_id = ? AND request_id = ? AND recipient_role = ? AND recipient_person_id = ?",
                    (p_id, r_id, rec_role, rec_pid),
                )
            conn.execute(
                """
                INSERT INTO briefs (id, project_id, request_id, recipient_person_id, recipient_role, audience_visibility, content_md)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                row_vals,
            )
        log_activity(
            conn,
            entity_type="project",
            entity_id=project_id,
            event_type="BRIEFS_GENERATED",
            actor_role="mistral_ai",
            payload={"count": len(created), "skipped_count": len(skipped_or_rejected)},
        )
        event_bus.publish(
            "briefs_generated",
            {"project_id": project_id, "count": len(created), "include_internal": include_internal},
        )

    return {
        "project_id": project_id,
        "briefs": created,
        "skipped_or_rejected": skipped_or_rejected,
    }


def list_briefs_for_project(
    conn: sqlite3.Connection,
    project_id: str,
    *,
    include_internal: bool = True,
) -> dict[str, Any]:
    vis_clause = "" if include_internal else "AND b.audience_visibility = 'external_safe'"
    rows = conn.execute(
        f"""
        SELECT b.*, p.full_name AS recipient_name
        FROM briefs b LEFT JOIN people p ON p.id = b.recipient_person_id
        WHERE b.project_id = ? {vis_clause}
        ORDER BY b.created_at DESC
        """,
        (project_id,),
    ).fetchall()
    return {"project_id": project_id, "briefs": [dict(r) for r in rows]}


def build_allocation_ics_payload(conn: sqlite3.Connection, allocation_id: str) -> str:
    row = conn.execute(
        """
        SELECT a.*, p.full_name, sr.kind, sr.work_mode, sr.city, sr.region,
               sr.workshop_datetime_utc, sr.skills_summary, pr.customer_name, pr.title
        FROM allocations a
        JOIN people p ON p.id = a.person_id
        JOIN staffing_requests sr ON sr.id = a.request_id
        JOIN projects pr ON pr.id = sr.project_id
        WHERE a.id = ?
        """,
        (allocation_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"Allocation not found: {allocation_id}")

    start_iso = row["workshop_datetime_utc"] or row["start_date"]
    end_iso = None if row["workshop_datetime_utc"] else row["end_date"]
    loc = row["city"] or ("Remote" if row["work_mode"] == "remote_ok" else row["region"] or "Remote")
    fte_val = float(row["allocated_fte"] or 0.0)
    hrs_val = float(row["adhoc_hours"] or 1.0)
    load_lbl = (
        f"Workshop {int(hrs_val) if hrs_val.is_integer() else hrs_val:g}h ad-hoc"
        if str(row["kind"]) == "workshop" and fte_val <= 0.0
        else f"{round(fte_val * 100)}% FTE"
    )
    return build_ics_event(
        uid=allocation_id,
        title=f"{row['customer_name']} — {row['title']} ({row['kind']})",
        description=f"Assigned: {row['full_name']} | {load_lbl} | Skills: {row['skills_summary']}",
        start_iso=str(start_iso),
        end_iso=str(end_iso) if end_iso else None,
        duration_hours=hrs_val,
        location=str(loc),
    )

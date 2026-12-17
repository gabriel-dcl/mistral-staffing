"""Atomic T2 Change-of-Plan Action Handlers & R7 Lineage Primitives.

Each T2 action type is implemented as a small, focused handler dispatched by
`ACTION_HANDLERS` inside `cutover_service.apply_cutover_change()`.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from backend.core.db import ensure_skill_id, log_activity
from backend.core.exceptions import ConflictError
from backend.core.taxonomy import CANONICAL_JOBS_BY_SLUG, CANONICAL_SKILL_SLUGS
from backend.domains.staffing.coverage import (
    derive_request_status_from_coverage,
    evaluate_request_coverage,
    required_slot_indices,
    sync_project_contract_bounds,
)
from backend.domains.staffing.cutover.absence import absence_windows, record_full_absence
from backend.domains.staffing.cutover.schemas import (
    EvaluatedChangeAction,
    EvaluatedChangeOfPlanResult,
)
from backend.domains.staffing.matcher import match_candidates_for_request
from backend.domains.staffing.plan_b import generate_staffing_plans
from backend.domains.staffing.plans.lifecycle_helpers import (
    close_open_alerts_for_request,
    restore_request_status_after_proposal_cleared,
    supersede_competing_soft_holds_for_confirmed,
    supersede_request_active_plans,
)
from backend.domains.talent.capacity import compute_person_window_availability, parse_date

_VALID_TIME_OFF_REASONS = frozenset({"pto", "sick", "training", "unavailable"})


def _action_cutover(ctx: CutoverContext, act: EvaluatedChangeAction) -> tuple[dt.date, str]:
    """Resolve per-action cutover date (falls back to batch cutover_d when omitted)."""
    cut_d = parse_date(act.cutover_date) if act.cutover_date else ctx.cutover_d
    return cut_d, (cut_d - dt.timedelta(days=1)).isoformat()


def _resync_project_contract_bounds(conn: sqlite3.Connection, project_id: str, now_iso: str) -> None:
    """Keep projects.contract_start_date / contract_end_date strictly scoped to customer_contract requests (P0.1)."""
    sync_project_contract_bounds(conn, project_id, now_iso)


@dataclass
class CutoverContext:
    """Shared execution context for a single `apply_cutover_change()` batch."""

    conn: sqlite3.Connection
    project_id: str
    evaluated: EvaluatedChangeOfPlanResult
    reference_date: dt.date
    cutover_d: dt.date
    day_before: str
    now_iso: str
    completed_ids: list[str] = field(default_factory=list)
    released_ids: list[str] = field(default_factory=list)
    replan_options: dict[str, Any] = field(default_factory=dict)


def normalize_time_off_reason(raw: str | None) -> str:
    """Map free-text or enum unavailability reason safely into schema.sql's CHECK constraint."""
    if not raw:
        return "unavailable"
    low = raw.strip().lower()
    if low in _VALID_TIME_OFF_REASONS:
        return low
    if any(k in low for k in ("pto", "vacation", "holiday", "congé", "conge", "leave")):
        return "pto"
    if any(k in low for k in ("sick", "medical", "ill", "malad", "hospital")):
        return "sick"
    if any(k in low for k in ("train", "formation", "certif")):
        return "training"
    return "unavailable"


def insert_cutover_lineage_allocation(
    conn: sqlite3.Connection,
    alloc: sqlite3.Row,
    *,
    start_date: str,
    end_date: str,
    status: str,
    allocated_fte: float | None = None,
) -> str:
    """Insert a lineage-linked split allocation (`cutover_from_allocation_id = alloc['id']`)."""
    new_id = f"ALLOC-{uuid.uuid4().hex[:6].upper()}"
    conn.execute(
        """
        INSERT INTO allocations (
            id, request_id, plan_id, slot_index, person_id, start_date, end_date,
            allocated_fte, adhoc_hours, role_in_slot, status, staff_approval_status,
            cutover_from_allocation_id, is_handover_overlap, staff_feedback
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            new_id,
            alloc["request_id"],
            alloc["plan_id"],
            alloc["slot_index"],
            alloc["person_id"],
            start_date,
            end_date,
            allocated_fte if allocated_fte is not None else alloc["allocated_fte"],
            alloc["adhoc_hours"],
            alloc["role_in_slot"],
            status,
            alloc["staff_approval_status"],
            alloc["id"],
            alloc["is_handover_overlap"],
            alloc["staff_feedback"],
        ),
    )
    return new_id


def find_replacement_candidates_for_window(
    conn: sqlite3.Connection,
    request_id: str,
    *,
    start_date: dt.date,
    end_date: dt.date,
    work_mode: str,
    exclude_person_ids: set[str],
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Unified replacement candidate search over `[start_date, end_date]` (cross-region only if remote_ok)."""
    local_repl = match_candidates_for_request(
        conn, request_id, override_start_date=start_date, override_end_date=end_date, allow_cross_region=False
    )
    xr_repl = (
        match_candidates_for_request(
            conn, request_id, override_start_date=start_date, override_end_date=end_date, allow_cross_region=True
        )
        if work_mode == "remote_ok"
        else []
    )
    seen: set[str] = set()
    candidates: list[dict[str, Any]] = []
    for cand in local_repl + xr_repl:
        if cand.person_id in exclude_person_ids or cand.person_id in seen:
            continue
        if cand.availability_status not in ("full", "adhoc_eligible"):
            continue
        seen.add(cand.person_id)
        candidates.append(cand.to_dict())
        if len(candidates) >= limit:
            break
    return candidates


def r7_release_or_split_allocation(
    conn: sqlite3.Connection,
    alloc: sqlite3.Row,
    *,
    cutover_d: dt.date,
    day_before: str,
    now_iso: str,
    completed_ids: list[str],
    released_ids: list[str],
    release_through: dt.date | None = None,
) -> None:
    """Apply R7 immutability: pre-cutover -> 'released'; mid-flight -> freeze past 'completed' + lineage 'released'."""
    a_s, a_e = parse_date(alloc["start_date"]), parse_date(alloc["end_date"])
    if release_through is not None and release_through < a_e:
        # A concurrent engagement may continue beyond the reported absence.
        insert_cutover_lineage_allocation(
            conn, alloc, start_date=(release_through + dt.timedelta(days=1)).isoformat(),
            end_date=a_e.isoformat(), status="confirmed",
        )
        a_e = release_through
    if alloc["status"] == "proposed" or a_s >= cutover_d:
        conn.execute(
            "UPDATE allocations SET status = 'released', end_date = ?, updated_at = ? WHERE id = ?",
            (a_e.isoformat(), now_iso, alloc["id"]),
        )
        released_ids.append(str(alloc["id"]))
    elif a_e >= cutover_d:
        conn.execute(
            "UPDATE allocations SET end_date = ?, status = 'completed', updated_at = ? WHERE id = ?",
            (day_before, now_iso, alloc["id"]),
        )
        completed_ids.append(str(alloc["id"]))
        rel_id = insert_cutover_lineage_allocation(
            conn, alloc, start_date=cutover_d.isoformat(), end_date=a_e.isoformat(), status="released"
        )
        released_ids.append(rel_id)
    else:
        conn.execute(
            "UPDATE allocations SET status = 'completed', updated_at = ? WHERE id = ?",
            (now_iso, alloc["id"]),
        )
        completed_ids.append(str(alloc["id"]))


def _apply_cancel_action(ctx: CutoverContext, act: EvaluatedChangeAction) -> None:
    conn = ctx.conn
    if act.action_type == "cancel_project":
        conn.execute(
            "UPDATE projects SET commercial_stage = 'cancelled', updated_at = ? WHERE id = ?",
            (ctx.now_iso, ctx.project_id),
        )
        req_rows = conn.execute(
            "SELECT id FROM staffing_requests WHERE project_id = ?", (ctx.project_id,)
        ).fetchall()
    elif act.target_req_id:
        req_rows = conn.execute(
            "SELECT id FROM staffing_requests WHERE id = ? AND project_id = ?",
            (act.target_req_id, ctx.project_id),
        ).fetchall()
    else:
        req_rows = []

    cut_d, day_before = _action_cutover(ctx, act)
    for rr in req_rows:
        rid = str(rr["id"])
        allocs = conn.execute(
            "SELECT * FROM allocations WHERE request_id = ? AND status IN ('confirmed', 'proposed')",
            (rid,),
        ).fetchall()
        for a in allocs:
            r7_release_or_split_allocation(
                conn,
                a,
                cutover_d=cut_d,
                day_before=day_before,
                now_iso=ctx.now_iso,
                completed_ids=ctx.completed_ids,
                released_ids=ctx.released_ids,
            )
        supersede_request_active_plans(conn, rid, ctx.now_iso)
        conn.execute(
            "UPDATE staffing_requests SET status = 'cancelled', updated_at = ? WHERE id = ?",
            (ctx.now_iso, rid),
        )
        close_open_alerts_for_request(conn, rid, "Request cancelled via change of plan")
    _resync_project_contract_bounds(conn, ctx.project_id, ctx.now_iso)


def _apply_replace_specialist(ctx: CutoverContext, act: EvaluatedChangeAction) -> None:
    if not act.target_person_name:
        return
    conn = ctx.conn
    cut_d, _ = _action_cutover(ctx, act)
    targets = conn.execute(
        """
        SELECT a.*, sr.project_id FROM allocations a
        JOIN people p ON p.id = a.person_id
        JOIN staffing_requests sr ON sr.id = a.request_id
        WHERE sr.project_id = ? AND (? IS NULL OR a.request_id = ?)
          AND LOWER(p.full_name) = LOWER(?) AND (? IS NULL OR a.person_id = ?)
          AND a.status IN ('confirmed', 'proposed') AND a.end_date >= ?
        """,
        (ctx.project_id, act.target_req_id, act.target_req_id, act.target_person_name,
         act.target_person_id, act.target_person_id, cut_d.isoformat()),
    ).fetchall()
    if not targets:
        raise ConflictError("No current or future allocation matches this replacement.")
    if len({a["person_id"] for a in targets}) != 1:
        raise ConflictError("Multiple specialists match this name. Select a specific specialist.")
    person_id = str(targets[0]["person_id"])
    affected: dict[str, str] = {}
    for start, end in absence_windows(targets, cut_d):
        if act.mark_specialist_unavailable:
            record_full_absence(conn, person_id, start, end, normalize_time_off_reason(act.reason_summary))
            rows = conn.execute(
                """
                SELECT a.*, sr.project_id FROM allocations a
                JOIN staffing_requests sr ON sr.id = a.request_id
                WHERE a.person_id = ? AND a.status IN ('confirmed', 'draft', 'proposed')
                  AND a.start_date <= ? AND a.end_date >= ? AND sr.status != 'cancelled'
                """,
                (person_id, end.isoformat(), start.isoformat()),
            ).fetchall()
        else:
            rows = [a for a in targets if a["start_date"] <= end.isoformat() and a["end_date"] >= start.isoformat()]

        for a in rows:
            rid = str(a["request_id"])
            affected[rid] = str(a["project_id"])
            local = affected[rid] == ctx.project_id
            if a["status"] != "confirmed":
                if local:
                    ctx.released_ids.append(str(a["id"]))
                continue
            r7_release_or_split_allocation(
                conn, a, cutover_d=start, day_before=(start - dt.timedelta(days=1)).isoformat(),
                now_iso=ctx.now_iso, release_through=end,
                completed_ids=ctx.completed_ids if local else [],
                released_ids=ctx.released_ids if local else [],
            )

    # Recompute after all splits. In particular a relay may already cover the
    # whole window, or another client may retain a confirmed tail after PTO.
    for rid, project_id in affected.items():
        supersede_request_active_plans(conn, rid, ctx.now_iso)
        status = derive_request_status_from_coverage(conn, rid)
        conn.execute(
            "UPDATE staffing_requests SET status = ?, updated_at = ? WHERE id = ?",
            (status, ctx.now_iso, rid),
        )
        if project_id != ctx.project_id:
            # Keep the second client's identifiers and medical details out of
            # the triggering conversation, including its allocation ID lists.
            log_activity(
                conn, entity_type="request", entity_id=rid, event_type="SPECIALIST_UNAVAILABLE",
                actor_role="system", payload={"status": status, "person_id": person_id},
            )
            continue
        if status == "ready":
            ctx.replan_options[rid] = generate_staffing_plans(conn, rid)
        elif status == "partial":
            # Use canonical gap bounds (including a simultaneous extension).
            ctx.replan_options[rid] = {"status": "partial", "plans": []}


def _apply_date_change(ctx: CutoverContext, act: EvaluatedChangeAction) -> None:
    if not act.target_req_id:
        return
    conn = ctx.conn
    req_row = conn.execute(
        "SELECT status, start_date, end_date, kind, work_mode, exclusive_focus FROM staffing_requests WHERE id = ?",
        (act.target_req_id,),
    ).fetchone()
    was_proposed = bool(req_row and str(req_row["status"]) == "proposed")
    old_start_iso = str(req_row["start_date"]) if req_row and req_row["start_date"] else None
    old_end_iso = str(req_row["end_date"]) if req_row and req_row["end_date"] else None
    is_midflight_started = bool(
        not was_proposed and old_start_iso and ctx.reference_date >= parse_date(old_start_iso)
    )

    effective_new_start = act.new_start_date
    if (
        act.action_type == "shift_dates"
        and is_midflight_started
        and effective_new_start
        and old_start_iso
        and parse_date(effective_new_start) > parse_date(old_start_iso)
    ):
        # R7 past immutability (P0.5): once work has started, do not erase the past by pushing start_date forward!
        effective_new_start = old_start_iso

    effective_new_end = act.new_end_date
    if act.action_type == "shorten_end_date" and act.new_end_date:
        eff_end_d = max(parse_date(act.new_end_date), ctx.reference_date - dt.timedelta(days=1))
        effective_new_end = eff_end_d.isoformat()

    if effective_new_start:
        conn.execute(
            "UPDATE staffing_requests SET start_date = ?, updated_at = ? WHERE id = ?",
            (effective_new_start, ctx.now_iso, act.target_req_id),
        )
    if effective_new_end:
        conn.execute(
            "UPDATE staffing_requests SET end_date = ?, updated_at = ? WHERE id = ?",
            (effective_new_end, ctx.now_iso, act.target_req_id),
        )

    is_trim = bool(
        effective_new_end
        and (
            act.action_type == "shorten_end_date"
            or (old_end_iso and parse_date(effective_new_end) < parse_date(old_end_iso))
        )
    )
    is_tail_extension = bool(
        not was_proposed
        and effective_new_end
        and old_end_iso
        and parse_date(effective_new_end) > parse_date(old_end_iso)
        and (act.action_type == "extend_end_date" or (act.action_type == "shift_dates" and is_midflight_started))
    )

    if was_proposed:
        supersede_request_active_plans(conn, act.target_req_id, ctx.now_iso)
        restore_request_status_after_proposal_cleared(conn, act.target_req_id, ctx.now_iso)
    elif is_trim and effective_new_end:
        eff_new_end_d = parse_date(effective_new_end)
        next_day_iso = (eff_new_end_d + dt.timedelta(days=1)).isoformat()
        allocs_trim = conn.execute(
            "SELECT * FROM allocations WHERE request_id = ? AND status = 'confirmed'",
            (act.target_req_id,),
        ).fetchall()
        for a in allocs_trim:
            a_s, a_e = parse_date(a["start_date"]), parse_date(a["end_date"])
            if a_e <= eff_new_end_d:
                continue
            if a_s > eff_new_end_d:
                conn.execute(
                    "UPDATE allocations SET status = 'released', updated_at = ? WHERE id = ?",
                    (ctx.now_iso, a["id"]),
                )
                ctx.released_ids.append(str(a["id"]))
            else:
                new_status = "completed" if eff_new_end_d < ctx.reference_date else "confirmed"
                conn.execute(
                    "UPDATE allocations SET end_date = ?, status = ?, updated_at = ? WHERE id = ?",
                    (effective_new_end, new_status, ctx.now_iso, a["id"]),
                )
                if new_status == "completed":
                    ctx.completed_ids.append(str(a["id"]))
                rel_id = insert_cutover_lineage_allocation(
                    conn, a, start_date=next_day_iso, end_date=str(a["end_date"]), status="released"
                )
                ctx.released_ids.append(rel_id)
        if req_row and str(req_row["status"]) in ("confirmed", "partial"):
            next_st = derive_request_status_from_coverage(conn, act.target_req_id)
            conn.execute(
                "UPDATE staffing_requests SET status = ?, updated_at = ? WHERE id = ?",
                (next_st, ctx.now_iso, act.target_req_id),
            )
    elif is_tail_extension and effective_new_end and old_end_iso:
        new_end_d = parse_date(effective_new_end)
        old_end_d = parse_date(old_end_iso)
        if new_end_d > old_end_d:
            # Extend continuing confirmed allocations seamlessly when capacity allows (R5)
            # Skipping consultants explicitly being replaced in this same compound T2 batch.
            replaced_names = {
                str(other.target_person_name).lower()
                for other in ctx.evaluated.actions
                if other.action_type == "replace_specialist" and other.target_person_name
            }
            ext_allocs = conn.execute(
                """
                SELECT a.*, p.full_name AS person_name
                FROM allocations a JOIN people p ON p.id = a.person_id
                WHERE a.request_id = ? AND a.status = 'confirmed' AND a.end_date = ?
                """,
                (act.target_req_id, old_end_iso),
            ).fetchall()
            tail_start = old_end_d + dt.timedelta(days=1)
            proj_row = conn.execute(
                "SELECT customer_name, exclusive_focus FROM projects WHERE id = ?", (ctx.project_id,)
            ).fetchone()
            winner_cust = str(proj_row["customer_name"]) if proj_row else ctx.project_id
            winner_ex = bool((req_row and req_row["exclusive_focus"]) or (proj_row and proj_row["exclusive_focus"]))
            for a in ext_allocs:
                if str(a["person_name"]).lower() in replaced_names:
                    continue
                fte_a = float(a["allocated_fte"] or 0.0)
                av = compute_person_window_availability(
                    conn, str(a["person_id"]), tail_start, new_end_d, exclude_request_id=act.target_req_id
                )
                same_req_overlap = conn.execute(
                    """
                    SELECT COALESCE(SUM(allocated_fte), 0.0) AS fte_sum
                    FROM allocations
                    WHERE request_id = ? AND person_id = ? AND id != ?
                      AND status IN ('confirmed', 'completed')
                      AND start_date <= ? AND end_date >= ?
                    """,
                    (act.target_req_id, a["person_id"], a["id"], effective_new_end, tail_start.isoformat()),
                ).fetchone()
                avail_after_same_req = av.min_free_fte - float(same_req_overlap["fte_sum"] or 0.0)
                if avail_after_same_req + 1e-6 >= fte_a:
                    conn.execute(
                        "UPDATE allocations SET end_date = ?, updated_at = ? WHERE id = ?",
                        (effective_new_end, ctx.now_iso, a["id"]),
                    )
                    if fte_a > 0.0 or winner_ex:
                        supersede_competing_soft_holds_for_confirmed(
                            conn,
                            winner_req_id=act.target_req_id,
                            winner_customer=winner_cust,
                            winner_exclusive=winner_ex,
                            person_id=str(a["person_id"]),
                            start_date=tail_start.isoformat(),
                            end_date=effective_new_end,
                            now_iso=ctx.now_iso,
                        )
            # Re-derive request status from unified coverage: if any specialist could NOT extend,
            # transition cleanly to `partial` so the uncovered tail is immediately surfaced (P0.5)!
            if req_row and str(req_row["status"]) in ("confirmed", "partial"):
                next_st = derive_request_status_from_coverage(conn, act.target_req_id)
                conn.execute(
                    "UPDATE staffing_requests SET status = ?, updated_at = ? WHERE id = ?",
                    (next_st, ctx.now_iso, act.target_req_id),
                )

    _resync_project_contract_bounds(conn, ctx.project_id, ctx.now_iso)
    ctx.replan_options[act.target_req_id] = generate_staffing_plans(
        conn, act.target_req_id, is_upgrade_rescan=ctx.evaluated.upgrade_opportunity_check
    )


def _apply_change_contract_value(ctx: CutoverContext, act: EvaluatedChangeAction) -> None:
    if act.new_contract_value_usd is None:
        return
    ctx.conn.execute(
        "UPDATE projects SET contract_value_usd = ?, updated_at = ? WHERE id = ?",
        (act.new_contract_value_usd, ctx.now_iso, ctx.project_id),
    )


def _reduce_slots(
    ctx: CutoverContext,
    act: EvaluatedChangeAction,
    slots: list[int],
    new_hc: int,
) -> list[int]:
    """Retire the named slot first, then the last slots, without renumbering survivors."""
    cut_d, day_before = _action_cutover(ctx, act)
    allocs = ctx.conn.execute(
        """
        SELECT a.*, p.full_name FROM allocations a JOIN people p ON p.id = a.person_id
        WHERE a.request_id = ? AND a.status IN ('confirmed', 'proposed')
        """,
        (act.target_req_id,),
    ).fetchall()
    if act.target_person_name:
        named = {
            int(a["slot_index"])
            for a in allocs
            if a["full_name"].casefold() == act.target_person_name.casefold()
            and a["role_in_slot"] != "senior_advisor"
            and a["end_date"] >= cut_d.isoformat()
            and a["slot_index"] in slots
        }
        if len(named) != 1:
            raise ConflictError(
                f"Cannot identify one active slot for {act.target_person_name} on {act.target_req_id}."
            )
        slots = [idx for idx in slots if idx not in named]

    kept = slots[:new_hc]
    # A retired slot may also have an incoming relay. Freeze every segment at the same boundary.
    for a in allocs:
        if a["slot_index"] not in kept:
            r7_release_or_split_allocation(
                ctx.conn,
                a,
                cutover_d=cut_d,
                day_before=day_before,
                now_iso=ctx.now_iso,
                completed_ids=ctx.completed_ids,
                released_ids=ctx.released_ids,
            )
    return kept


def _apply_change_headcount(ctx: CutoverContext, act: EvaluatedChangeAction) -> None:
    if not act.target_req_id or act.new_headcount is None:
        return
    conn = ctx.conn
    rid = act.target_req_id
    new_hc = int(act.new_headcount)
    req = conn.execute(
        "SELECT status, headcount_needed, start_date, search_expansion_json FROM staffing_requests WHERE id = ?",
        (rid,),
    ).fetchone()
    if req is None:
        return
    slots = required_slot_indices(req)
    old_hc = len(slots)
    cov = evaluate_request_coverage(conn, rid)
    if cov.active_confirmed_allocations == 0 and not cov.has_completed_history:
        if req["status"] == "proposed":
            supersede_request_active_plans(conn, rid, ctx.now_iso)
        conn.execute(
            "UPDATE staffing_requests SET headcount_needed = ?, status = ?, updated_at = ? WHERE id = ?",
            (new_hc, "ready" if req["status"] == "proposed" else req["status"], ctx.now_iso, rid),
        )
        ctx.replan_options[rid] = generate_staffing_plans(conn, rid)
        return

    exp = json.loads(req["search_expansion_json"] or "{}")
    if new_hc > old_hc:
        cut_d, _ = _action_cutover(ctx, act)
        req_start = parse_date(req["start_date"]) if req["start_date"] else cut_d
        eff_iso = max(req_start, cut_d).isoformat()
        exp["partial_cutover_effective_date"] = eff_iso
        slot_starts = exp.setdefault("slot_effective_starts", {})
        first_new = max(slots) + 1
        for idx in range(first_new, first_new + new_hc - old_hc):
            slots.append(idx)
            slot_starts[str(idx)] = eff_iso
    elif new_hc < old_hc:
        slots = _reduce_slots(ctx, act, slots, new_hc)

    if slots == list(range(1, new_hc + 1)):
        exp.pop("active_slot_indices", None)
    else:
        exp["active_slot_indices"] = slots
    conn.execute(
        "UPDATE staffing_requests SET headcount_needed = ?, search_expansion_json = ?, updated_at = ? WHERE id = ?",
        (new_hc, json.dumps(exp, ensure_ascii=False), ctx.now_iso, rid),
    )
    next_st = derive_request_status_from_coverage(conn, rid)
    conn.execute("UPDATE staffing_requests SET status = ? WHERE id = ?", (next_st, rid))
    if new_hc > old_hc:
        ctx.replan_options[rid] = generate_staffing_plans(conn, rid)


def _apply_change_fte(ctx: CutoverContext, act: EvaluatedChangeAction) -> Literal["capacity"] | None:
    if not act.target_req_id or act.new_fte is None:
        return
    conn = ctx.conn
    new_fte_val = float(act.new_fte)
    req_meta = conn.execute(
        "SELECT headcount_needed, status, exclusive_focus FROM staffing_requests WHERE id = ?",
        (act.target_req_id,),
    ).fetchone()
    proj_meta = conn.execute(
        "SELECT customer_name, exclusive_focus FROM projects WHERE id = ?", (ctx.project_id,)
    ).fetchone()
    winner_cust = str(proj_meta["customer_name"]) if proj_meta else ctx.project_id
    winner_ex = bool((req_meta and req_meta["exclusive_focus"]) or (proj_meta and proj_meta["exclusive_focus"]))

    fte_cut, fte_day_before = _action_cutover(ctx, act)
    if act.target_person_name:
        target_allocs = conn.execute(
            """
            SELECT a.* FROM allocations a
            JOIN people p ON p.id = a.person_id
            WHERE a.request_id = ? AND LOWER(p.full_name) = LOWER(?) AND a.status IN ('confirmed', 'proposed')
            """,
            (act.target_req_id, act.target_person_name),
        ).fetchall()
    else:
        target_allocs = conn.execute(
            "SELECT * FROM allocations WHERE request_id = ? AND status IN ('confirmed', 'proposed')",
            (act.target_req_id,),
        ).fetchall()

    r5_fte_blocked: list[str] = []
    any_updated = False
    proposed_superseded = bool(req_meta and str(req_meta["status"]) == "proposed")
    if proposed_superseded:
        target_allocs = [a for a in target_allocs if str(a["status"]) == "confirmed"]

    # Validate the entire FTE action before splitting a single slot or clearing
    # any approvals. All slots share the same request-level target.
    for a in target_allocs:
        a_s, a_e = parse_date(a["start_date"]), parse_date(a["end_date"])
        if a_e < fte_cut:
            continue
        old_fte = float(a["allocated_fte"] or 0.0)
        is_raise = a["status"] == "confirmed" and new_fte_val > old_fte
        if is_raise:
            eff_win_s = max(a_s, fte_cut)
            av = compute_person_window_availability(
                conn, str(a["person_id"]), eff_win_s, a_e, exclude_request_id=act.target_req_id
            )
            # Every concurrent confirmed slot for this person is part of
            # the same action. Check their projected FTE, not the old values.
            same_req_overlap = conn.execute(
                """
                SELECT COALESCE(SUM(CASE WHEN status = 'confirmed' THEN ? ELSE allocated_fte END), 0.0) AS fte_sum
                FROM allocations
                WHERE request_id = ? AND person_id = ? AND id != ?
                  AND status IN ('confirmed', 'completed')
                  AND start_date <= ? AND end_date >= ?
                """,
                (new_fte_val, act.target_req_id, a["person_id"], a["id"], a_e.isoformat(), eff_win_s.isoformat()),
            ).fetchone()
            avail_after_same_req = av.min_free_fte - float(same_req_overlap["fte_sum"] or 0.0)
            if avail_after_same_req + 1e-6 < new_fte_val:
                r5_fte_blocked.append(str(a["id"]))
    if r5_fte_blocked:
        ctx.replan_options.setdefault(act.target_req_id, {})["fte_raise_blocked_r5"] = r5_fte_blocked
        return "capacity"

    if proposed_superseded:
        supersede_request_active_plans(conn, act.target_req_id, ctx.now_iso)
        restore_request_status_after_proposal_cleared(conn, act.target_req_id, ctx.now_iso)

    for a in target_allocs:
        a_s, a_e = parse_date(a["start_date"]), parse_date(a["end_date"])
        if a_e < fte_cut:
            continue
        is_raise = a["status"] == "confirmed" and new_fte_val > float(a["allocated_fte"] or 0.0)
        if a_s >= fte_cut:
            conn.execute(
                "UPDATE allocations SET allocated_fte = ?, updated_at = ? WHERE id = ?",
                (new_fte_val, ctx.now_iso, a["id"]),
            )
            any_updated = True
        elif a_s < fte_cut <= a_e:
            conn.execute(
                "UPDATE allocations SET end_date = ?, status = 'completed', updated_at = ? WHERE id = ?",
                (fte_day_before, ctx.now_iso, a["id"]),
            )
            ctx.completed_ids.append(str(a["id"]))
            insert_cutover_lineage_allocation(
                conn,
                a,
                start_date=fte_cut.isoformat(),
                end_date=str(a["end_date"]),
                status="confirmed",
                allocated_fte=new_fte_val,
            )
            any_updated = True
        if is_raise:
            supersede_competing_soft_holds_for_confirmed(
                conn,
                winner_req_id=act.target_req_id,
                winner_customer=winner_cust,
                winner_exclusive=winner_ex,
                person_id=str(a["person_id"]),
                start_date=max(a_s, fte_cut).isoformat(),
                end_date=a_e.isoformat(),
                now_iso=ctx.now_iso,
            )

    if (
        (any_updated or not target_allocs or proposed_superseded)
        and (not act.target_person_name or (req_meta and int(req_meta["headcount_needed"] or 1) <= 1))
    ):
        conn.execute(
            "UPDATE staffing_requests SET fte_per_slot = ?, updated_at = ? WHERE id = ?",
            (new_fte_val, ctx.now_iso, act.target_req_id),
        )

    if proposed_superseded:
        ctx.replan_options[act.target_req_id] = generate_staffing_plans(conn, act.target_req_id)
    return None


def _apply_skill_mutations(
    conn: sqlite3.Connection,
    request_id: str,
    act: EvaluatedChangeAction,
    now_iso: str,
) -> bool:
    """Apply replace/remove/add skill & job-role mutations cleanly. Returns True if skills changed."""
    has_replace_job = bool(act.replaced_job_slug and act.replaced_job_slug in CANONICAL_JOBS_BY_SLUG)
    has_replace_skills = bool(act.replaced_skills)
    has_remove = bool(act.removed_skills)
    has_add = bool(act.added_skills)
    if not (has_replace_job or has_replace_skills or has_remove or has_add):
        return False

    cur_row = conn.execute(
        "SELECT skills_summary, search_expansion_json FROM staffing_requests WHERE id = ?",
        (request_id,),
    ).fetchone()
    exp = json.loads((cur_row["search_expansion_json"] if cur_row else None) or "{}")

    if has_replace_job or has_replace_skills:
        # Full role/skill pivot: wipe old skills & job expansion cleanly!
        conn.execute("DELETE FROM request_skills WHERE request_id = ?", (request_id,))
        explicit_prim: list[str] = []
        emerging_list: list[str] = []
        weighted: dict[str, float] = {}
        expanded_jobs: list[str] = []

        if has_replace_job and act.replaced_job_slug:
            job = CANONICAL_JOBS_BY_SLUG[act.replaced_job_slug]
            expanded_jobs.append(job.slug)
            for sk_slug, w in job.skills:
                sk_id = ensure_skill_id(conn, sk_slug)
                conn.execute(
                    "INSERT OR IGNORE INTO request_skills (request_id, skill_id, requirement_type, weight) VALUES (?, ?, 'must_have', ?)",
                    (request_id, sk_id, float(w)),
                )
                if sk_slug not in explicit_prim:
                    explicit_prim.append(sk_slug)
                weighted[sk_slug] = max(weighted.get(sk_slug, 0.0), float(w))

        for raw_sk in list(act.replaced_skills) + list(act.added_skills):
            sk = raw_sk.strip().lower().replace("-", "_").replace(" ", "_")
            if not sk:
                continue
            if sk in CANONICAL_SKILL_SLUGS:
                sk_id = ensure_skill_id(conn, sk)
                conn.execute(
                    "INSERT OR IGNORE INTO request_skills (request_id, skill_id, requirement_type, weight) VALUES (?, ?, 'must_have', 1.5)",
                    (request_id, sk_id),
                )
                if sk not in explicit_prim:
                    explicit_prim.append(sk)
                weighted[sk] = max(weighted.get(sk, 0.0), 1.5)
            elif sk not in emerging_list:
                emerging_list.append(sk)

        exp["explicit_primary_skills"] = explicit_prim
        exp["emerging_skills"] = emerging_list
        exp["weighted_skills"] = weighted
        exp["expanded_from_jobs"] = expanded_jobs
        merged_sk = ", ".join(dict.fromkeys(explicit_prim + emerging_list))
    else:
        explicit_prim = list(exp.get("explicit_primary_skills", []))
        emerging_list = list(exp.get("emerging_skills", []))
        weighted = dict(exp.get("weighted_skills", {}))
        summary_list = [
            s.strip()
            for s in str((cur_row["skills_summary"] if cur_row else "") or "").split(",")
            if s.strip()
        ]

        for raw_rem in act.removed_skills:
            rem = raw_rem.strip().lower().replace("-", "_").replace(" ", "_")
            if not rem:
                continue
            conn.execute(
                """
                DELETE FROM request_skills
                WHERE request_id = ? AND skill_id IN (SELECT id FROM skills WHERE slug = ?)
                """,
                (request_id, rem),
            )
            explicit_prim = [s for s in explicit_prim if s != rem]
            emerging_list = [s for s in emerging_list if s != rem]
            weighted.pop(rem, None)
            summary_list = [s for s in summary_list if s.lower() != rem]
            exp["expanded_from_jobs"] = []

        for raw_sk in act.added_skills:
            sk = raw_sk.strip().lower().replace("-", "_").replace(" ", "_")
            if not sk:
                continue
            if sk in CANONICAL_SKILL_SLUGS:
                sk_id = ensure_skill_id(conn, sk)
                conn.execute(
                    "INSERT OR IGNORE INTO request_skills (request_id, skill_id, requirement_type, weight) VALUES (?, ?, 'must_have', 1.5)",
                    (request_id, sk_id),
                )
                if sk not in explicit_prim:
                    explicit_prim.append(sk)
                weighted[sk] = max(weighted.get(sk, 0.0), 1.5)
            elif sk not in emerging_list:
                emerging_list.append(sk)
            if sk not in summary_list:
                summary_list.append(sk)

        exp["explicit_primary_skills"] = explicit_prim
        exp["emerging_skills"] = emerging_list
        exp["weighted_skills"] = weighted
        merged_sk = ", ".join(dict.fromkeys(summary_list))

    conn.execute(
        "UPDATE staffing_requests SET skills_summary = ?, search_expansion_json = ?, updated_at = ? WHERE id = ?",
        (merged_sk, json.dumps(exp, ensure_ascii=False), now_iso, request_id),
    )
    return True


def _apply_change_skills(ctx: CutoverContext, act: EvaluatedChangeAction) -> None:
    if not act.target_req_id:
        return
    conn = ctx.conn
    cur_row = conn.execute(
        "SELECT status FROM staffing_requests WHERE id = ?", (act.target_req_id,)
    ).fetchone()
    changed = _apply_skill_mutations(conn, act.target_req_id, act, ctx.now_iso)
    if not changed:
        return
    if cur_row and str(cur_row["status"]) == "proposed":
        supersede_request_active_plans(conn, act.target_req_id, ctx.now_iso)
        restore_request_status_after_proposal_cleared(conn, act.target_req_id, ctx.now_iso)
    elif cur_row and str(cur_row["status"]) in ("confirmed", "partial") and (act.replaced_job_slug or act.replaced_skills):
        # Full role/skill pivot on a confirmed/partial request -> R7 release/split & derive real status ('ready' pre-kickoff vs 'partial' mid-flight)!
        cut_d, day_before = _action_cutover(ctx, act)
        allocs = conn.execute(
            "SELECT * FROM allocations WHERE request_id = ? AND status IN ('confirmed', 'proposed')",
            (act.target_req_id,),
        ).fetchall()
        for a in allocs:
            r7_release_or_split_allocation(
                conn,
                a,
                cutover_d=cut_d,
                day_before=day_before,
                now_iso=ctx.now_iso,
                completed_ids=ctx.completed_ids,
                released_ids=ctx.released_ids,
            )
        supersede_request_active_plans(conn, act.target_req_id, ctx.now_iso)
        new_status = derive_request_status_from_coverage(conn, act.target_req_id)
        conn.execute(
            "UPDATE staffing_requests SET status = ?, updated_at = ? WHERE id = ?",
            (new_status, ctx.now_iso, act.target_req_id),
        )
    ctx.replan_options[act.target_req_id] = generate_staffing_plans(conn, act.target_req_id)


def _apply_convert_request_kind(ctx: CutoverContext, act: EvaluatedChangeAction) -> None:
    if not act.target_req_id or not act.new_kind:
        return
    conn = ctx.conn
    cut_d, day_before = _action_cutover(ctx, act)
    old_allocs = conn.execute(
        "SELECT * FROM allocations WHERE request_id = ? AND status IN ('confirmed', 'proposed')",
        (act.target_req_id,),
    ).fetchall()
    for a in old_allocs:
        r7_release_or_split_allocation(
            conn,
            a,
            cutover_d=cut_d,
            day_before=day_before,
            now_iso=ctx.now_iso,
            completed_ids=ctx.completed_ids,
            released_ids=ctx.released_ids,
        )
    supersede_request_active_plans(conn, act.target_req_id, ctx.now_iso)

    new_start = act.new_start_date or (act.new_workshop_datetime_iso[:10] if act.new_workshop_datetime_iso else None)
    new_end = act.new_end_date or new_start
    new_ws = act.new_workshop_datetime_iso if act.new_kind == "workshop" else None
    new_fte_v = float(act.new_fte) if act.new_fte is not None else (0.0 if act.new_kind == "workshop" else 1.0)
    new_hrs = float(act.new_adhoc_hours) if act.new_adhoc_hours is not None else (1.0 if act.new_kind == "workshop" else 0.0)
    new_scope = act.new_commercial_scope or ("pre_sales" if act.new_kind in ("workshop", "scoping") else "customer_contract")

    # The request ID persists across conversions. Freeze both directions (paid
    # work to pre-sales and vice versa), only once per completed segment.
    conn.execute(
        """
        UPDATE allocations
        SET (completed_commercial_scope, completed_contract_start, completed_contract_end) = (
            SELECT sr.commercial_scope, pr.contract_start_date, pr.contract_end_date
            FROM staffing_requests sr JOIN projects pr ON pr.id = sr.project_id
            WHERE sr.id = allocations.request_id
        )
        WHERE request_id = ? AND status = 'completed' AND completed_commercial_scope IS NULL
        """,
        (act.target_req_id,),
    )

    conn.execute(
        """
        UPDATE staffing_requests
        SET kind = ?, commercial_scope = ?, fte_per_slot = ?, adhoc_hours = ?,
            headcount_needed = COALESCE(?, headcount_needed),
            start_date = COALESCE(?, start_date), end_date = COALESCE(?, end_date),
            workshop_datetime_utc = ?, status = 'ready', updated_at = ?
        WHERE id = ?
        """,
        (
            act.new_kind,
            new_scope,
            new_fte_v,
            new_hrs,
            act.new_headcount,
            new_start,
            new_end,
            new_ws,
            ctx.now_iso,
            act.target_req_id,
        ),
    )
    if act.new_region:
        conn.execute(
            "UPDATE staffing_requests SET region = ?, updated_at = ? WHERE id = ?",
            (act.new_region, ctx.now_iso, act.target_req_id),
        )
    if act.new_work_mode:
        conn.execute(
            "UPDATE staffing_requests SET work_mode = ?, updated_at = ? WHERE id = ?",
            (act.new_work_mode, ctx.now_iso, act.target_req_id),
        )
        if act.new_work_mode == "remote_ok":
            conn.execute(
                "UPDATE staffing_requests SET city = NULL, updated_at = ? WHERE id = ?",
                (ctx.now_iso, act.target_req_id),
            )
    if act.new_city:
        conn.execute(
            "UPDATE staffing_requests SET city = ?, updated_at = ? WHERE id = ?",
            (act.new_city, ctx.now_iso, act.target_req_id),
        )
    _apply_skill_mutations(conn, act.target_req_id, act, ctx.now_iso)
    _resync_project_contract_bounds(conn, ctx.project_id, ctx.now_iso)
    ctx.replan_options[act.target_req_id] = generate_staffing_plans(conn, act.target_req_id)


def _apply_change_work_mode_or_location(ctx: CutoverContext, act: EvaluatedChangeAction) -> None:
    if not act.target_req_id:
        return
    conn = ctx.conn
    cut_d, day_before = _action_cutover(ctx, act)
    cur_wm_row = conn.execute(
        "SELECT status, kind, region, work_mode, city FROM staffing_requests WHERE id = ?",
        (act.target_req_id,),
    ).fetchone()
    if act.new_work_mode:
        conn.execute(
            "UPDATE staffing_requests SET work_mode = ?, updated_at = ? WHERE id = ?",
            (act.new_work_mode, ctx.now_iso, act.target_req_id),
        )
        if cur_wm_row and str(cur_wm_row["kind"]) == "workshop":
            ws_fte = 0.5 if act.new_work_mode == "hard_onsite" else 0.0
            conn.execute(
                "UPDATE staffing_requests SET fte_per_slot = ?, updated_at = ? WHERE id = ?",
                (ws_fte, ctx.now_iso, act.target_req_id),
            )
        if act.new_work_mode == "remote_ok":
            conn.execute(
                "UPDATE staffing_requests SET city = NULL, updated_at = ? WHERE id = ?",
                (ctx.now_iso, act.target_req_id),
            )
    if act.new_region:
        region_changed = bool(cur_wm_row and str(cur_wm_row["region"] or "").upper() != act.new_region.upper())
        conn.execute(
            "UPDATE staffing_requests SET region = ?, updated_at = ? WHERE id = ?",
            (act.new_region, ctx.now_iso, act.target_req_id),
        )
        if region_changed and not act.new_city:
            conn.execute(
                "UPDATE staffing_requests SET city = NULL, updated_at = ? WHERE id = ?",
                (ctx.now_iso, act.target_req_id),
            )
    if act.new_city:
        conn.execute(
            "UPDATE staffing_requests SET city = ?, updated_at = ? WHERE id = ?",
            (act.new_city, ctx.now_iso, act.target_req_id),
        )

    if cur_wm_row and str(cur_wm_row["status"]) == "proposed":
        supersede_request_active_plans(conn, act.target_req_id, ctx.now_iso)
        restore_request_status_after_proposal_cleared(conn, act.target_req_id, ctx.now_iso)
    elif cur_wm_row and str(cur_wm_row["status"]) == "confirmed":
        # Check hard location compliance for currently confirmed specialists
        updated_req = conn.execute(
            "SELECT work_mode, city, region FROM staffing_requests WHERE id = ?",
            (act.target_req_id,),
        ).fetchone()
        eff_wm = str(updated_req["work_mode"] or "")
        eff_city = str(updated_req["city"] or "").strip().lower()
        eff_reg = str(updated_req["region"] or "").strip().upper()
        conf_allocs = conn.execute(
            """
            SELECT a.*, p.city AS person_city, p.region AS person_region
            FROM allocations a JOIN people p ON p.id = a.person_id
            WHERE a.request_id = ? AND a.status = 'confirmed'
            """,
            (act.target_req_id,),
        ).fetchall()
        non_compliant: list[sqlite3.Row] = []
        for a in conf_allocs:
            p_city = str(a["person_city"] or "").strip().lower()
            p_reg = str(a["person_region"] or "").strip().upper()
            if (eff_wm == "hard_onsite" and eff_city and p_city != eff_city) or (
                eff_wm in ("hard_onsite", "hybrid") and eff_reg and eff_reg != "GLOBAL" and p_reg != eff_reg
            ):
                non_compliant.append(a)
        if non_compliant:
            for a in non_compliant:
                r7_release_or_split_allocation(
                    conn,
                    a,
                    cutover_d=cut_d,
                    day_before=day_before,
                    now_iso=ctx.now_iso,
                    completed_ids=ctx.completed_ids,
                    released_ids=ctx.released_ids,
                )
            next_st = derive_request_status_from_coverage(conn, act.target_req_id)
            conn.execute(
                "UPDATE staffing_requests SET status = ?, updated_at = ? WHERE id = ?",
                (next_st, ctx.now_iso, act.target_req_id),
            )

    ctx.replan_options[act.target_req_id] = generate_staffing_plans(conn, act.target_req_id)


def _apply_reschedule_workshop(ctx: CutoverContext, act: EvaluatedChangeAction) -> None:
    if not act.target_req_id:
        return
    if not act.new_workshop_datetime_iso and not act.new_start_date:
        return
    conn = ctx.conn
    new_day = act.new_workshop_datetime_iso[:10] if act.new_workshop_datetime_iso else str(act.new_start_date)
    new_end_day = new_day if act.new_workshop_datetime_iso else str(act.new_end_date or new_day)
    ws_req = conn.execute(
        "SELECT status, work_mode, adhoc_hours FROM staffing_requests WHERE id = ?", (act.target_req_id,)
    ).fetchone()
    eff_hours = float(act.new_adhoc_hours) if act.new_adhoc_hours is not None else float((ws_req["adhoc_hours"] if ws_req else 1.0) or 1.0)
    conn.execute(
        """
        UPDATE staffing_requests
        SET workshop_datetime_utc = ?, start_date = ?, end_date = ?, adhoc_hours = ?, updated_at = ?
        WHERE id = ?
        """,
        (act.new_workshop_datetime_iso, new_day, new_end_day, eff_hours, ctx.now_iso, act.target_req_id),
    )
    ws_allocs = conn.execute(
        "SELECT * FROM allocations WHERE request_id = ? AND status IN ('confirmed', 'proposed')",
        (act.target_req_id,),
    ).fetchall()
    is_rem_ws = bool(ws_req and str(ws_req["work_mode"] or "remote_ok") == "remote_ok")
    ws_conflict = False
    for a in ws_allocs:
        av = compute_person_window_availability(
            conn, str(a["person_id"]), new_day, new_end_day, exclude_request_id=act.target_req_id
        )
        p_meta = conn.execute("SELECT max_adhoc_hours_per_week FROM people WHERE id = ?", (a["person_id"],)).fetchone()
        max_ah = float(p_meta["max_adhoc_hours_per_week"] or 4.0) if p_meta else 4.0
        fte_a = float(a["allocated_fte"] or 0.0)
        if is_rem_ws and fte_a == 0.0:
            if (
                av.has_exclusive_focus_conflict
                or av.max_pto_fte >= 1.0 - 1e-6
                or av.weekly_adhoc_hours + eff_hours > max_ah + 1e-6
            ):
                ws_conflict = True
                break
        elif av.min_free_fte + 1e-6 < fte_a:
            ws_conflict = True
            break

    if ws_conflict:
        for a in ws_allocs:
            conn.execute(
                "UPDATE allocations SET status = 'released', updated_at = ? WHERE id = ?",
                (ctx.now_iso, a["id"]),
            )
            ctx.released_ids.append(str(a["id"]))
        supersede_request_active_plans(conn, act.target_req_id, ctx.now_iso)
        conn.execute(
            "UPDATE staffing_requests SET status = 'ready', updated_at = ? WHERE id = ?",
            (ctx.now_iso, act.target_req_id),
        )
    else:
        for a in ws_allocs:
            # Reset specialist approval if moving a PROPOSED workshop to a different day/duration
            next_staff_approval = "pending" if str(a["status"]) == "proposed" else a["staff_approval_status"]
            conn.execute(
                """
                UPDATE allocations
                SET start_date = ?, end_date = ?, adhoc_hours = ?, staff_approval_status = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_day, new_end_day, eff_hours, next_staff_approval, ctx.now_iso, a["id"]),
            )
    _resync_project_contract_bounds(conn, ctx.project_id, ctx.now_iso)
    ctx.replan_options[act.target_req_id] = generate_staffing_plans(conn, act.target_req_id)


def _apply_toggle_exclusive_focus(ctx: CutoverContext, act: EvaluatedChangeAction) -> None:
    if act.new_exclusive_focus is None:
        return
    conn = ctx.conn
    cut_d, _ = _action_cutover(ctx, act)
    ex_int = 1 if act.new_exclusive_focus else 0
    if act.target_req_id:
        conn.execute(
            "UPDATE staffing_requests SET exclusive_focus = ?, updated_at = ? WHERE id = ?",
            (ex_int, ctx.now_iso, act.target_req_id),
        )
        other_ex = int(
            conn.execute(
                "SELECT COUNT(*) FROM staffing_requests WHERE project_id = ? AND status != 'cancelled' AND exclusive_focus = 1",
                (ctx.project_id,),
            ).fetchone()[0]
        )
        conn.execute(
            "UPDATE projects SET exclusive_focus = ?, updated_at = ? WHERE id = ?",
            (1 if other_ex > 0 else 0, ctx.now_iso, ctx.project_id),
        )
    else:
        conn.execute(
            "UPDATE projects SET exclusive_focus = ?, updated_at = ? WHERE id = ?",
            (ex_int, ctx.now_iso, ctx.project_id),
        )
        conn.execute(
            "UPDATE staffing_requests SET exclusive_focus = ?, updated_at = ? WHERE project_id = ?",
            (ex_int, ctx.now_iso, ctx.project_id),
        )

    if act.new_exclusive_focus:
        proj_row = conn.execute("SELECT customer_name FROM projects WHERE id = ?", (ctx.project_id,)).fetchone()
        winner_cust = str(proj_row["customer_name"]) if proj_row else ctx.project_id
        where_req = "AND a.request_id = ?" if act.target_req_id else ""
        params: list[Any] = [ctx.project_id] + ([act.target_req_id] if act.target_req_id else [])
        conf_allocs = conn.execute(
            f"""
            SELECT a.*, p.full_name AS person_name
            FROM allocations a
            JOIN people p ON p.id = a.person_id
            JOIN staffing_requests sr ON sr.id = a.request_id
            WHERE sr.project_id = ? {where_req} AND a.status = 'confirmed'
            """,
            params,
        ).fetchall()
        conflicts: list[dict[str, Any]] = []
        for a in conf_allocs:
            eff_s = max(cut_d, parse_date(a["start_date"])).isoformat()
            eff_e = str(a["end_date"])
            if eff_e < eff_s:
                continue
            supersede_competing_soft_holds_for_confirmed(
                conn,
                winner_req_id=str(a["request_id"]),
                winner_customer=winner_cust,
                winner_exclusive=True,
                person_id=str(a["person_id"]),
                start_date=eff_s,
                end_date=eff_e,
                now_iso=ctx.now_iso,
            )
            other_conf = conn.execute(
                """
                SELECT a2.id, a2.request_id, a2.start_date, a2.end_date, sr2.kind, pr2.customer_name
                FROM allocations a2
                JOIN staffing_requests sr2 ON sr2.id = a2.request_id
                JOIN projects pr2 ON pr2.id = sr2.project_id
                WHERE a2.person_id = ? AND a2.request_id != ?
                  AND a2.status = 'confirmed'
                  AND a2.start_date <= ? AND a2.end_date >= ?
                """,
                (a["person_id"], a["request_id"], eff_e, eff_s),
            ).fetchall()
            for oc in other_conf:
                conflicts.append(
                    {
                        "person_name": str(a["person_name"]),
                        "conflicting_allocation_id": str(oc["id"]),
                        "conflicting_request_id": str(oc["request_id"]),
                        "conflicting_customer": str(oc["customer_name"]),
                        "kind": str(oc["kind"]),
                        "start_date": str(oc["start_date"]),
                        "end_date": str(oc["end_date"]),
                    }
                )
        if conflicts:
            key = act.target_req_id or ctx.project_id
            existing = ctx.replan_options.get(key)
            if isinstance(existing, dict):
                existing["exclusive_focus_conflicts"] = conflicts
            else:
                ctx.replan_options[key] = {"exclusive_focus_conflicts": conflicts}


ACTION_HANDLERS: dict[str, Callable[[CutoverContext, EvaluatedChangeAction], Literal["capacity"] | None]] = {
    "cancel_project": _apply_cancel_action,
    "cancel_request": _apply_cancel_action,
    "replace_specialist": _apply_replace_specialist,
    "shift_dates": _apply_date_change,
    "extend_end_date": _apply_date_change,
    "shorten_end_date": _apply_date_change,
    "change_contract_value": _apply_change_contract_value,
    "change_headcount": _apply_change_headcount,
    "change_fte": _apply_change_fte,
    "change_skills": _apply_change_skills,
    "convert_request_kind": _apply_convert_request_kind,
    "change_work_mode_or_location": _apply_change_work_mode_or_location,
    "reschedule_workshop": _apply_reschedule_workshop,
    "toggle_exclusive_focus": _apply_toggle_exclusive_focus,
}

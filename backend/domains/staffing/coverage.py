"""Unified Staffing Coverage Engine & Project Financial Contract Bounds (P0.1 / P0.2 / P0.3 / P0.6).

Single source of truth shared across:
- `kpis.py` (R8 Unfilled Demand prorated by real working days & partial-slot gaps)
- `plan_service.py` (pre-confirmation stale-plan & temporal-overlap validation, alert open FTE)
- `cutover/service.py` & `cutover/actions.py` (partial-cutover gap detection & post-mutation status derivation)
- `intake/persistence.py` & `request_patch_service.py` (customer-contract-only `projects.contract_start_date/end_date`)
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from backend.core.exceptions import ConflictError
from backend.domains.talent.capacity import iter_working_days, parse_date


@dataclass
class SlotGap:
    """Contiguous uncovered working-day span on a single request slot."""

    slot_index: int
    start_date: str
    end_date: str
    missing_fte: float
    working_days: int
    outgoing_person_id: str | None = None
    outgoing_person_name: str | None = None
    reason: str = "uncovered"


@dataclass
class RequestCoverage:
    """Unified day-by-day coverage report for a staffing request."""

    request_id: str
    headcount_needed: int
    fte_per_slot: float
    start_date: str | None
    end_date: str | None
    is_workshop_remote: bool
    total_request_working_days: int
    fully_covered_slots: int
    active_confirmed_allocations: int
    has_completed_history: bool
    gaps: list[SlotGap] = field(default_factory=list)
    is_fully_covered: bool = False
    nominal_open_fte: float = 0.0
    prorated_open_fte: float = 0.0


def compute_project_state_version(conn: sqlite3.Connection, project_id: str | None) -> str:
    """Deterministic optimistic-concurrency fingerprint over a project's live staffing state (P1.2).

    Captures project metadata, staffing_requests, staffing_plans, and allocations while intentionally
    ignoring `thread_messages` so recording a user prompt before LLM inference never causes false conflicts.
    """
    if not project_id:
        return ""
    proj = conn.execute(
        """
        SELECT id, commercial_stage, contract_value_usd, contract_start_date, contract_end_date,
               exclusive_focus, updated_at
        FROM projects WHERE id = ?
        """,
        (project_id,),
    ).fetchone()
    reqs = conn.execute(
        """
        SELECT id, status, kind, commercial_scope, headcount_needed, fte_per_slot, adhoc_hours,
               start_date, end_date, workshop_datetime_utc, region, city, work_mode,
               skills_summary, exclusive_focus, updated_at
        FROM staffing_requests WHERE project_id = ? ORDER BY id ASC
        """,
        (project_id,),
    ).fetchall()
    plans = conn.execute(
        """
        SELECT sp.id, sp.request_id, sp.al_approval_status, sp.decided_at
        FROM staffing_plans sp
        JOIN staffing_requests sr ON sr.id = sp.request_id
        WHERE sr.project_id = ? ORDER BY sp.id ASC
        """,
        (project_id,),
    ).fetchall()
    allocs = conn.execute(
        """
        SELECT a.id, a.request_id, a.plan_id, a.slot_index, a.person_id, a.start_date, a.end_date,
               a.allocated_fte, a.adhoc_hours, a.status, a.staff_approval_status, a.updated_at
        FROM allocations a
        JOIN staffing_requests sr ON sr.id = a.request_id
        WHERE sr.project_id = ? ORDER BY a.id ASC
        """,
        (project_id,),
    ).fetchall()
    payload = {
        "project": dict(proj) if proj else None,
        "requests": [dict(r) for r in reqs],
        "plans": [dict(p) for p in plans],
        "allocations": [dict(a) for a in allocs],
    }
    raw = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def sync_project_contract_bounds(
    conn: sqlite3.Connection,
    project_id: str,
    now_iso: str,
) -> tuple[str | None, str | None]:
    """Keep `projects.contract_start_date` / `contract_end_date` strictly scoped to `customer_contract` requests.

    Prevents R8 financial KPI contamination from pre-sales `scoping` or `workshop` phases (P0.1).
    """
    bounds = conn.execute(
        """
        SELECT MIN(start_date) AS min_s, MAX(COALESCE(end_date, start_date)) AS max_e
        FROM staffing_requests
        WHERE project_id = ?
          AND status != 'cancelled'
          AND commercial_scope = 'customer_contract'
          AND start_date IS NOT NULL
        """,
        (project_id,),
    ).fetchone()
    min_s = str(bounds["min_s"]) if bounds and bounds["min_s"] else None
    max_e = str(bounds["max_e"] or bounds["min_s"]) if min_s and bounds else None
    conn.execute(
        "UPDATE projects SET contract_start_date = ?, contract_end_date = ?, updated_at = ? WHERE id = ?",
        (min_s, max_e, now_iso, project_id),
    )
    return min_s, max_e


def _calendar_days(start_d: dt.date, end_d: dt.date) -> list[dt.date]:
    """Return Mon-Fri working days in [start_d, end_d], falling back to [start_d] for weekend single-day events."""
    wdays = iter_working_days(start_d, end_d)
    if wdays:
        return wdays
    if start_d <= end_d:
        return [start_d]
    return []


def required_slot_indices(req: sqlite3.Row) -> list[int]:
    """Slot IDs stay stable across cutovers, even when the first specialist leaves."""
    headcount = max(1, int(req["headcount_needed"] or 1))
    exp = json.loads(req["search_expansion_json"] or "{}")
    slots = exp.get("active_slot_indices")
    if (
        isinstance(slots, list)
        and len(slots) == headcount
        and all(isinstance(s, int) and s > 0 for s in slots)
        and len(set(slots)) == headcount
    ):
        return slots
    return list(range(1, headcount + 1))


def _parse_slot_effective_starts(
    req_row: sqlite3.Row,
    req_start: dt.date,
    req_end: dt.date,
    prior_slots: set[int],
    required_slots: list[int],
) -> dict[int, dt.date]:
    """Resolve per-slot required start dates (handles mid-flight headcount expansions cleanly)."""
    exp = json.loads(req_row["search_expansion_json"] or "{}")
    out: dict[int, dt.date] = {}
    raw_map = exp.get("slot_effective_starts")
    if isinstance(raw_map, dict):
        for k, v in raw_map.items():
            try:
                slot_i = int(k)
                eff_d = parse_date(str(v))
                if req_start <= eff_d <= req_end:
                    out[slot_i] = eff_d
            except (ValueError, TypeError):
                continue

    fallback_raw = exp.get("partial_cutover_effective_date")
    if fallback_raw:
        try:
            fb_d = parse_date(str(fallback_raw))
            if req_start <= fb_d <= req_end:
                for slot_i in required_slots:
                    if slot_i not in out and slot_i not in prior_slots:
                        out[slot_i] = fb_d
        except (ValueError, TypeError):
            pass
    return out


def _annotate_gap_metadata(
    *,
    slot_idx: int,
    gap_start: dt.date,
    gap_end: dt.date,
    released_by_slot: dict[int, list[dict[str, Any]]],
    had_any_prior_alloc_on_slot: bool,
) -> tuple[str | None, str | None, str]:
    """Identify whether a gap comes from mid-flight unavailability, headcount expansion, or extension."""
    for rel in released_by_slot.get(slot_idx, []):
        if rel["start_d"] <= gap_end and rel["end_d"] >= gap_start:
            return rel["person_id"], rel["person_name"], "midflight_unavailability"
    if not had_any_prior_alloc_on_slot:
        return None, None, "headcount_expansion"
    return None, None, "extension_gap"


def evaluate_request_coverage(
    conn: sqlite3.Connection,
    request_id: str,
    *,
    window_start: dt.date | None = None,
    window_end: dt.date | None = None,
    alloc_rows: list[dict[str, Any]] | None = None,
    override_start_date: str | None = None,
    override_end_date: str | None = None,
) -> RequestCoverage:
    """Compute exact working-day slot coverage, gaps, nominal open FTE, and prorated open FTE."""
    req = conn.execute("SELECT * FROM staffing_requests WHERE id = ?", (request_id,)).fetchone()
    if req is None:
        return RequestCoverage(
            request_id=request_id,
            headcount_needed=0,
            fte_per_slot=0.0,
            start_date=None,
            end_date=None,
            is_workshop_remote=False,
            total_request_working_days=0,
            fully_covered_slots=0,
            active_confirmed_allocations=0,
            has_completed_history=False,
        )

    headcount = max(1, int(req["headcount_needed"] or 1))
    kind = str(req["kind"] or "delivery")
    work_mode = str(req["work_mode"] or "")
    fte_per_slot = float(req["fte_per_slot"] or 0.0)
    if kind == "workshop" and work_mode == "hard_onsite" and fte_per_slot < 0.5:
        fte_per_slot = 0.5
    is_workshop_remote = kind == "workshop" and work_mode == "remote_ok" and fte_per_slot <= 1e-6

    raw_start = override_start_date or req["start_date"] or (
        str(req["workshop_datetime_utc"])[:10] if req["workshop_datetime_utc"] else None
    )
    raw_end = override_end_date or req["end_date"] or raw_start

    if alloc_rows is None:
        db_allocs = conn.execute(
            """
            SELECT id, slot_index, person_id, start_date, end_date, allocated_fte,
                   adhoc_hours, role_in_slot, is_handover_overlap, status
            FROM allocations
            WHERE request_id = ? AND status IN ('confirmed', 'completed')
            ORDER BY slot_index ASC, start_date ASC
            """,
            (request_id,),
        ).fetchall()
        allocs = [dict(r) for r in db_allocs]
    else:
        allocs = [dict(a) for a in alloc_rows]

    active_confirmed = sum(1 for a in allocs if str(a.get("status", "confirmed")) == "confirmed")
    has_completed = any(str(a.get("status", "")) == "completed" for a in allocs)

    if not raw_start or not raw_end:
        nom = round(headcount * fte_per_slot, 2)
        return RequestCoverage(
            request_id=request_id,
            headcount_needed=headcount,
            fte_per_slot=fte_per_slot,
            start_date=raw_start,
            end_date=raw_end,
            is_workshop_remote=is_workshop_remote,
            total_request_working_days=0,
            fully_covered_slots=0,
            active_confirmed_allocations=active_confirmed,
            has_completed_history=has_completed,
            gaps=[],
            is_fully_covered=False,
            nominal_open_fte=nom,
            prorated_open_fte=nom,
        )

    req_start = parse_date(raw_start)
    req_end = parse_date(raw_end)
    req_days = _calendar_days(req_start, req_end)
    if not req_days:
        return RequestCoverage(
            request_id=request_id,
            headcount_needed=headcount,
            fte_per_slot=fte_per_slot,
            start_date=req_start.isoformat(),
            end_date=req_end.isoformat(),
            is_workshop_remote=is_workshop_remote,
            total_request_working_days=0,
            fully_covered_slots=headcount,
            active_confirmed_allocations=active_confirmed,
            has_completed_history=has_completed,
            gaps=[],
            is_fully_covered=True,
            nominal_open_fte=0.0,
            prorated_open_fte=0.0,
        )

    # Load released rows for outgoing-specialist attribution on mid-flight gaps
    released_rows = conn.execute(
        """
        SELECT a.slot_index, a.person_id, a.start_date, a.end_date, p.full_name AS person_name
        FROM allocations a
        JOIN people p ON p.id = a.person_id
        WHERE a.request_id = ? AND a.status = 'released'
        ORDER BY a.updated_at DESC, a.start_date ASC
        """,
        (request_id,),
    ).fetchall()
    released_by_slot: dict[int, list[dict[str, Any]]] = {}
    for rel in released_rows:
        try:
            r_s = parse_date(str(rel["start_date"]))
            r_e = parse_date(str(rel["end_date"]))
        except ValueError:
            continue
        released_by_slot.setdefault(int(rel["slot_index"]), []).append(
            {
                "person_id": str(rel["person_id"]),
                "person_name": str(rel["person_name"]),
                "start_d": r_s,
                "end_d": r_e,
            }
        )

    # Index non-advisor allocations by slot_index
    allocs_by_slot: dict[int, list[tuple[dt.date, dt.date, float]]] = {}
    slots_with_any_history: set[int] = set(released_by_slot.keys())
    for a in allocs:
        role = str(a.get("role_in_slot") or "primary")
        if role == "senior_advisor":
            continue
        try:
            a_s = parse_date(str(a["start_date"]))
            a_e = parse_date(str(a["end_date"]))
        except ValueError:
            continue
        s_idx = int(a.get("slot_index") or 1)
        slots_with_any_history.add(s_idx)
        allocs_by_slot.setdefault(s_idx, []).append((a_s, a_e, float(a.get("allocated_fte") or 0.0)))

    required_slots = required_slot_indices(req)
    slot_eff_starts = _parse_slot_effective_starts(
        req, req_start, req_end, slots_with_any_history, required_slots
    )

    win_days = _calendar_days(window_start, window_end) if (window_start and window_end) else None
    win_day_set = set(win_days) if win_days is not None else None
    prorate_denom = len(win_days) if win_days is not None else len(req_days)

    gaps: list[SlotGap] = []
    fully_covered_slots = 0
    total_missing_fte_days = 0.0
    nominal_open_fte = 0.0

    for slot_idx in required_slots:
        slot_allocs = allocs_by_slot.get(slot_idx, [])
        eff_start = slot_eff_starts.get(slot_idx, req_start)
        slot_req_days = [d for d in req_days if d >= eff_start]
        if not slot_req_days:
            fully_covered_slots += 1
            continue

        slot_has_gap = False
        slot_max_missing_in_window = 0.0

        # Track contiguous runs of uncovered days (grouped by rounded missing_fte)
        run_days: list[dt.date] = []
        run_missing: float = 0.0

        def _flush_run(cur_slot: int = slot_idx) -> None:
            nonlocal run_days, run_missing
            if not run_days:
                return
            g_s, g_e = run_days[0], run_days[-1]
            out_pid, out_name, reason = _annotate_gap_metadata(
                slot_idx=cur_slot,
                gap_start=g_s,
                gap_end=g_e,
                released_by_slot=released_by_slot,
                had_any_prior_alloc_on_slot=(cur_slot in slots_with_any_history),
            )
            gaps.append(
                SlotGap(
                    slot_index=cur_slot,
                    start_date=g_s.isoformat(),
                    end_date=g_e.isoformat(),
                    missing_fte=0.0 if is_workshop_remote else round(run_missing, 2),
                    working_days=len(run_days),
                    outgoing_person_id=out_pid,
                    outgoing_person_name=out_name,
                    reason=reason,
                )
            )
            run_days = []
            run_missing = 0.0

        for d in slot_req_days:
            if is_workshop_remote:
                covered = any(a_s <= d <= a_e for a_s, a_e, _ in slot_allocs)
                missing_for_gap = 0.0 if covered else 1.0
                missing_fte_val = 0.0
            else:
                day_fte = sum(fte for a_s, a_e, fte in slot_allocs if a_s <= d <= a_e)
                missing_fte_val = max(0.0, round(fte_per_slot - min(fte_per_slot, day_fte), 4))
                missing_for_gap = missing_fte_val

            if missing_for_gap > 1e-6:
                slot_has_gap = True
                if win_day_set is None or d in win_day_set:
                    total_missing_fte_days += missing_fte_val
                    slot_max_missing_in_window = max(slot_max_missing_in_window, missing_fte_val)
                rounded_m = round(missing_for_gap, 2)
                if run_days and abs(rounded_m - round(run_missing, 2)) <= 1e-3:
                    run_days.append(d)
                else:
                    _flush_run()
                    run_days = [d]
                    run_missing = missing_for_gap
            else:
                _flush_run()

        _flush_run()
        if not slot_has_gap:
            fully_covered_slots += 1
        nominal_open_fte += slot_max_missing_in_window

    prorated_open = round(total_missing_fte_days / prorate_denom, 2) if prorate_denom > 0 else 0.0
    return RequestCoverage(
        request_id=request_id,
        headcount_needed=headcount,
        fte_per_slot=fte_per_slot,
        start_date=req_start.isoformat(),
        end_date=req_end.isoformat(),
        is_workshop_remote=is_workshop_remote,
        total_request_working_days=len(req_days),
        fully_covered_slots=fully_covered_slots,
        active_confirmed_allocations=active_confirmed,
        has_completed_history=has_completed,
        gaps=gaps,
        is_fully_covered=len(gaps) == 0,
        nominal_open_fte=round(nominal_open_fte, 2),
        prorated_open_fte=prorated_open,
    )


def derive_request_status_from_coverage(conn: sqlite3.Connection, request_id: str) -> str:
    """Derive canonical staffed request status (`confirmed` | `partial` | `ready`) from actual slot coverage."""
    cov = evaluate_request_coverage(conn, request_id)
    if cov.is_fully_covered and (cov.active_confirmed_allocations > 0 or cov.has_completed_history):
        return "confirmed"
    if cov.active_confirmed_allocations > 0 or cov.has_completed_history:
        return "partial"
    return "ready"


def validate_date_shift(req: sqlite3.Row, plan: dict[str, Any]) -> tuple[str, str]:
    """A B3 option moves the original window without shortening or extending it."""
    original = (req["start_date"], req["end_date"])
    if not all(original) or original != (plan.get("requested_start_date"), plan.get("requested_end_date")):
        raise ConflictError(
            f"Stale date_shift plan for {req['id']}: original request dates are missing or have changed. "
            "Re-run matching before proposing a new plan."
        )
    try:
        start = dt.date.fromisoformat(plan["proposed_start_date"])
        end = dt.date.fromisoformat(plan["proposed_end_date"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ConflictError(f"Invalid date_shift dates for {req['id']}.") from exc

    req_start, req_end = map(parse_date, original)
    if start <= req_start or end < start or end - start != req_end - req_start:
        raise ConflictError(
            f"Invalid date_shift for {req['id']}: shift both dates forward by the same duration."
        )
    return start.isoformat(), end.isoformat()


def validate_plan_for_confirmation(
    conn: sqlite3.Connection,
    *,
    plan_row: sqlite3.Row,
    req_row: sqlite3.Row,
    proposed_allocs: list[sqlite3.Row],
    old_confirmed_allocs: list[sqlite3.Row],
    today_d: dt.date,
    is_historical_window: bool,
) -> None:
    """Block confirming stale, incomplete, or temporally overlapping plans (P0.5 + P0.6).

    Verifies:
    1. Request is in `'proposed'` status and has valid target dates.
    2. Plan slots match current `headcount_needed`, target dates (respecting `date_shift`), and `fte_per_slot`.
    3. Zero illegal intra-slot overlap (outside explicit handover overlap or Plan B2 `senior_advisor`).
    4. Zero historical double-counting against frozen `completed` rows or mid-flight split cutover history.
    """
    plan_id = str(plan_row["id"])
    request_id = str(req_row["id"])
    req_status = str(req_row["status"])
    if req_status != "proposed":
        raise ConflictError(
            f"Cannot confirm plan {plan_id}: request {request_id} is in status '{req_status}' (expected 'proposed')."
        )

    strategy = str(plan_row["strategy"] or "nominal")
    required_slots = required_slot_indices(req_row)
    kind = str(req_row["kind"] or "delivery")
    work_mode = str(req_row["work_mode"] or "")
    fte_req = float(req_row["fte_per_slot"] or 0.0)
    if kind == "workshop" and work_mode == "hard_onsite" and fte_req < 0.5:
        fte_req = 0.5
    is_remote_ws = kind == "workshop" and work_mode == "remote_ok" and fte_req <= 1e-6

    if strategy == "date_shift":
        target_start_s, target_end_s = validate_date_shift(req_row, dict(plan_row))
    else:
        target_start_s = req_row["start_date"] or (
            str(req_row["workshop_datetime_utc"])[:10] if req_row["workshop_datetime_utc"] else None
        )
        target_end_s = req_row["end_date"] or target_start_s

    if not target_start_s or not target_end_s:
        raise ConflictError(
            f"Cannot confirm plan {plan_id}: request {request_id} is missing required start/end dates."
        )
    target_start = parse_date(target_start_s)
    target_end = parse_date(target_end_s)
    if target_end < target_start:
        raise ConflictError(
            f"Cannot confirm plan {plan_id}: request {request_id} has invalid dates ({target_start_s} -> {target_end_s})."
        )

    # 1. Existing completed allocations + mid-flight old_confirmed allocations that will freeze before `today_d`
    completed_rows = conn.execute(
        """
        SELECT id, slot_index, person_id, start_date, end_date, allocated_fte, role_in_slot, is_handover_overlap, status
        FROM allocations
        WHERE request_id = ? AND status = 'completed'
        """,
        (request_id,),
    ).fetchall()
    frozen_segments: list[dict[str, Any]] = [dict(r) for r in completed_rows]
    for oc in old_confirmed_allocs:
        oc_s, oc_e = parse_date(str(oc["start_date"])), parse_date(str(oc["end_date"]))
        if oc_s < today_d <= oc_e:
            frozen_segments.append(
                {
                    **dict(oc),
                    "end_date": (today_d - dt.timedelta(days=1)).isoformat(),
                    "status": "completed",
                }
            )
        elif not is_historical_window and oc_e < today_d:
            frozen_segments.append({**dict(oc), "status": "completed"})

    # 2. Check each proposed allocation for bounds, FTE sanity, and overlap with frozen history
    primary_slot_days: dict[tuple[int, dt.date], list[tuple[str, bool]]] = {}
    for a in proposed_allocs:
        slot_idx = int(a["slot_index"] or 1)
        role = str(a["role_in_slot"] or "primary")
        a_s = parse_date(str(a["start_date"]))
        a_e = parse_date(str(a["end_date"]))
        if a_e < a_s:
            raise ConflictError(
                f"Cannot confirm plan {plan_id}: allocation {a['id']} has invalid dates ({a['start_date']} -> {a['end_date']})."
            )
        if slot_idx not in required_slots:
            raise ConflictError(
                f"Stale plan {plan_id}: slot #{slot_idx} is not required (headcount_needed={len(required_slots)})."
            )
        if a_s < target_start or a_e > target_end:
            raise ConflictError(
                f"Stale plan {plan_id}: allocation {a['start_date']} -> {a['end_date']} is outside "
                f"current request dates {target_start_s} -> {target_end_s}."
            )

        if role == "senior_advisor":
            continue

        fte_a = float(a["allocated_fte"] or 0.0)
        if not is_remote_ws and fte_a + 1e-6 < fte_req:
            raise ConflictError(
                f"Stale plan {plan_id}: slot #{slot_idx} proposes {round(fte_a * 100)}% FTE "
                f"but request currently requires {round(fte_req * 100)}% FTE."
            )

        is_handover = bool(int(a["is_handover_overlap"] or 0) == 1 or role == "relay_incoming")
        for fz in frozen_segments:
            if str(fz.get("role_in_slot") or "primary") == "senior_advisor":
                continue
            if int(fz["slot_index"] or 1) != slot_idx:
                continue
            fz_s = parse_date(str(fz["start_date"]))
            fz_e = parse_date(str(fz["end_date"]))
            if a_s <= fz_e and a_e >= fz_s:
                raise ConflictError(
                    f"R7 double-counting blocked on plan {plan_id}: slot #{slot_idx} ({a['start_date']} -> {a['end_date']}) "
                    f"overlaps frozen completed history ({fz['start_date']} -> {fz['end_date']}). "
                    "Replan strictly from the cutover date onward."
                )

        for d in _calendar_days(a_s, a_e):
            primary_slot_days.setdefault((slot_idx, d), []).append((str(a["person_id"]), is_handover))

    # 3. Ensure no illegal intra-slot overlaps (only distinct-person explicit handover overlap is allowed)
    for (slot_idx, day), occupants in primary_slot_days.items():
        if len(occupants) > 1:
            pids = [p for p, _ in occupants]
            has_handover = any(h for _, h in occupants)
            if len(set(pids)) != len(pids) or not has_handover:
                raise ConflictError(
                    f"Invalid plan {plan_id}: illegal overlapping allocations on slot #{slot_idx} on {day.isoformat()}."
                )

    # 4. Run unified coverage engine over (preserved completed + proposed_allocs) to ensure 100% slot & date coverage!
    combined = frozen_segments + [{**dict(a), "status": "confirmed"} for a in proposed_allocs]
    cov = evaluate_request_coverage(
        conn,
        request_id,
        alloc_rows=combined,
        override_start_date=target_start_s,
        override_end_date=target_end_s,
    )
    if not cov.is_fully_covered:
        gap_desc = "; ".join(
            f"slot #{g.slot_index} ({g.start_date} -> {g.end_date}, missing {g.missing_fte:.2f} FTE)"
            for g in cov.gaps[:3]
        )
        raise ConflictError(
            f"Stale or incomplete plan {plan_id}: does not satisfy current request requirements ({gap_desc}). "
            "Re-run matching and propose an updated plan."
        )

"""100% Deterministic Plan B Engine (R6), Collision Arbitration (R5), & Pre-Kickoff Upgrade Scanner (R7).

Zero LLM calls here (per ADR in docs/eval-decisions.md):
- Never overbooks any specialist above 1.0 FTE
- Enumerates all mathematically feasible strategies:
  1. `nominal`: Direct full-duration coverage
  2. `relay` (Plan B1): Max 2 people per slot, segments >= 10 working days (2 weeks), handover overlap >= 2 working days
  3. `senior_advisor` (Plan B2): Senior/Staff/Principal at 0.25 FTE + full-duration available local delivery engineers
  4. `date_shift` (Plan B3): Shift start/end by +1w/+2w/+3w to unlock a zero-relay continuous team
  5. `cross_region` (Plan B4): Open remote_ok matching to cross-region profiles with >= 3h timezone overlap
  6. `upgrade_rescan` (Variant 1D): Check whether a pre-kickoff shift unlocks a direct zero-relay upgrade
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from backend.core.exceptions import ConflictError, NotFoundError
from backend.domains.staffing.coverage import required_slot_indices
from backend.domains.staffing.matcher import (
    SENIORITY_RANK,
    CandidateMatch,
    match_candidates_for_request,
)
from backend.domains.talent.capacity import (
    compute_prorated_fte_in_window,
    iter_working_days,
    parse_date,
    working_days_between,
)


def load_preview_request(conn: sqlite3.Connection, request_id: str) -> sqlite3.Row | None:
    """Include the last proposal so withdrawing one cannot revive an earlier card."""
    return conn.execute(
        """
        SELECT sr.*, pr.customer_name, pr.contract_value_usd,
               (SELECT id FROM staffing_plans WHERE request_id = sr.id ORDER BY rowid DESC LIMIT 1) AS last_plan_id
        FROM staffing_requests sr JOIN projects pr ON pr.id = sr.project_id
        WHERE sr.id = ?
        """,
        (request_id,),
    ).fetchone()


def plan_preview_token(request: sqlite3.Row, plan: dict[str, Any]) -> str:
    """Bind the click to both the request shown and its particular recommended team."""
    state = json.dumps([dict(request), plan], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(state.encode()).hexdigest()


@dataclass
class PlannedAllocationSlot:
    slot_index: int
    person_id: str
    person_name: str
    role_title: str
    region: str
    city: str
    start_date: str
    end_date: str
    allocated_fte: float
    adhoc_hours: float = 0.0
    role_in_slot: str = "primary"  # primary | relay_outgoing | relay_incoming | senior_advisor | support
    is_handover_overlap: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot_index": self.slot_index,
            "person_id": self.person_id,
            "person_name": self.person_name,
            "role_title": self.role_title,
            "region": self.region,
            "city": self.city,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "allocated_fte": self.allocated_fte,
            "adhoc_hours": self.adhoc_hours,
            "role_in_slot": self.role_in_slot,
            "is_handover_overlap": self.is_handover_overlap,
            "warnings": self.warnings,
        }


@dataclass
class FeasiblePlanOption:
    plan_id: str
    strategy: str  # nominal | relay | senior_advisor | date_shift | cross_region | upgrade_rescan
    title: str
    rationale_md: str
    proposed_start_date: str
    proposed_end_date: str
    fit_score: float
    meets_original_deadline: bool
    requested_start_date: str | None = None
    requested_end_date: str | None = None
    overlap_working_days: int = 0
    handover_fte_overhead_first_month: float = 0.0
    slots: list[PlannedAllocationSlot] = field(default_factory=list)
    pros: list[str] = field(default_factory=list)
    cons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "strategy": self.strategy,
            "title": self.title,
            "rationale_md": self.rationale_md,
            "requested_start_date": self.requested_start_date,
            "requested_end_date": self.requested_end_date,
            "proposed_start_date": self.proposed_start_date,
            "proposed_end_date": self.proposed_end_date,
            "fit_score": round(self.fit_score, 1),
            "meets_original_deadline": self.meets_original_deadline,
            "overlap_working_days": self.overlap_working_days,
            "handover_fte_overhead_first_month": round(self.handover_fte_overhead_first_month, 2),
            "slots": [s.to_dict() for s in self.slots],
            "pros": self.pros,
            "cons": self.cons,
            "warnings": self.warnings,
        }


def _find_best_relay_pair(
    candidates: list[CandidateMatch],
    req_start: dt.date,
    req_end: dt.date,
    *,
    exclude_person_ids: set[str],
    min_segment_wd: int = 10,
    target_overlap_wd: int = 5,
    min_overlap_wd: int = 2,
) -> tuple[CandidateMatch, dt.date, dt.date, CandidateMatch, dt.date, dt.date, int] | None:
    """Find best 2-person relay covering [req_start, req_end] with >= 2 working days handover overlap (R6)."""
    pool = [c for c in candidates if c.person_id not in exclude_person_ids and c.free_segments and c.skill_score >= 40.0]
    wdays = iter_working_days(req_start, req_end)
    if len(wdays) < min_segment_wd * 2 - target_overlap_wd:
        return None
    first_wd, last_wd = wdays[0], wdays[-1]

    best: tuple[float, CandidateMatch, dt.date, dt.date, CandidateMatch, dt.date, dt.date, int] | None = None
    for out_c in pool:
        # Outgoing must cover start of request for >= min_segment_wd
        out_segs = [s for s in out_c.free_segments if s.start_date <= first_wd and s.working_days >= min_segment_wd]
        if not out_segs:
            continue
        out_seg = out_segs[0]
        for inc_c in pool:
            if inc_c.person_id == out_c.person_id:
                continue
            inc_segs = [s for s in inc_c.free_segments if s.end_date >= last_wd and s.working_days >= min_segment_wd]
            if not inc_segs:
                continue
            inc_seg = inc_segs[0]
            # Check overlap between out_seg and inc_seg
            ov_start = max(out_seg.start_date, inc_seg.start_date)
            ov_end_possible = min(out_seg.end_date, inc_seg.end_date)
            if ov_end_possible < ov_start:
                continue
            avail_ov_days = iter_working_days(ov_start, ov_end_possible)
            if len(avail_ov_days) < min_overlap_wd:
                continue
            # Slide the handover overlap window across `avail_ov_days` so valid relays aren't dropped
            # whenever `inc_seg` starts before day `min_segment_wd`!
            chosen_ov_days: list[dt.date] | None = None
            max_ov_len = min(target_overlap_wd, len(avail_ov_days))
            for ov_len in range(max_ov_len, min_overlap_wd - 1, -1):
                for start_idx in range(len(avail_ov_days) - ov_len + 1):
                    cand_ov = avail_ov_days[start_idx : start_idx + ov_len]
                    if (
                        working_days_between(first_wd, cand_ov[-1]) >= min_segment_wd
                        and working_days_between(cand_ov[0], last_wd) >= min_segment_wd
                    ):
                        chosen_ov_days = cand_ov
                        break
                if chosen_ov_days is not None:
                    break
            if chosen_ov_days is None:
                continue
            out_end_final = chosen_ov_days[-1]
            inc_start_final = chosen_ov_days[0]
            pair_score = (out_c.fit_score + inc_c.fit_score) / 2.0 + (5.0 if inc_c.continuity_from_preceding else 0.0)
            if best is None or pair_score > best[0]:
                best = (pair_score, out_c, req_start, out_end_final, inc_c, inc_start_final, req_end, len(chosen_ov_days))

    if best is None:
        return None
    _, out_c, o_s, o_e, inc_c, i_s, i_e, ov_wd = best
    return out_c, o_s, o_e, inc_c, i_s, i_e, ov_wd


def generate_staffing_plans(
    conn: sqlite3.Connection,
    request_id: str,
    *,
    is_upgrade_rescan: bool = False,
) -> dict[str, Any]:
    """Deterministically generate nominal and/or Plan B options (R6) for any READY staffing request."""
    req = conn.execute(
        """
        SELECT sr.*, p.customer_name, p.contract_value_usd
        FROM staffing_requests sr
        JOIN projects p ON p.id = sr.project_id
        WHERE sr.id = ?
        """,
        (request_id,),
    ).fetchone()
    if req is None:
        raise NotFoundError(f"Staffing request not found: {request_id}")
    if str(req["status"]) == "cancelled":
        raise ConflictError(f"Staffing request {request_id} is cancelled and cannot be matched.")
    if str(req["status"]) == "partial":
        # A full proposal would overlap frozen work and is rejected by propose_plan.
        # The replacement endpoint matches the remaining slot and dates.
        return {
            "request_id": request_id,
            "customer_name": req["customer_name"],
            "status": "partial",
            "is_unfilled": False,
            "plans": [],
            "candidates": [],
        }

    kind = str(req["kind"])
    slot_ids = required_slot_indices(req)
    headcount = len(slot_ids)
    fte = float(req["fte_per_slot"] or 0.0)
    adhoc_hours = float(req["adhoc_hours"] or 0.0)
    work_mode = str(req["work_mode"] or "remote_ok")
    if kind == "workshop" and work_mode == "hard_onsite" and fte < 0.5:
        fte = 0.5

    raw_start = req["start_date"] or (str(req["workshop_datetime_utc"])[:10] if req["workshop_datetime_utc"] else None)
    raw_end = req["end_date"] or raw_start
    if req["status"] == "needs_info" or not raw_start or not raw_end:
        # A partial specification must not inherit the matcher's fallback location.
        return {
            "request_id": request_id,
            "customer_name": req["customer_name"],
            "status": "needs_info",
            "missing_blocking_fields": json.loads(req["missing_blocking_fields_json"] or "[]"),
            "is_unfilled": False,
            "plans": [],
            "candidates": [],
        }

    req_start = parse_date(raw_start)
    req_end = parse_date(raw_end)

    local_candidates = match_candidates_for_request(conn, request_id, allow_cross_region=False, limit=40)
    full_local = [c for c in local_candidates if c.availability_status in ("full", "adhoc_eligible")]
    high_fit_full = [c for c in full_local if c.skill_score >= 55.0]
    moderate_fit_full = [
        c for c in full_local if c.skill_score >= 40.0 and (c.matched_primary_skills or c.fts_bio_matched)
    ]

    orig_full_ids: set[str] | None = None
    orig_full_avg_fit: float = 0.0
    if len(full_local) >= headcount:
        baseline_orig = full_local[:headcount]
        orig_full_ids = {c.person_id for c in baseline_orig}
        orig_full_avg_fit = sum(c.fit_score for c in baseline_orig) / len(baseline_orig)

    plans: list[FeasiblePlanOption] = []

    # 1. NOMINAL (or Pre-Kickoff Upgrade Rescan — Variant 1A / 1D / 2A / 2B / 2C)
    is_partial_skill_nominal = (
        len(high_fit_full) < headcount
        and kind == "delivery"
        and len(moderate_fit_full) >= headcount
    )
    if (
        len(high_fit_full) >= headcount
        or (kind in ("workshop", "scoping") and len(full_local) >= headcount)
        or is_partial_skill_nominal
    ):
        if len(high_fit_full) >= headcount:
            chosen = high_fit_full[:headcount]
        elif is_partial_skill_nominal:
            chosen = moderate_fit_full[:headcount]
        else:
            chosen = full_local[:headcount]
        slots = [
            PlannedAllocationSlot(
                slot_index=idx,
                person_id=c.person_id,
                person_name=c.full_name,
                role_title=c.role_title,
                region=c.region,
                city=c.city,
                start_date=req_start.isoformat(),
                end_date=req_end.isoformat(),
                allocated_fte=fte,
                adhoc_hours=adhoc_hours,
                role_in_slot="primary",
                warnings=list(c.warnings),
            )
            for idx, c in zip(slot_ids, chosen)
        ]
        avg_fit = sum(c.fit_score for c in chosen) / len(chosen)
        names = " + ".join(c.full_name for c in chosen)
        strat = "upgrade_rescan" if is_upgrade_rescan else "nominal"
        if is_upgrade_rescan:
            upgrade_label = "Upgrade Direct Coverage" if headcount == 1 else "Upgrade Direct Pair"
            title = f"{upgrade_label} (Zero Relay): {names}"
        elif is_partial_skill_nominal:
            title = f"Plan A — Direct Coverage (Partial Skill Match): {names}"
        else:
            title = f"Plan A — Direct Coverage: {names}"
        plan_cons = [] if not any(c.warnings for c in chosen) else ["Review candidate warnings before confirming"]
        plan_warnings = [w for c in chosen for w in c.warnings]
        if is_partial_skill_nominal:
            plan_cons.append("Partial primary skill overlap — verify exact technical depth during specialist check-in")
            plan_warnings.append("Partial primary skill overlap (below 55/100 strong-fit threshold)")
        plans.append(
            FeasiblePlanOption(
                plan_id=f"PLAN_{strat.upper()}_{request_id}",
                strategy=strat,
                title=title,
                rationale_md=f"Full-duration local coverage ({req_start.isoformat()} to {req_end.isoformat()}) by {names} with avg fit {avg_fit:.0f}/100 and zero handover overhead.",
                proposed_start_date=req_start.isoformat(),
                proposed_end_date=req_end.isoformat(),
                fit_score=avg_fit,
                meets_original_deadline=True,
                slots=slots,
                pros=["100% full-duration continuity", "Zero handover overhead", f"Avg match score {avg_fit:.0f}/100"],
                cons=plan_cons,
                warnings=plan_warnings,
            )
        )

    # If nominal strong-fit full coverage exists on non-upgrade requests, still expose Plans B only if partial/degraded
    needs_plan_b = len(high_fit_full) < headcount and kind == "delivery"

    if needs_plan_b:
        # 2. PLAN B1 — Relay + Complementary Pair (Variant 1B)
        # First fill as many full slots as possible from full_local, then relay the remaining slot(s)
        relay_slots: list[PlannedAllocationSlot] = []
        used_ids: set[str] = set()
        # Try building a relay on the first required slot (prioritizing continuity / high skill)
        relay_pair = _find_best_relay_pair(
            local_candidates, req_start, req_end, exclude_person_ids=used_ids
        )
        if relay_pair is not None:
            out_c, o_s, o_e, inc_c, i_s, i_e, ov_wd = relay_pair
            used_ids.update({out_c.person_id, inc_c.person_id})
            relay_slots.append(
                PlannedAllocationSlot(
                    slot_index=slot_ids[0],
                    person_id=out_c.person_id,
                    person_name=out_c.full_name,
                    role_title=out_c.role_title,
                    region=out_c.region,
                    city=out_c.city,
                    start_date=o_s.isoformat(),
                    end_date=o_e.isoformat(),
                    allocated_fte=fte,
                    role_in_slot="relay_outgoing",
                    is_handover_overlap=False,
                    warnings=list(out_c.warnings),
                )
            )
            relay_slots.append(
                PlannedAllocationSlot(
                    slot_index=slot_ids[0],
                    person_id=inc_c.person_id,
                    person_name=inc_c.full_name,
                    role_title=inc_c.role_title,
                    region=inc_c.region,
                    city=inc_c.city,
                    start_date=i_s.isoformat(),
                    end_date=i_e.isoformat(),
                    allocated_fte=fte,
                    role_in_slot="relay_incoming",
                    is_handover_overlap=True,
                    warnings=list(inc_c.warnings),
                )
            )
            # Fill the other required slots with full-duration complementary profiles.
            rem_full = [c for c in full_local if c.person_id not in used_ids and c.skill_score >= 40.0]
            for slot_idx, comp in zip(slot_ids[1:], rem_full):
                used_ids.add(comp.person_id)
                relay_slots.append(
                    PlannedAllocationSlot(
                        slot_index=slot_idx,
                        person_id=comp.person_id,
                        person_name=comp.full_name,
                        role_title=comp.role_title,
                        region=comp.region,
                        city=comp.city,
                        start_date=req_start.isoformat(),
                        end_date=req_end.isoformat(),
                        allocated_fte=fte,
                        role_in_slot="primary",
                        warnings=list(comp.warnings),
                    )
                )

            if len(rem_full) >= headcount - 1:
                # Calculate exact first-month handover FTE overhead (e.g. 5/22 = 0.23 FTE in March!)
                m_start = dt.date(req_start.year, req_start.month, 1)
                m_next = (m_start + dt.timedelta(days=32)).replace(day=1)
                m_end = m_next - dt.timedelta(days=1)
                ov_fte = compute_prorated_fte_in_window(i_s, o_e, fte, m_start, m_end)
                comp_names = " + ".join(s.person_name for s in relay_slots if s.slot_index != slot_ids[0])
                suffix = f" + {comp_names}" if comp_names else ""
                b1_fit = round(
                    (out_c.fit_score + inc_c.fit_score + sum(c.fit_score for c in full_local if c.person_id in used_ids and c.person_id not in (out_c.person_id, inc_c.person_id)))
                    / max(1, len(used_ids)),
                    1,
                )
                plans.append(
                    FeasiblePlanOption(
                        plan_id=f"PLAN_B1_RELAY_{request_id}",
                        strategy="relay",
                        title=f"Plan B1 (Relay) — {out_c.full_name} → {inc_c.full_name} ({ov_wd}d overlap){suffix}",
                        rationale_md=(
                            f"Hits original window ({req_start.isoformat()} → {req_end.isoformat()}) via a controlled "
                            f"{ov_wd}-working-day handover ({i_s.isoformat()} → {o_e.isoformat()}, +{ov_fte:.2f} FTE overlap)."
                        ),
                        proposed_start_date=req_start.isoformat(),
                        proposed_end_date=req_end.isoformat(),
                        fit_score=b1_fit,
                        meets_original_deadline=True,
                        overlap_working_days=ov_wd,
                        handover_fte_overhead_first_month=ov_fte,
                        slots=relay_slots,
                        pros=[
                            f"Meets exact {req_start.isoformat()} – {req_end.isoformat()} deadline",
                            f"{ov_wd} working days handover overlap ({out_c.full_name} → {inc_c.full_name})",
                            "100% local region team",
                        ],
                        cons=[f"Handover FTE overhead (+{ov_fte:.2f} FTE in first month)"],
                        warnings=[w for s in relay_slots for w in s.warnings],
                    )
                )

        # 3. PLAN B2 — Senior Advisor (0.25 FTE) + Local Full-Duration Delivery
        # Include senior/staff experts who are 50-75% booked (so unavailable at 1.0 FTE, yet have >=0.25 FTE free!)
        advisor_pool = list(local_candidates)
        if not any(
            SENIORITY_RANK.get(c.seniority, 1) >= 2
            and c.skill_score >= 55.0
            and any(seg.working_days >= 10 for seg in (c.advisor_free_segments or c.free_segments))
            for c in advisor_pool
        ):
            advisor_pool = match_candidates_for_request(
                conn,
                request_id,
                allow_cross_region=False,
                include_unavailable=True,
                limit=40,
            )
        advisors = [
            c
            for c in advisor_pool
            if SENIORITY_RANK.get(c.seniority, 1) >= 2
            and c.skill_score >= 55.0
            and any(seg.working_days >= 10 for seg in (c.advisor_free_segments or c.free_segments))
        ]
        # Prefer advisors with full-window 0.25 FTE coverage and highest skill score
        advisors.sort(
            key=lambda c: (
                -max((s.working_days for s in (c.advisor_free_segments or c.free_segments)), default=0),
                -c.skill_score,
                c.full_name,
            )
        )
        # Need `headcount` available full-duration local profiles (even adjacent/mid)
        if advisors and len(full_local) >= headcount:
            adv = advisors[0]
            delivery_team = [c for c in full_local if c.person_id != adv.person_id][:headcount]
            if len(delivery_team) == headcount:
                adv_segs = adv.advisor_free_segments or adv.free_segments
                best_adv_seg = max(adv_segs, key=lambda s: s.working_days)
                b2_slots = [
                    PlannedAllocationSlot(
                        slot_index=slot_ids[0],
                        person_id=adv.person_id,
                        person_name=adv.full_name,
                        role_title=f"{adv.role_title} (Senior Advisor)",
                        region=adv.region,
                        city=adv.city,
                        start_date=best_adv_seg.start_date.isoformat(),
                        end_date=best_adv_seg.end_date.isoformat(),
                        allocated_fte=0.25,
                        role_in_slot="senior_advisor",
                    )
                ]
                for idx, dc in zip(slot_ids, delivery_team):
                    b2_slots.append(
                        PlannedAllocationSlot(
                            slot_index=idx,
                            person_id=dc.person_id,
                            person_name=dc.full_name,
                            role_title=dc.role_title,
                            region=dc.region,
                            city=dc.city,
                            start_date=req_start.isoformat(),
                            end_date=req_end.isoformat(),
                            allocated_fte=fte,
                            role_in_slot="primary",
                        )
                    )
                team_names = " + ".join(dc.full_name for dc in delivery_team)
                plans.append(
                    FeasiblePlanOption(
                        plan_id=f"PLAN_B2_ADVISOR_{request_id}",
                        strategy="senior_advisor",
                        title=f"Plan B2 (Senior Advisor) — {adv.full_name} (0.25 FTE) + {team_names}",
                        rationale_md=(
                            f"Meets exact dates with zero relay: {adv.full_name} provides 0.25 FTE senior oversight "
                            f"({best_adv_seg.start_date.isoformat()} → {best_adv_seg.end_date.isoformat()}) mentoring {team_names}."
                        ),
                        proposed_start_date=req_start.isoformat(),
                        proposed_end_date=req_end.isoformat(),
                        fit_score=round(min(92.0, (adv.fit_score * 0.45 + sum(d.fit_score for d in delivery_team) / len(delivery_team) * 0.55)), 1),
                        meets_original_deadline=True,
                        slots=b2_slots,
                        pros=["Meets original dates", "Zero consultant swap mid-project"],
                        cons=["+0.25 FTE advisory overhead", "Lower primary skill depth on full-time slots"],
                    )
                )

        # 4. PLAN B3 — Date Shift (+1w, +2w, +3w) to unlock continuous zero-relay high-fit pair
        duration_days = (req_end - req_start).days
        for shift_weeks in (1, 2, 3):
            shifted_start = req_start + dt.timedelta(days=7 * shift_weeks)
            # Snap shifted start to Monday if weekend
            if shifted_start.weekday() >= 5:
                shifted_start += dt.timedelta(days=7 - shifted_start.weekday())
            shifted_end = shifted_start + dt.timedelta(days=duration_days)
            shifted_cands = match_candidates_for_request(
                conn,
                request_id,
                override_start_date=shifted_start,
                override_end_date=shifted_end,
                allow_cross_region=False,
                limit=20,
            )
            shifted_full = [c for c in shifted_cands if c.availability_status == "full" and c.skill_score >= 55.0]
            if len(shifted_full) < headcount:
                shifted_full = [c for c in shifted_cands if c.availability_status == "full" and c.skill_score >= 40.0]
            if len(shifted_full) >= headcount:
                chosen_s = shifted_full[:headcount]
                names_s = " + ".join(c.full_name for c in chosen_s)
                avg_s = sum(c.fit_score for c in chosen_s) / len(chosen_s)
                # Strict Pareto dominance check: NEVER propose shifting dates if the exact same
                # people (or an equal/stronger team) are ALREADY 100% available on the original dates!
                if orig_full_ids is not None and (
                    {c.person_id for c in chosen_s} == orig_full_ids or avg_s < orig_full_avg_fit + 5.0
                ):
                    continue
                unit_label = "specialist" if headcount == 1 else "team"
                plans.append(
                    FeasiblePlanOption(
                        plan_id=f"PLAN_B3_SHIFT_{shift_weeks}W_{request_id}",
                        strategy="date_shift",
                        title=f"Plan B3 (Shift +{shift_weeks}w: {shifted_start.isoformat()} → {shifted_end.isoformat()}) — {names_s}",
                        rationale_md=(
                            f"Shifting kickoff by +{shift_weeks} weeks unlocks a continuous, zero-relay {unit_label} ({names_s}) "
                            f"at avg fit {avg_s:.0f}/100 with zero handover overhead."
                        ),
                        requested_start_date=req_start.isoformat(),
                        requested_end_date=req_end.isoformat(),
                        proposed_start_date=shifted_start.isoformat(),
                        proposed_end_date=shifted_end.isoformat(),
                        fit_score=round(avg_s, 1),
                        meets_original_deadline=False,
                        slots=[
                            PlannedAllocationSlot(
                                slot_index=idx,
                                person_id=c.person_id,
                                person_name=c.full_name,
                                role_title=c.role_title,
                                region=c.region,
                                city=c.city,
                                start_date=shifted_start.isoformat(),
                                end_date=shifted_end.isoformat(),
                                allocated_fte=fte,
                                role_in_slot="primary",
                            )
                            for idx, c in zip(slot_ids, chosen_s)
                        ],
                        pros=["Zero handover / continuous team from day 1", f"High avg skill fit ({avg_s:.0f}/100)"],
                        cons=[f"Pushes delivery end date to {shifted_end.isoformat()} (+{shift_weeks} weeks)"],
                    )
                )
                break

        # 5. PLAN B4 — Cross-Region (>= 3h TZ overlap, strictly when work_mode == 'remote_ok' and not already GLOBAL)
        if work_mode == "remote_ok" and str(req["region"] or "") != "GLOBAL":
            xr_cands = match_candidates_for_request(
                conn, request_id, allow_cross_region=True, min_tz_overlap_hours=3.0, limit=25
            )
            xr_full = [c for c in xr_cands if c.availability_status == "full" and c.skill_score >= 40.0]
            if len(xr_full) >= headcount:
                # Pick best cross-region lead(s) + local complementary
                non_local = [c for c in xr_full if c.region != str(req["region"])]
                if non_local:
                    chosen_xr: list[CandidateMatch] = [non_local[0]]
                    for c in xr_full:
                        if len(chosen_xr) >= headcount:
                            break
                        if c.person_id not in {x.person_id for x in chosen_xr}:
                            chosen_xr.append(c)
                    names_xr = " + ".join(f"{c.full_name} ({c.region})" for c in chosen_xr)
                    avg_xr = sum(c.fit_score for c in chosen_xr) / len(chosen_xr)
                    min_tz = min(c.timezone_overlap_hours for c in chosen_xr)
                    plans.append(
                        FeasiblePlanOption(
                            plan_id=f"PLAN_B4_CROSS_REGION_{request_id}",
                            strategy="cross_region",
                            title=f"Plan B4 (Cross-Region Remote, {min_tz:.0f}h overlap) — {names_xr}",
                            rationale_md=(
                                f"Meets exact {req_start.isoformat()} → {req_end.isoformat()} dates with zero relay "
                                f"using cross-region remote staffing ({min_tz:.0f}h daily overlap >= 3h R6 threshold)."
                            ),
                            proposed_start_date=req_start.isoformat(),
                            proposed_end_date=req_end.isoformat(),
                            fit_score=round(avg_xr, 1),
                            meets_original_deadline=True,
                            slots=[
                                PlannedAllocationSlot(
                                    slot_index=idx,
                                    person_id=c.person_id,
                                    person_name=c.full_name,
                                    role_title=c.role_title,
                                    region=c.region,
                                    city=c.city,
                                    start_date=req_start.isoformat(),
                                    end_date=req_end.isoformat(),
                                    allocated_fte=fte,
                                    role_in_slot="primary",
                                )
                                for idx, c in zip(slot_ids, chosen_xr)
                            ],
                            pros=["Hits exact original dates", "Zero mid-project handover", f"Strong skill match ({avg_xr:.0f}/100)"],
                            cons=[f"Cross-region timezone collaboration ({min_tz:.0f}h/day overlap)"],
                        )
                    )

    excluded_declined_names = [
        str(r["full_name"])
        for r in conn.execute(
            """
            SELECT DISTINCT p.full_name
            FROM allocations a
            JOIN people p ON p.id = a.person_id
            WHERE a.request_id = ? AND a.staff_approval_status = 'declined_with_constraint'
            ORDER BY p.full_name ASC
            """,
            (request_id,),
        ).fetchall()
    ]

    is_unfilled = len(plans) == 0
    declined_suffix = (
        f"; excluded declined specialist(s): {', '.join(excluded_declined_names)}"
        if excluded_declined_names
        else ""
    )
    return {
        "request_id": request_id,
        "customer_name": str(req["customer_name"]),
        "kind": kind,
        "headcount_needed": headcount,
        "requested_start_date": req_start.isoformat(),
        "requested_end_date": req_end.isoformat(),
        "excluded_declined_names": excluded_declined_names,
        "is_unfilled": is_unfilled,
        "unfilled_reason": (
            f"0 mathematically viable plans under hard constraints (region={req['region']}, "
            f"work_mode={work_mode}, city={req['city']}, skills={req['skills_summary']}{declined_suffix}). Escalate to Leadership."
            if is_unfilled
            else None
        ),
        "plans": [p.to_dict() for p in plans],
        "candidates": [c.to_dict() for c in local_candidates[:15]],
    }

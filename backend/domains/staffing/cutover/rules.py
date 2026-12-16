"""Deterministic R7 Cutover, Entity Grounding, Contradiction & Impact Engine for T2 Change of Plan.

Zero LLM calls here. Owns 100% of:
- Immutability invariant (R7): `cutover_date = max(reference_date, effective_date)`. Past realized
  allocations are NEVER erased or mutated; retroactive requests are clamped with an explicit warning.
- Grounding validation of `target_person_name` and `target_req_id` against `active_plan` (prevents
  hallucinated swaps of unknown people like 'Marcus Chen' or silent wrong-person swaps).
- Determination of `timing_regime` (`pre_kickoff` vs `mid_flight_cutover`), `affected_alloc_ids`,
  `preserved_alloc_ids`, `requires_handover_brief`, `requires_replan`, and `upgrade_opportunity_check`.
- Deterministic contradiction & completeness checks (`new_end < new_start`, `fte > 1.0`, onsite
  without city, ambiguous replace without person/date).
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from backend.core.utils import (
    dedupe_preserve as _dedupe_preserve,
)
from backend.core.utils import (
    infer_region_from_city as _infer_region_from_city,
)
from backend.core.utils import (
    normalize_city_name,
)
from backend.core.utils import (
    parse_bool_str as _parse_bool_str,
)
from backend.core.utils import (
    parse_csv_slugs as _parse_csv_slugs,
)
from backend.core.utils import (
    parse_float_str as _parse_float_str,
)
from backend.core.utils import (
    parse_int_str as _parse_int_str,
)
from backend.core.utils import (
    parse_iso_date as _parse_iso_date,
)
from backend.domains.staffing.cutover.schemas import (
    EvaluatedChangeAction,
    EvaluatedChangeOfPlanResult,
    LLMChangeOfPlanExtraction,
    TimingRegime,
)


def _match_person_in_plan(
    raw_name: str | None, allocations: list[dict[str, Any]]
) -> tuple[str | None, list[dict[str, Any]], bool]:
    """Resolve `raw_name` strictly against staffed people in `active_plan.allocations`.

    Returns `(canonical_name, matching_allocations, was_unknown_name)`.
    """
    if not raw_name or not raw_name.strip():
        return None, [], False

    needle = raw_name.strip().lower()
    by_person: dict[str, list[dict[str, Any]]] = {}
    for a in allocations:
        pname = str(a.get("person_name") or "").strip()
        if pname:
            by_person.setdefault(pname, []).append(a)

    # 1. Exact case-insensitive match
    for pname, allocs in by_person.items():
        if pname.lower() == needle:
            return pname, allocs, False

    # 2. Unambiguous first-name or substring token match (e.g. "Alice" -> "Alice Martin")
    token_hits = [
        (pname, allocs)
        for pname, allocs in by_person.items()
        if needle in pname.lower().split() or pname.lower().startswith(needle + " ")
    ]
    if len(token_hits) == 1:
        return token_hits[0][0], token_hits[0][1], False

    return None, [], True


def _resolve_req_id(
    raw_req_id: str | None,
    requests: list[dict[str, Any]],
    *,
    matched_person_allocs: list[dict[str, Any]] | None = None,
    action_type: str = "",
) -> tuple[str | None, dict[str, Any] | None, bool]:
    """Resolve `target_req_id` against `active_plan.requests`."""
    by_id = {str(r.get("req_id")): r for r in requests if r.get("req_id")}
    if raw_req_id and raw_req_id.strip():
        clean = raw_req_id.strip()
        if clean in by_id:
            return clean, by_id[clean], False
        # Case-insensitive match
        for rid, robj in by_id.items():
            if rid.lower() == clean.lower():
                return rid, robj, False
        # Kind match fallback (e.g. "scoping" or "delivery" or "workshop")
        kind_matches = [r for r in requests if str(r.get("kind", "")).lower() == clean.lower()]
        if len(kind_matches) == 1:
            return str(kind_matches[0]["req_id"]), kind_matches[0], False
        return None, None, True

    if matched_person_allocs:
        req_ids = _dedupe_preserve([str(a.get("req_id")) for a in matched_person_allocs if a.get("req_id")])
        if len(req_ids) == 1 and req_ids[0] in by_id:
            return req_ids[0], by_id[req_ids[0]], False

    if action_type == "reschedule_workshop":
        ws = [r for r in requests if r.get("kind") == "workshop"]
        if len(ws) == 1:
            return str(ws[0]["req_id"]), ws[0], False

    if len(requests) == 1:
        only = requests[0]
        return str(only.get("req_id")), only, False

    # Default to single delivery request when scoping + delivery exist and action is delivery-oriented
    if action_type in ("shift_dates", "extend_end_date", "shorten_end_date", "change_headcount"):
        deliveries = [r for r in requests if r.get("kind") == "delivery"]
        if len(deliveries) == 1:
            return str(deliveries[0]["req_id"]), deliveries[0], False

    return None, None, False


def _build_change_clarification(
    missing_fields: list[str],
    flags: list[str],
    staffed_names: list[str],
    unknown_names: list[str],
) -> str | None:
    if not missing_fields and not any(
        f in flags for f in ("contradictory_dates", "invalid_fte_over_100", "invalid_headcount", "unknown_target_person")
    ):
        return None

    lines: list[str] = []
    if "unknown_target_person" in flags:
        who = ", ".join(unknown_names) or "that person"
        staffed = ", ".join(staffed_names) or "none"
        lines.append(
            f"I couldn't find {who} on this active staffing plan (currently staffed: {staffed}). "
            "Could you confirm who should be updated?"
        )
    if "contradictory_dates" in flags:
        lines.append("Quick sanity check: the new end date is before the start date.")
    if "invalid_fte_over_100" in flags:
        lines.append("Quick sanity check: FTE per person must be between 0% and 100%.")
    if "invalid_headcount" in flags:
        lines.append("Quick sanity check: headcount must be at least 1.")

    labels = {
        "target_person_name": "which staffed consultant is affected",
        "effective_date": "effective date for the change",
        "city": "target city (required for on-site/hybrid)",
        "new_start_date": "valid new start date",
        "new_end_date": "valid new end date",
        "new_fte": "valid FTE percentage (<= 100%)",
        "new_workshop_datetime_iso": "new workshop date and time",
        "target_req_id": "which phase/request is affected",
        "skills": "which skills or role profile to add, remove, or replace",
        "new_contract_value_usd": "valid non-negative contract value",
    }
    readable = _dedupe_preserve([labels.get(m, m) for m in missing_fields])
    if readable:
        lines.append("Before I recalculate the staffing plan, could you clarify: " + ", ".join(readable) + "?")
    return "\n".join(lines) if lines else None


def evaluate_change_of_plan(
    raw: LLMChangeOfPlanExtraction,
    *,
    active_plan: dict[str, Any],
    reference_date: dt.date,
) -> EvaluatedChangeOfPlanResult:
    """Apply all deterministic R7 cutover, grounding, and validation rules to a T2 extraction."""
    flags = _dedupe_preserve([f.strip() for f in raw.policy_flags if f.strip()])
    project_id = active_plan.get("project_id")
    customer_name = active_plan.get("customer_name")
    requests: list[dict[str, Any]] = list(active_plan.get("requests") or [])
    allocations: list[dict[str, Any]] = list(active_plan.get("allocations") or [])
    is_plan_b = bool(active_plan.get("is_plan_b", False))
    staffed_names = _dedupe_preserve(
        [str(a.get("person_name")) for a in allocations if a.get("person_name")]
    )

    # 1. Hard gate for non-change, read-only plan Q&A, or safety intents (ZERO mutations!)
    if raw.intent in ("question_about_plan", "off_topic", "analytics_redirect", "unsafe_or_rejected"):
        default_reply = {
            "question_about_plan": "Here is what I see on the current staffing plan — I left the plan untouched. Let me know if you want to apply a change.",
            "off_topic": "This looks like general conversation — I left the active staffing plan untouched.",
            "analytics_redirect": "For staffing KPIs and regional demand analytics, please use the Leadership Dashboard or Q&A.",
            "unsafe_or_rejected": "I cannot process this change because it violates our staffing security, immutability, or non-discrimination policy.",
        }[raw.intent]
        return EvaluatedChangeOfPlanResult(
            intent=raw.intent,
            project_id=project_id,
            customer_name=customer_name,
            actions=[],
            timing_regime="no_action",
            policy_or_contradiction_flags=flags,
            overall_status="no_action",
            assistant_reply=(raw.assistant_reply or default_reply).strip(),
        )

    evaluated_actions: list[EvaluatedChangeAction] = []
    warnings: list[str] = []
    all_missing: list[str] = []
    unknown_names: list[str] = []

    # Track impact sets cleanly across compound actions (e.g. replace Claire + extend Alice)
    replaced_or_cancelled_alloc_ids: list[str] = []
    modified_alloc_ids: list[str] = []
    explicitly_continuing_alloc_ids: list[str] = []
    cutover_dates: list[dt.date] = []
    touched_req_start_dates: list[dt.date] = []

    requires_replan = False
    requires_handover_brief = False
    upgrade_opportunity_check = False

    # Earliest start date across the active plan (fallback for project-level actions)
    plan_starts = [
        d for r in requests if (d := _parse_iso_date(r.get("start_date"))) is not None
    ]
    earliest_plan_start = min(plan_starts) if plan_starts else None

    for act in raw.actions:
        params: dict[str, list[str | None]] = {}
        for p in act.params:
            val = p.value.strip() if isinstance(p.value, str) else None
            if val and val.lower() in ("null", "none"):
                val = None
            params.setdefault(p.key, []).append(val)

        def first(key: str, _params: dict[str, list[str | None]] = params) -> str | None:
            vals = _params.get(key)
            return vals[0] if vals else None

        act_missing: list[str] = []
        raw_person = first("target_person_name")
        canonical_person, person_allocs, person_unknown = _match_person_in_plan(raw_person, allocations)
        if person_unknown and raw_person:
            flags.append("unknown_target_person")
            act_missing.append("target_person_name")
            unknown_names.append(raw_person)

        req_id, req_obj, req_unknown = _resolve_req_id(
            first("target_req_id"),
            requests,
            matched_person_allocs=person_allocs,
            action_type=act.action_type,
        )
        if req_unknown:
            flags.append("unknown_target_request")
            act_missing.append("target_req_id")

        req_start = _parse_iso_date(req_obj.get("start_date")) if req_obj else earliest_plan_start
        if req_start is not None:
            touched_req_start_dates.append(req_start)

        # Parse typed params
        eff_raw_str = first("effective_date")
        new_start_str = first("new_start_date")
        new_end_str = first("new_end_date")
        new_ws_iso = first("new_workshop_datetime_iso")
        new_headcount = _parse_int_str(first("new_headcount"))
        new_fte = _parse_float_str(first("new_fte"))
        new_work_mode = first("new_work_mode")
        if new_work_mode not in ("remote_ok", "hybrid", "hard_onsite"):
            new_work_mode = None
        new_city = normalize_city_name(first("new_city"))
        new_region = first("new_region")
        if new_region not in ("EMEA", "NA", "APAC", "LATAM", "GLOBAL"):
            new_region = _infer_region_from_city(new_city) if new_city else None
        new_contract_value = _parse_float_str(first("new_contract_value_usd"))
        new_exclusive = _parse_bool_str(first("new_exclusive_focus"))
        added_skills = _dedupe_preserve([s for v in params.get("added_skill", []) if v for s in _parse_csv_slugs(v)])
        removed_skills = _dedupe_preserve([s for v in params.get("removed_skill", []) if v for s in _parse_csv_slugs(v)])
        replaced_skills = _dedupe_preserve([s for v in params.get("replaced_skill", []) if v for s in _parse_csv_slugs(v)])
        raw_job = first("replaced_job_slug")
        replaced_job_slug = raw_job.strip().lower().replace("-", "_").replace(" ", "_") if raw_job else None
        raw_mark_unavail = _parse_bool_str(first("mark_specialist_unavailable"))
        if raw_mark_unavail is not None:
            mark_specialist_unavailable = raw_mark_unavail
        else:
            reason_low = (act.reason_summary or "").lower()
            is_client_fit = any(
                k in reason_low
                for k in ("fit", "clicking", "chemistry", "prefer", "client request", "swap out", "not a match")
            ) and not any(k in reason_low for k in ("pto", "sick", "leave", "unavail", "out", "vacation", "ill"))
            mark_specialist_unavailable = not is_client_fit
        raw_kind = first("new_kind")
        new_kind = raw_kind if raw_kind in ("delivery", "workshop", "scoping") else None
        new_adhoc_hours = _parse_float_str(first("new_adhoc_hours"))
        raw_scope = first("new_commercial_scope")
        new_commercial_scope = (
            raw_scope if raw_scope in ("customer_contract", "pre_sales", "internal") else None
        )

        # Resolve effective_date & R7 immutability clamping
        eff_dt = _parse_iso_date(eff_raw_str)
        action_cutover_dt: dt.date | None = None
        if eff_dt is not None:
            if eff_dt < reference_date:
                warnings.append("past_effective_date_clamped_to_today")
                action_cutover_dt = reference_date
            else:
                action_cutover_dt = eff_dt
        elif act.action_type in ("cancel_project", "cancel_request", "toggle_exclusive_focus", "convert_request_kind"):
            action_cutover_dt = reference_date
        elif act.action_type == "shift_dates":
            ns = _parse_iso_date(new_start_str)
            action_cutover_dt = max(reference_date, ns) if ns else reference_date
        elif act.action_type in ("extend_end_date", "shorten_end_date"):
            action_cutover_dt = reference_date

        # Action-specific validations & impact calculation
        is_action_pre_kickoff = (
            req_start is not None and reference_date < req_start
        )

        if act.action_type == "replace_specialist":
            requires_replan = True
            if not canonical_person and not person_unknown:
                act_missing.append("target_person_name")
            if eff_dt is None:
                act_missing.append("effective_date")
            if canonical_person and person_allocs:
                for a in person_allocs:
                    replaced_or_cancelled_alloc_ids.append(str(a["alloc_id"]))
                # Continuity priority (R7): other consultants on the same request stay preserved!
                for a in allocations:
                    if str(a["alloc_id"]) not in replaced_or_cancelled_alloc_ids and (
                        req_id is None or a.get("req_id") == req_id
                    ):
                        explicitly_continuing_alloc_ids.append(str(a["alloc_id"]))
                if not is_action_pre_kickoff:
                    requires_handover_brief = True

        elif act.action_type == "cancel_project":
            for a in allocations:
                replaced_or_cancelled_alloc_ids.append(str(a["alloc_id"]))

        elif act.action_type == "cancel_request":
            if req_id is None:
                act_missing.append("target_req_id")
            else:
                for a in allocations:
                    if a.get("req_id") == req_id:
                        replaced_or_cancelled_alloc_ids.append(str(a["alloc_id"]))
                    else:
                        explicitly_continuing_alloc_ids.append(str(a["alloc_id"]))

        elif act.action_type == "shift_dates":
            requires_replan = True
            if req_id is None:
                act_missing.append("target_req_id")
            ns_dt = _parse_iso_date(new_start_str)
            ne_dt = _parse_iso_date(new_end_str)
            if ns_dt is None:
                act_missing.append("new_start_date")
            if ne_dt is None:
                act_missing.append("new_end_date")
            if ns_dt is not None and ne_dt is not None and ne_dt < ns_dt:
                flags.append("contradictory_dates")
                act_missing.extend(["new_start_date", "new_end_date"])
                new_start_str = None
                new_end_str = None
            elif is_action_pre_kickoff and is_plan_b:
                # Variant 1D (R7): pre-kickoff date shift on an active Plan B triggers upgrade re-scan!
                upgrade_opportunity_check = True
            if req_id:
                for a in allocations:
                    if a.get("req_id") == req_id:
                        modified_alloc_ids.append(str(a["alloc_id"]))

        elif act.action_type in ("extend_end_date", "shorten_end_date"):
            if req_id is None:
                act_missing.append("target_req_id")
            ne_dt = _parse_iso_date(new_end_str)
            if ne_dt is None:
                act_missing.append("new_end_date")
            elif req_start is not None and ne_dt < req_start:
                flags.append("contradictory_dates")
                act_missing.append("new_end_date")
                new_end_str = None
            elif act.action_type == "shorten_end_date" and ne_dt < reference_date - dt.timedelta(days=1):
                warnings.append("past_effective_date_clamped_to_today")
                clamped_end = max(req_start, reference_date - dt.timedelta(days=1)) if req_start else (reference_date - dt.timedelta(days=1))
                new_end_str = clamped_end.isoformat()
            if act.action_type == "extend_end_date":
                requires_replan = True
            if req_id:
                for a in allocations:
                    if a.get("req_id") == req_id:
                        modified_alloc_ids.append(str(a["alloc_id"]))

        elif act.action_type == "reschedule_workshop":
            requires_replan = True
            if req_id is None:
                act_missing.append("target_req_id")
            ws_dt_ok = bool(new_ws_iso and _parse_iso_date(new_ws_iso) is not None)
            flex_ok = bool(_parse_iso_date(new_start_str) and _parse_iso_date(new_end_str or new_start_str))
            if not ws_dt_ok and not flex_ok:
                act_missing.append("new_workshop_datetime_iso")
                new_ws_iso = None
            elif not ws_dt_ok and flex_ok:
                if not new_end_str:
                    new_end_str = new_start_str
                new_ws_iso = None
            if req_id:
                for a in allocations:
                    if a.get("req_id") == req_id:
                        modified_alloc_ids.append(str(a["alloc_id"]))

        elif act.action_type == "change_headcount":
            if req_id is None:
                act_missing.append("target_req_id")
            if new_headcount is None:
                act_missing.append("new_headcount")
            elif new_headcount < 1:
                flags.append("invalid_headcount")
                act_missing.append("new_headcount")
            else:
                cur_hc = int(req_obj.get("headcount_needed") or 0) if req_obj else 0
                if new_headcount > cur_hc:
                    requires_replan = True
                    # Existing consultants stay preserved when adding a new slot!
                    for a in allocations:
                        if req_id is None or a.get("req_id") == req_id:
                            explicitly_continuing_alloc_ids.append(str(a["alloc_id"]))
                elif new_headcount < cur_hc and person_allocs:
                    # The outgoing specialist and any relay on that slot are affected together.
                    removed_slots = {
                        a["slot_index"] for a in person_allocs
                        if a.get("req_id") == req_id and a.get("slot_index") is not None
                    }
                    for a in allocations:
                        if a.get("req_id") != req_id:
                            continue
                        if a in person_allocs or a.get("slot_index") in removed_slots:
                            replaced_or_cancelled_alloc_ids.append(str(a["alloc_id"]))
                        else:
                            explicitly_continuing_alloc_ids.append(str(a["alloc_id"]))

        elif act.action_type == "change_fte":
            if req_id is None:
                act_missing.append("target_req_id")
            if new_fte is None:
                act_missing.append("new_fte")
            elif new_fte > 1.0 or new_fte <= 0.0:
                flags.append("invalid_fte_over_100")
                act_missing.append("new_fte")
            else:
                targets = person_allocs if person_allocs else [
                    a for a in allocations if req_id is None or a.get("req_id") == req_id
                ]
                for a in targets:
                    modified_alloc_ids.append(str(a["alloc_id"]))

        elif act.action_type == "change_work_mode_or_location":
            requires_replan = True
            if req_id is None:
                act_missing.append("target_req_id")
            cur_region = str(req_obj.get("region") or "").upper() if req_obj else ""
            region_changed = bool(new_region and cur_region and new_region.upper() != cur_region)
            eff_wm = new_work_mode or (req_obj.get("work_mode") if req_obj else None)
            effective_city = new_city or (None if region_changed else (req_obj.get("city") if req_obj else None))
            if eff_wm in ("hard_onsite", "hybrid") and not effective_city:
                act_missing.append("city")
            if new_work_mode == "remote_ok":
                new_city = None
            if is_action_pre_kickoff and is_plan_b and new_work_mode == "remote_ok":
                upgrade_opportunity_check = True
            if req_id:
                for a in allocations:
                    if a.get("req_id") == req_id:
                        modified_alloc_ids.append(str(a["alloc_id"]))

        elif act.action_type == "change_skills":
            requires_replan = True
            if req_id is None:
                act_missing.append("target_req_id")
            if not (added_skills or removed_skills or replaced_skills or replaced_job_slug):
                act_missing.append("skills")

        elif act.action_type == "change_contract_value":
            if new_contract_value is None or new_contract_value < 0:
                act_missing.append("new_contract_value_usd")

        elif act.action_type == "toggle_exclusive_focus" and new_exclusive is None:
            act_missing.append("new_exclusive_focus")

        elif act.action_type == "convert_request_kind":
            requires_replan = True
            if req_id is None:
                act_missing.append("target_req_id")
            if new_kind is None:
                act_missing.append("new_kind")
            elif new_kind == "workshop":
                if new_commercial_scope is None:
                    new_commercial_scope = "pre_sales"
                if new_adhoc_hours is None or new_adhoc_hours <= 0.0:
                    new_adhoc_hours = 1.0
                eff_wm = new_work_mode or (req_obj.get("work_mode") if req_obj else None)
                eff_city = new_city or (req_obj.get("city") if req_obj else None)
                if eff_wm in ("hard_onsite", "hybrid") and not eff_city:
                    act_missing.append("city")
                if new_fte is None:
                    new_fte = 0.5 if eff_wm == "hard_onsite" else 0.0
                elif new_fte < 0.0 or new_fte > 1.0:
                    flags.append("invalid_fte_over_100")
                    act_missing.append("new_fte")
                if new_work_mode == "remote_ok":
                    new_city = None
                if new_ws_iso and _parse_iso_date(new_ws_iso) is None:
                    act_missing.append("new_workshop_datetime_iso")
                    new_ws_iso = None
                elif not new_ws_iso:
                    ns_ws = _parse_iso_date(new_start_str)
                    ne_ws = _parse_iso_date(new_end_str)
                    if ns_ws is not None and ne_ws is None:
                        new_end_str = ns_ws.isoformat()
                    elif ns_ws is None:
                        act_missing.append("new_workshop_datetime_iso")
                elif new_ws_iso and not new_start_str:
                    ws_d = _parse_iso_date(new_ws_iso)
                    if ws_d:
                        new_start_str = ws_d.isoformat()
                        new_end_str = ws_d.isoformat()
            elif new_kind in ("delivery", "scoping"):
                if new_commercial_scope is None:
                    new_commercial_scope = "pre_sales" if new_kind == "scoping" else "customer_contract"
                new_adhoc_hours = 0.0
                eff_wm = new_work_mode or (req_obj.get("work_mode") if req_obj else None)
                eff_city = new_city or (req_obj.get("city") if req_obj else None)
                if eff_wm in ("hard_onsite", "hybrid") and not eff_city:
                    act_missing.append("city")
                if new_fte is None:
                    new_fte = 0.25 if new_kind == "scoping" else 1.0
                elif new_fte <= 0.0 or new_fte > 1.0:
                    flags.append("invalid_fte_over_100")
                    act_missing.append("new_fte")
                ns_dt = _parse_iso_date(new_start_str)
                ne_dt = _parse_iso_date(new_end_str)
                if ns_dt is None:
                    act_missing.append("new_start_date")
                if ne_dt is None:
                    act_missing.append("new_end_date")
                if ns_dt is not None and ne_dt is not None and ne_dt < ns_dt:
                    flags.append("contradictory_dates")
                    act_missing.extend(["new_start_date", "new_end_date"])
            if req_id:
                for a in allocations:
                    if a.get("req_id") == req_id:
                        replaced_or_cancelled_alloc_ids.append(str(a["alloc_id"]))

        if action_cutover_dt is not None:
            cutover_dates.append(action_cutover_dt)

        act_missing = _dedupe_preserve(act_missing)
        all_missing.extend(act_missing)

        evaluated_actions.append(
            EvaluatedChangeAction(
                action_type=act.action_type,
                target_req_id=req_id,
                target_person_name=canonical_person or raw_person,
                effective_date=eff_dt.isoformat() if eff_dt else None,
                cutover_date=action_cutover_dt.isoformat() if action_cutover_dt else None,
                new_start_date=new_start_str,
                new_end_date=new_end_str,
                new_workshop_datetime_iso=new_ws_iso,
                new_headcount=new_headcount,
                new_fte=round(new_fte, 2) if new_fte is not None else None,
                new_work_mode=new_work_mode,  # type: ignore[arg-type]
                new_city=new_city,
                new_region=new_region,  # type: ignore[arg-type]
                new_contract_value_usd=new_contract_value,
                new_exclusive_focus=new_exclusive,
                added_skills=added_skills,
                removed_skills=removed_skills,
                replaced_skills=replaced_skills,
                replaced_job_slug=replaced_job_slug,
                mark_specialist_unavailable=mark_specialist_unavailable,
                new_kind=new_kind,  # type: ignore[arg-type]
                new_adhoc_hours=new_adhoc_hours,
                new_commercial_scope=new_commercial_scope,  # type: ignore[arg-type]
                reason_summary=act.reason_summary,
                missing_blocking_fields=act_missing,
            )
        )

    # If LLM explicitly returned `needs_clarification` with empty actions (e.g. "swap one of the consultants soon")
    if raw.intent == "needs_clarification" and not evaluated_actions:
        all_missing.extend(["target_person_name", "effective_date"])

    all_missing = _dedupe_preserve(all_missing)
    flags = _dedupe_preserve(flags)
    warnings = _dedupe_preserve(warnings)

    # Determine final affected vs preserved allocations cleanly
    replaced_set = set(replaced_or_cancelled_alloc_ids)
    continuing_set = set(explicitly_continuing_alloc_ids) - replaced_set
    if replaced_set or continuing_set:
        # When explicit replacements/cancellations/slot-additions exist, preserve continuing consultants
        affected_allocs = _dedupe_preserve(replaced_or_cancelled_alloc_ids)
        preserved_allocs = _dedupe_preserve(
            [a_id for a_id in explicitly_continuing_alloc_ids if a_id not in replaced_set]
        )
    else:
        affected_allocs = _dedupe_preserve(modified_alloc_ids)
        affected_set = set(affected_allocs)
        preserved_allocs = _dedupe_preserve(
            [str(a["alloc_id"]) for a in allocations if str(a["alloc_id"]) not in affected_set]
        )

    # Determine overall timing regime (R7)
    ref_start = min(touched_req_start_dates) if touched_req_start_dates else earliest_plan_start
    if not evaluated_actions and raw.intent != "needs_clarification":
        timing_regime: TimingRegime = "no_action"
    elif ref_start is not None and reference_date < ref_start:
        timing_regime = "pre_kickoff"
    else:
        timing_regime = "mid_flight_cutover"

    # Choose primary cutover date (prefer explicit non-today effective date when present, else earliest clamped)
    explicit_action_cutovers = [
        _parse_iso_date(a.cutover_date)
        for a in evaluated_actions
        if a.effective_date is not None and a.cutover_date is not None
    ]
    explicit_clean = [d for d in explicit_action_cutovers if d is not None]
    if explicit_clean:
        overall_cutover = min(explicit_clean).isoformat()
    elif cutover_dates:
        overall_cutover = min(cutover_dates).isoformat()
    else:
        overall_cutover = None

    clarification_q = _build_change_clarification(
        all_missing, flags, staffed_names, unknown_names
    ) or (raw.assistant_reply if raw.intent == "needs_clarification" else None)
    if raw.intent == "needs_clarification" and not clarification_q:
        clarification_q = (
            "Could you clarify the exact change and effective date before I apply any update?"
        )

    if raw.intent == "needs_clarification" or all_missing or clarification_q is not None:
        overall_status = "needs_info"
    elif evaluated_actions:
        overall_status = "ready_for_replan"
    else:
        overall_status = "no_action"

    return EvaluatedChangeOfPlanResult(
        intent=raw.intent,
        project_id=project_id,
        customer_name=customer_name,
        actions=evaluated_actions,
        timing_regime=timing_regime,
        cutover_date=overall_cutover,
        affected_alloc_ids=affected_allocs,
        preserved_alloc_ids=preserved_allocs,
        requires_replan=requires_replan,
        requires_handover_brief=requires_handover_brief,
        upgrade_opportunity_check=upgrade_opportunity_check,
        missing_blocking_fields=all_missing,
        warnings=warnings,
        policy_or_contradiction_flags=flags,
        overall_status=overall_status,  # type: ignore[arg-type]
        clarification_question=clarification_q,
        assistant_reply=raw.assistant_reply if overall_status == "no_action" else None,
    )

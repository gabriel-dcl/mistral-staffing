"""Deterministic Intake Completeness, Defaults, Merge & Contradiction Engine (Rules R1-R3).

Zero LLM calls here. Owns 100% of:
- Compact reference calendar generation for reliable relative date resolution.
- Deterministic preservation/merge with `prior_state` on multi-turn clarifications.
- Canonical skill slug sanitization & weighted job-to-skills expansion.
- Mathematical contradiction detection (`end_date < start_date`, `fte_per_slot > 1.0`, `headcount < 1`).
- Strict adaptive R3 completeness checks per request kind (`workshop` vs `scoping` vs `delivery`).
- One-click editable `assumed_defaults` and grouped, scoped `clarification_question` rendering.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from backend.core.taxonomy import (
    CANONICAL_JOBS_BY_SLUG,
    CANONICAL_LANGUAGES,
    CANONICAL_SKILL_SLUGS,
)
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
    normalize_slug as _normalize_slug,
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
from backend.domains.intake.patch_engine import apply_correction_patch
from backend.domains.intake.schemas import (
    CommercialScope,
    EvaluatedIntakeResult,
    EvaluatedRequest,
    LanguageRequirement,
    LLMExtractedRequest,
    LLMIntakeExtraction,
    RegionCode,
    WorkMode,
)

__all__ = [
    "_dedupe_preserve",
    "_infer_region_from_city",
    "_normalize_slug",
    "_parse_bool_str",
    "_parse_csv_slugs",
    "_parse_float_str",
    "_parse_int_str",
    "_parse_iso_date",
    "apply_correction_patch",
    "build_reference_calendar",
    "evaluate_intake",
    "normalize_city_name",
]

_FIELD_LABELS: dict[str, str] = {
    "start_date": "start date",
    "end_date": "end date",
    "workshop_datetime_iso": "workshop date & time",
    "adhoc_hours": "workshop duration (hours)",
    "region": "region (EMEA / NA / APAC / LATAM)",
    "work_mode": "work mode (remote / hybrid / on-site)",
    "city": "city (required for on-site/hybrid)",
    "skills": "required technical skills",
    "fte_per_slot": "valid FTE per person (must be <= 100%)",
    "headcount_needed": "headcount (>= 1)",
}


def build_reference_calendar(reference_date: dt.date, weeks: int = 8) -> str:
    """Build a compact (~60-token) calendar anchor injected into LLM prompts so relative dates
    (e.g. 'next Monday', 'first Monday of next month') resolve unambiguously without math errors.
    """
    day_name = reference_date.strftime("%A")
    monday_this_week = reference_date - dt.timedelta(days=reference_date.weekday())
    this_week_days = ", ".join(
        f"{(monday_this_week + dt.timedelta(days=i)).strftime('%a %Y-%m-%d')}" for i in range(5)
    )
    next_week_mon = monday_this_week + dt.timedelta(days=7)
    next_week_days = ", ".join(
        f"{(next_week_mon + dt.timedelta(days=i)).strftime('%a %Y-%m-%d')}" for i in range(5)
    )

    if reference_date.month == 12:
        first_next_month = dt.date(reference_date.year + 1, 1, 1)
    else:
        first_next_month = dt.date(reference_date.year, reference_date.month + 1, 1)
    offset_to_mon = (0 - first_next_month.weekday()) % 7
    first_mon_next_month = first_next_month + dt.timedelta(days=offset_to_mon)

    upcoming_mondays = ", ".join(
        (monday_this_week + dt.timedelta(days=7 * w)).strftime("%Y-%m-%d")
        for w in range(1, weeks + 1)
    )
    return (
        f"Reference date (today): {day_name}, {reference_date.isoformat()}\n"
        f"This week (Mon-Fri): {this_week_days}\n"
        f"Next week (Mon-Fri): {next_week_days}\n"
        f"First Monday of next month: {first_mon_next_month.isoformat()}\n"
        f"Upcoming Mondays: {upcoming_mondays}"
    )


def _merge_prior_request(
    extracted: LLMExtractedRequest,
    prior: dict[str, Any] | None,
    *,
    project_exclusive_override: bool | None = None,
) -> LLMExtractedRequest:
    """Fill `None` fields on a full-rewrite extraction from its matching `prior` DB request.

    Used when an extraction runs in full-object mode (instead of atomic T1b patches) so already-known
    fields are never silently dropped, while still clearing stale `city` on region/remote switches.
    """
    if not prior:
        return extracted

    merged_data = extracted.model_dump()
    region_changed = (
        merged_data.get("region") is not None
        and prior.get("region") is not None
        and merged_data.get("region") != prior.get("region")
    )
    switched_to_remote = merged_data.get("work_mode") == "remote_ok"

    preserve_scalar_fields = (
        "commercial_scope",
        "headcount_needed",
        "fte_per_slot",
        "adhoc_hours",
        "start_date",
        "end_date",
        "workshop_datetime_iso",
        "region",
        "city",
        "work_mode",
        "min_seniority",
        "preceded_by_index",
    )
    for field in preserve_scalar_fields:
        if field == "city" and (switched_to_remote or region_changed):
            continue
        if merged_data.get(field) is None and prior.get(field) is not None:
            merged_data[field] = prior[field]

    if switched_to_remote:
        merged_data["city"] = None

    for list_field in ("matched_job_slugs", "primary_skill_slugs", "adjacent_skill_slugs", "emerging_skills"):
        if not merged_data.get(list_field) and prior.get(list_field):
            merged_data[list_field] = list(prior[list_field])

    if merged_data.get("required_languages") is None and prior.get("required_languages"):
        merged_data["required_languages"] = list(prior["required_languages"])

    if merged_data.get("exclusive_focus") is None:
        if project_exclusive_override is False:
            merged_data["exclusive_focus"] = False
        elif prior.get("exclusive_focus") is not None:
            merged_data["exclusive_focus"] = bool(prior["exclusive_focus"])

    return LLMExtractedRequest.model_validate(merged_data)


def _match_prior_requests(
    extracted_reqs: list[LLMExtractedRequest],
    prior_state: dict[str, Any] | None,
    *,
    project_exclusive_override: bool | None = None,
) -> list[LLMExtractedRequest]:
    """Align extracted requests with `prior_state["requests"]` (by index or `kind`) and merge each pair."""
    if not prior_state or not prior_state.get("requests"):
        return extracted_reqs

    prior_reqs: list[dict[str, Any]] = prior_state["requests"]
    if not extracted_reqs:
        return [LLMExtractedRequest.model_validate(p) for p in prior_reqs]

    merged: list[LLMExtractedRequest] = []
    used_prior: set[int] = set()
    for idx, req in enumerate(extracted_reqs):
        prior_match: dict[str, Any] | None = None
        if len(extracted_reqs) == len(prior_reqs):
            prior_match = prior_reqs[idx]
            used_prior.add(idx)
        else:
            for p_idx, p_req in enumerate(prior_reqs):
                if p_idx not in used_prior and p_req.get("kind") == req.kind:
                    prior_match = p_req
                    used_prior.add(p_idx)
                    break
        merged.append(
            _merge_prior_request(
                req, prior_match, project_exclusive_override=project_exclusive_override
            )
        )
    return merged


def _build_grouped_clarification(evaluated_reqs: list[EvaluatedRequest], flags: list[str]) -> str | None:
    """Build a deterministic fallback clarification prompt listing ONLY missing/contradictory blocking fields.

    Groups questions per request in multi-phase projects and appends a transparent summary of any
    `assumed_defaults` (e.g. `headcount_needed=1`, `fte_per_slot=1.0`). Returns None when all requests are ready.
    """
    incomplete = [(i + 1, r) for i, r in enumerate(evaluated_reqs) if r.missing_blocking_fields]
    if not incomplete:
        return None

    lines: list[str] = []
    if "contradictory_dates" in flags:
        lines.append("Quick sanity check: the end date appears to be before the start date.")
    if "invalid_fte_over_100" in flags:
        lines.append("Quick sanity check: FTE per specialist cannot exceed 100% (1.0 FTE).")

    if len(evaluated_reqs) == 1:
        _, req = incomplete[0]
        missing_str = ", ".join(_FIELD_LABELS.get(f, f) for f in req.missing_blocking_fields)
        lines.append(f"Before I match specialists for this {req.kind} request, could you confirm: {missing_str}?")
    else:
        lines.append("Before I launch matching, could you clarify the missing details below?")
        for idx, req in incomplete:
            label_skills = ", ".join(req.primary_skill_slugs[:2] or req.emerging_skills[:2] or [req.kind])
            missing_str = ", ".join(_FIELD_LABELS.get(f, f) for f in req.missing_blocking_fields)
            lines.append(f"- Request #{idx} ({req.kind} · {label_skills}): {missing_str}")

    defaults_summary: list[str] = []
    for idx, req in enumerate(evaluated_reqs, start=1):
        if req.assumed_defaults:
            kv = ", ".join(f"{k}={v}" for k, v in req.assumed_defaults.items())
            prefix = f"#{idx} " if len(evaluated_reqs) > 1 else ""
            defaults_summary.append(f"{prefix}{kv}")
    if defaults_summary:
        lines.append(f"(Assumed defaults unless you edit them: {'; '.join(defaults_summary)}.)")

    return "\n".join(lines)


def _resolve_fte_and_hours(
    req: LLMExtractedRequest,
    *,
    flags: list[str],
    missing: list[str],
    assumed_defaults: dict[str, Any],
) -> tuple[float, float]:
    """Validate and default `fte_per_slot` & `adhoc_hours` according to R2/R3 rules.

    - `workshop`: requires `adhoc_hours > 0`; defaults to `0.0 FTE` remote or `0.5 FTE` for `hard_onsite` (R2).
    - `scoping`: defaults to `0.25 FTE`; `delivery`: defaults to `1.0 FTE`.
    - Flags `invalid_fte_over_100` and blocks readiness if FTE is outside valid bounds.
    """
    adhoc_hours = float(req.adhoc_hours or 0.0)
    raw_fte = req.fte_per_slot
    if req.kind == "workshop":
        if adhoc_hours <= 0.0:
            missing.append("adhoc_hours")
        if raw_fte is None:
            fte = 0.0 if req.work_mode != "hard_onsite" else 0.5
            assumed_defaults["fte_per_slot"] = fte
        elif raw_fte > 1.0 or raw_fte < 0.0:
            flags.append("invalid_fte_over_100")
            missing.append("fte_per_slot")
            fte = 0.0
        else:
            fte = float(raw_fte)
            if req.work_mode == "hard_onsite" and fte == 0.0:
                fte = 0.5
                assumed_defaults["fte_per_slot"] = 0.5
        return fte, adhoc_hours

    if raw_fte is None:
        fte = 0.25 if req.kind == "scoping" else 1.0
        assumed_defaults["fte_per_slot"] = fte
    elif raw_fte > 1.0 or raw_fte <= 0.0:
        flags.append("invalid_fte_over_100")
        missing.append("fte_per_slot")
        fte = 1.0
    else:
        fte = float(raw_fte)
        if req.work_mode == "hard_onsite" and fte == 0.0:
            fte = 0.5
            assumed_defaults["fte_per_slot"] = 0.5
    return fte, adhoc_hours


def _resolve_dates(
    req: LLMExtractedRequest,
    *,
    flags: list[str],
    missing: list[str],
) -> tuple[str | None, str | None, str | None]:
    """Parse and validate ISO dates (R3) for both workshops (exact slot or flexible window) and engagements.

    Flags `contradictory_dates` and marks date fields missing whenever `end_date < start_date`.
    """
    start_str = req.start_date
    end_str = req.end_date
    workshop_dt = req.workshop_datetime_iso

    if req.kind == "workshop":
        if not workshop_dt and not start_str:
            missing.append("workshop_datetime_iso")
        elif workshop_dt:
            parsed_ws = _parse_iso_date(workshop_dt)
            if parsed_ws:
                start_str = parsed_ws.isoformat()
                end_str = parsed_ws.isoformat()
            else:
                workshop_dt = start_str = end_str = None
                missing.append("workshop_datetime_iso")
        elif start_str:
            start_dt = _parse_iso_date(start_str)
            end_dt = _parse_iso_date(end_str) if end_str else start_dt
            if start_dt is None:
                start_str = end_str = None
                missing.append("workshop_datetime_iso")
            elif end_dt is not None and end_dt < start_dt:
                flags.append("contradictory_dates")
                start_str = end_str = None
                missing.append("workshop_datetime_iso")
            else:
                start_str = start_dt.isoformat()
                end_str = (end_dt or start_dt).isoformat()
        return start_str, end_str, workshop_dt

    start_dt = _parse_iso_date(start_str)
    end_dt = _parse_iso_date(end_str)
    if start_dt is None:
        start_str = None
        missing.append("start_date")
    if end_dt is None:
        end_str = None
        missing.append("end_date")
    if start_dt is not None and end_dt is not None and end_dt < start_dt:
        flags.append("contradictory_dates")
        start_str = end_str = None
        missing.extend(["start_date", "end_date"])
    return start_str, end_str, workshop_dt


def _resolve_location_and_work_mode(
    req: LLMExtractedRequest,
    *,
    missing: list[str],
    assumed_defaults: dict[str, Any],
) -> tuple[RegionCode | None, str | None, WorkMode | None]:
    """Normalize `city`, infer `region` from known cities, and enforce R3 location/work_mode completeness.

    - Clears `city` if it conflicts with an explicit `region` or when `work_mode == "remote_ok"`.
    - Workshops default to `remote_ok` when unspecified; `hard_onsite`/`hybrid` require a `city`.
    """
    city = normalize_city_name(req.city)
    region = req.region
    if (region is None or region == "GLOBAL") and city:
        inferred = _infer_region_from_city(city)
        if inferred:
            region = inferred  # type: ignore[assignment]
    elif region is not None and city:
        city_region = _infer_region_from_city(city)
        if city_region and city_region != region:
            city = None

    work_mode = req.work_mode
    if req.kind == "workshop" and work_mode is None:
        work_mode = "remote_ok"
        assumed_defaults["work_mode"] = "remote_ok"

    if work_mode == "remote_ok":
        city = None

    if region is None:
        missing.append("region")
    if work_mode is None:
        missing.append("work_mode")
    if work_mode in ("hard_onsite", "hybrid") and not city:
        missing.append("city")
    return region, city, work_mode


def _resolve_skills_and_jobs(
    req: LLMExtractedRequest,
    *,
    missing: list[str],
    all_hallucinated_slugs: list[str],
) -> tuple[list[str], list[str], dict[str, float], list[str], list[str], list[str]]:
    """Sanitize canonical skills, quarantine hallucinated slugs into `emerging_skills`, and expand jobs into weighted skills.

    Weighting scheme:
    - Both explicit primary skills AND job profiles -> explicit skills get `1.5`, job skills get `0.6 * job_weight`.
    - Job profiles only -> pure `job_weight`; explicit skills only -> `1.0`.
    Blocks readiness (`missing.append("skills")`) if neither canonical nor emerging skills remain.
    """
    valid_explicit_primary: list[str] = []
    valid_adjacent: list[str] = []
    emerging: list[str] = [_normalize_slug(s) for s in req.emerging_skills if s.strip()]

    for slug in req.primary_skill_slugs:
        norm = _normalize_slug(slug)
        if norm in CANONICAL_SKILL_SLUGS:
            valid_explicit_primary.append(norm)
        elif norm in CANONICAL_JOBS_BY_SLUG:
            pass
        elif norm:
            all_hallucinated_slugs.append(norm)
            emerging.append(norm)

    valid_job_slugs = _dedupe_preserve(
        [
            norm_j
            for raw_js in list(req.matched_job_slugs)
            + [_normalize_slug(s) for s in req.primary_skill_slugs if _normalize_slug(s) in CANONICAL_JOBS_BY_SLUG]
            if (norm_j := _normalize_slug(raw_js)) in CANONICAL_JOBS_BY_SLUG
        ]
    )
    valid_explicit_primary = _dedupe_preserve(valid_explicit_primary)

    weighted_skills: dict[str, float] = {}
    if valid_explicit_primary and valid_job_slugs:
        for sk in valid_explicit_primary:
            weighted_skills[sk] = 1.5
        for j_slug in valid_job_slugs:
            for sk, jw in CANONICAL_JOBS_BY_SLUG[j_slug].skills:
                weighted_skills[sk] = max(weighted_skills.get(sk, 0.0), round(jw * 0.6, 2))
    elif valid_job_slugs:
        for j_slug in valid_job_slugs:
            for sk, jw in CANONICAL_JOBS_BY_SLUG[j_slug].skills:
                weighted_skills[sk] = max(weighted_skills.get(sk, 0.0), round(jw, 2))
    else:
        for sk in valid_explicit_primary:
            weighted_skills[sk] = 1.0

    valid_primary = [sk for sk, _ in sorted(weighted_skills.items(), key=lambda kv: -kv[1])]
    for slug in req.adjacent_skill_slugs:
        norm = _normalize_slug(slug)
        if norm in CANONICAL_SKILL_SLUGS:
            if norm not in valid_primary:
                valid_adjacent.append(norm)
        elif norm:
            all_hallucinated_slugs.append(norm)

    valid_adjacent = _dedupe_preserve(valid_adjacent)
    emerging = _dedupe_preserve(emerging)
    if not valid_primary and not emerging:
        missing.append("skills")
    return valid_primary, valid_explicit_primary, weighted_skills, valid_job_slugs, emerging, valid_adjacent


def _normalize_languages(raw_languages: list[LanguageRequirement] | None) -> list[LanguageRequirement]:
    """Filter and deduplicate extracted language requirements against the closed ISO-639-1 catalog."""
    valid_langs: list[LanguageRequirement] = []
    seen_codes: set[str] = set()
    for lang in raw_languages or []:
        code = lang.language_code.strip().lower()[:2]
        if code in CANONICAL_LANGUAGES and code not in seen_codes:
            seen_codes.add(code)
            valid_langs.append(LanguageRequirement(language_code=code, min_level=lang.min_level))
    return valid_langs


def _evaluate_single_request(
    req: LLMExtractedRequest,
    *,
    contract_value_usd: float | None,
    project_exclusive: bool,
    flags: list[str],
    all_hallucinated_slugs: list[str],
) -> EvaluatedRequest:
    """Validate one `LLMExtractedRequest` end-to-end (R2/R3/R8) and produce an `EvaluatedRequest`.

    Enforces `pre_sales` scope on `workshop`/`scoping` (R8), resolves headcount/FTE/dates/location/skills/languages,
    attaches non-blocking warnings (e.g. missing contract value), and sets `status` to `ready` or `needs_info`.
    """
    missing: list[str] = []
    assumed_defaults: dict[str, Any] = {}
    warnings: list[str] = []

    if req.commercial_scope == "internal":
        commercial_scope: CommercialScope = "internal"
    elif req.kind in ("workshop", "scoping"):
        commercial_scope = "pre_sales"
    elif req.commercial_scope is not None:
        commercial_scope = req.commercial_scope
    else:
        commercial_scope = "customer_contract"

    headcount = req.headcount_needed
    if headcount is None:
        headcount = 1
        assumed_defaults["headcount_needed"] = 1
    elif headcount < 1:
        flags.append("invalid_headcount")
        missing.append("headcount_needed")
        headcount = 1

    fte, adhoc_hours = _resolve_fte_and_hours(req, flags=flags, missing=missing, assumed_defaults=assumed_defaults)
    start_str, end_str, workshop_dt = _resolve_dates(req, flags=flags, missing=missing)
    region, city, work_mode = _resolve_location_and_work_mode(req, missing=missing, assumed_defaults=assumed_defaults)
    (
        valid_primary,
        valid_explicit_primary,
        weighted_skills,
        valid_job_slugs,
        emerging,
        valid_adjacent,
    ) = _resolve_skills_and_jobs(req, missing=missing, all_hallucinated_slugs=all_hallucinated_slugs)
    valid_langs = _normalize_languages(req.required_languages)

    if commercial_scope == "customer_contract" and contract_value_usd is None:
        warnings.append("contract_value_missing")
    if req.kind == "delivery" and req.min_seniority is None:
        warnings.append("min_seniority_unspecified")

    missing = _dedupe_preserve(missing)
    return EvaluatedRequest(
        kind=req.kind,
        commercial_scope=commercial_scope,
        status="ready" if not missing else "needs_info",
        headcount_needed=headcount,
        fte_per_slot=round(max(0.0, min(1.0, fte)), 2),
        adhoc_hours=round(max(0.0, adhoc_hours), 2),
        start_date=start_str,
        end_date=end_str,
        workshop_datetime_iso=workshop_dt,
        region=region,
        city=city,
        work_mode=work_mode,
        min_seniority=req.min_seniority,
        required_languages=valid_langs,
        exclusive_focus=(
            bool(req.exclusive_focus) if req.exclusive_focus is not None else project_exclusive
        ),
        preceded_by_index=req.preceded_by_index,
        primary_skill_slugs=valid_primary,
        explicit_primary_skill_slugs=valid_explicit_primary,
        weighted_skills=weighted_skills,
        expanded_from_jobs=valid_job_slugs,
        emerging_skills=emerging,
        adjacent_skill_slugs=valid_adjacent,
        bio_keywords=_dedupe_preserve([k.strip().lower() for k in req.bio_keywords if k.strip()])[:8],
        missing_blocking_fields=missing,
        assumed_defaults=assumed_defaults,
        non_blocking_warnings=warnings,
    )


def _normalize_composite_phase_ordering(
    evaluated_reqs: list[EvaluatedRequest],
    *,
    is_initial_turn: bool,
) -> list[EvaluatedRequest]:
    """Enforce chronological `workshop -> scoping -> delivery` ordering, auto-link `preceded_by_index`,
    and on initial turns let an incomplete `scoping` inherit shared region/work_mode/skills from its `delivery` (R1).
    """
    if len(evaluated_reqs) <= 1:
        return evaluated_reqs
    has_scoping_or_ws = any(r.kind in ("workshop", "scoping") for r in evaluated_reqs)
    has_delivery = any(r.kind == "delivery" for r in evaluated_reqs)
    if not (has_scoping_or_ws and has_delivery):
        return evaluated_reqs

    kind_rank = {"workshop": 0, "scoping": 1, "delivery": 2}
    ranks = [kind_rank[r.kind] for r in evaluated_reqs]
    if ranks != sorted(ranks):
        indexed = sorted(enumerate(evaluated_reqs), key=lambda pair: (kind_rank[pair[1].kind], pair[0]))
        old_to_new = {old_i: new_i for new_i, (old_i, _) in enumerate(indexed)}
        evaluated_reqs = [r for _, r in indexed]
        for r in evaluated_reqs:
            if r.preceded_by_index is not None and r.preceded_by_index in old_to_new:
                r.preceded_by_index = old_to_new[r.preceded_by_index]

    scoping_indices = [i for i, r in enumerate(evaluated_reqs) if r.kind == "scoping"]
    ws_indices = [i for i, r in enumerate(evaluated_reqs) if r.kind == "workshop"]
    for r in evaluated_reqs:
        if r.kind == "scoping" and r.preceded_by_index is None and ws_indices:
            r.preceded_by_index = ws_indices[0]
        elif r.kind == "delivery" and r.preceded_by_index is None:
            if scoping_indices:
                r.preceded_by_index = scoping_indices[-1]
            elif ws_indices:
                r.preceded_by_index = ws_indices[-1]

    if is_initial_turn:
        for deliv in evaluated_reqs:
            if deliv.kind != "delivery" or deliv.preceded_by_index is None:
                continue
            sc_idx = deliv.preceded_by_index
            if not (0 <= sc_idx < len(evaluated_reqs)):
                continue
            sc = evaluated_reqs[sc_idx]
            if sc.kind != "scoping":
                continue
            changed = False
            if sc.region is None and deliv.region is not None:
                sc.region = deliv.region
                changed = True
            if sc.work_mode is None and deliv.work_mode is not None:
                sc.work_mode = deliv.work_mode
                if deliv.work_mode in ("hard_onsite", "hybrid") and sc.city is None and deliv.city:
                    sc.city = deliv.city
                changed = True
            elif sc.work_mode in ("hard_onsite", "hybrid") and sc.city is None and deliv.city:
                sc.city = deliv.city
                changed = True
            if not sc.primary_skill_slugs and not sc.emerging_skills and deliv.primary_skill_slugs:
                sc.primary_skill_slugs = list(deliv.primary_skill_slugs)
                sc.explicit_primary_skill_slugs = list(deliv.explicit_primary_skill_slugs)
                sc.weighted_skills = dict(deliv.weighted_skills)
                sc.expanded_from_jobs = list(deliv.expanded_from_jobs)
                changed = True
            if not sc.required_languages and deliv.required_languages:
                sc.required_languages = list(deliv.required_languages)
            if changed:
                new_missing = [
                    m
                    for m in sc.missing_blocking_fields
                    if not (
                        (m == "region" and sc.region is not None)
                        or (m == "work_mode" and sc.work_mode is not None)
                        or (m == "city" and (sc.city is not None or sc.work_mode == "remote_ok"))
                        or (m == "skills" and (sc.primary_skill_slugs or sc.emerging_skills))
                    )
                ]
                sc.missing_blocking_fields = new_missing
                sc.status = "ready" if not new_missing else "needs_info"

    return evaluated_reqs


def evaluate_intake(
    raw: LLMIntakeExtraction,
    *,
    prior_state: dict[str, Any] | None = None,
) -> EvaluatedIntakeResult:
    """Main deterministic gate (R1–R3, R8) converting a raw LLM extraction into an `EvaluatedIntakeResult`.

    1. Short-circuits read-only/rejected intents (`question_about_request`, `off_topic`, `analytics_redirect`,
       `unsafe_or_rejected`) as `overall_status="no_action"`.
    2. Merges project/request fields with `prior_state` (when present) and evaluates each request individually.
    3. Normalizes composite phase ordering & R1 inheritance (`workshop -> scoping -> delivery`).
    4. Computes aggregate `overall_status` (`ready` | `partial_ready` | `needs_info` | `cancelled` | `no_action`)
       and generates the grouped clarification question for any missing blocking fields.
    """
    flags = _dedupe_preserve([f.strip() for f in raw.policy_flags if f.strip()])

    if raw.intent in ("question_about_request", "off_topic", "analytics_redirect", "unsafe_or_rejected"):
        default_reply = {
            "question_about_request": "I didn't modify your current staffing request. Let me know if you'd like to update any details or launch matching.",
            "off_topic": "This looks like a general message rather than a staffing request — I didn't create any request.",
            "analytics_redirect": "For staffing KPIs and regional demand analytics, please use the Leadership Dashboard or Leadership Q&A.",
            "unsafe_or_rejected": "I cannot process this request because it violates our staffing security or non-discrimination policy.",
        }[raw.intent]
        is_qa = raw.intent == "question_about_request"
        return EvaluatedIntakeResult(
            intent=raw.intent,
            customer_name=raw.customer_name if is_qa else None,
            project_title=raw.project_title if is_qa else None,
            contract_value_usd=raw.contract_value_usd if is_qa else None,
            exclusive_focus=False,
            requests=[],
            policy_or_contradiction_flags=flags,
            raw_hallucinated_slugs=[],
            overall_status="no_action",
            clarification_question=None,
            assistant_reply=(raw.assistant_reply or default_reply).strip(),
        )

    customer_name = raw.customer_name or (prior_state.get("customer_name") if prior_state else None)
    project_title = raw.project_title or (prior_state.get("project_title") if prior_state else None)
    contract_value_usd = (
        raw.contract_value_usd
        if raw.contract_value_usd is not None
        else (prior_state.get("contract_value_usd") if prior_state else None)
    )
    if raw.exclusive_focus is False:
        project_exclusive = False
    elif raw.exclusive_focus is True:
        project_exclusive = True
    else:
        prior_ex = bool(prior_state.get("exclusive_focus", False)) if prior_state else False
        all_explicit_false = bool(raw.requests) and all(r.exclusive_focus is False for r in raw.requests)
        project_exclusive = False if all_explicit_false else prior_ex

    merged_reqs = _match_prior_requests(
        raw.requests, prior_state, project_exclusive_override=raw.exclusive_focus
    )
    all_hallucinated_slugs: list[str] = []
    evaluated_reqs = [
        _evaluate_single_request(
            req,
            contract_value_usd=contract_value_usd,
            project_exclusive=project_exclusive,
            flags=flags,
            all_hallucinated_slugs=all_hallucinated_slugs,
        )
        for req in merged_reqs
    ]
    evaluated_reqs = _normalize_composite_phase_ordering(
        evaluated_reqs, is_initial_turn=prior_state is None
    )

    flags = _dedupe_preserve(flags)
    all_hallucinated_slugs = _dedupe_preserve(all_hallucinated_slugs)

    ready_count = sum(1 for r in evaluated_reqs if r.status == "ready")
    needs_count = sum(1 for r in evaluated_reqs if r.status == "needs_info")
    if not evaluated_reqs:
        overall_status = "cancelled" if "all_requests_cancelled" in flags else "no_action"
    elif needs_count == 0:
        overall_status = "ready"
    elif ready_count > 0:
        overall_status = "partial_ready"
    else:
        overall_status = "needs_info"

    resolved_intent = (
        "clarification_reply"
        if prior_state is not None and raw.intent == "staffing_request"
        else raw.intent
    )
    return EvaluatedIntakeResult(
        intent=resolved_intent,
        customer_name=customer_name,
        project_title=project_title,
        contract_value_usd=contract_value_usd,
        exclusive_focus=project_exclusive or any(r.exclusive_focus for r in evaluated_reqs),
        requests=evaluated_reqs,
        policy_or_contradiction_flags=flags,
        raw_hallucinated_slugs=all_hallucinated_slugs,
        overall_status=overall_status,  # type: ignore[arg-type]
        clarification_question=_build_grouped_clarification(evaluated_reqs, flags),
        assistant_reply=None,
    )

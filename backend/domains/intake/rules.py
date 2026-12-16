"""Deterministic Intake Completeness, Defaults, Merge & Contradiction Engine (Rules R1-R3).

Zero LLM calls here. Owns 100% of:
- Compact reference calendar generation for reliable relative date resolution.
- Deterministic preservation/merge with `prior_state` on multi-turn clarifications.
- Canonical skill slug sanitization (preventing FK crashes while surfacing raw hallucinations).
- Mathematical contradiction detection (`end_date < start_date`, `fte_per_slot > 1.0`, `headcount < 1`).
- Strict adaptive R3 completeness checks per request kind (`workshop` vs `scoping` vs `delivery`).
- One-click editable `assumed_defaults` and grouped, scoped `clarification_question` rendering.
"""

from __future__ import annotations

import copy
import datetime as dt
import re
from typing import Any

from backend.core.taxonomy import (
    CANONICAL_JOBS_BY_SLUG,
    CANONICAL_LANGUAGES,
    CANONICAL_SKILL_SLUGS,
)
from backend.domains.intake.schemas import (
    CommercialScope,
    EvaluatedIntakeResult,
    EvaluatedRequest,
    LanguageRequirement,
    LLMCorrectionPatch,
    LLMExtractedRequest,
    LLMIntakeExtraction,
)

_CITY_TO_REGION: dict[str, str] = {
    "paris": "EMEA",
    "lyon": "EMEA",
    "london": "EMEA",
    "londres": "EMEA",
    "milan": "EMEA",
    "milano": "EMEA",
    "berlin": "EMEA",
    "munich": "EMEA",
    "basel": "EMEA",
    "bâle": "EMEA",
    "zurich": "EMEA",
    "amsterdam": "EMEA",
    "madrid": "EMEA",
    "dublin": "EMEA",
    "stockholm": "EMEA",
    "brussels": "EMEA",
    "new york": "NA",
    "nyc": "NA",
    "san francisco": "NA",
    "boston": "NA",
    "chicago": "NA",
    "toronto": "NA",
    "seattle": "NA",
    "austin": "NA",
    "tokyo": "APAC",
    "singapore": "APAC",
    "sydney": "APAC",
    "seoul": "APAC",
    "bengaluru": "APAC",
    "bangalore": "APAC",
    "sao paulo": "LATAM",
    "são paulo": "LATAM",
    "mexico city": "LATAM",
    "bogota": "LATAM",
    "buenos aires": "LATAM",
    "santiago": "LATAM",
}

_CITY_ALIASES: dict[str, str] = {
    "münchen": "Munich",
    "munchen": "Munich",
    "londres": "London",
    "singapour": "Singapore",
    "milano": "Milan",
    "séoul": "Seoul",
    "sao paulo": "São Paulo",
    "são paulo": "São Paulo",
    "genève": "Geneva",
    "geneve": "Geneva",
    "zürich": "Zurich",
    "bruxelles": "Brussels",
    "francfort": "Frankfurt",
    "köln": "Cologne",
    "koln": "Cologne",
    "warszawa": "Warsaw",
    "varsovie": "Warsaw",
    "nyc": "New York",
    "new york city": "New York",
    "sf": "San Francisco",
    "bay area": "San Francisco",
    "cdmx": "Mexico City",
    "mexico": "Mexico City",
    "tokio": "Tokyo",
    "tóquio": "Tokyo",
    "pékin": "Beijing",
    "pekin": "Beijing",
    "bâle": "Basel",
    "bale": "Basel",
}


def normalize_city_name(raw_city: str | None) -> str | None:
    """Canonicalize localized/abbreviated city spellings (e.g. München -> Munich, Londres -> London)."""
    if not raw_city or not raw_city.strip():
        return None
    cleaned = raw_city.strip()
    return _CITY_ALIASES.get(cleaned.lower(), cleaned)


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
    """Compact ~60-token calendar anchor so small LLMs resolve relative dates reliably."""
    day_name = reference_date.strftime("%A")
    # Anchor the current week's Mon-Fri and the next `weeks` Mondays
    monday_this_week = reference_date - dt.timedelta(days=reference_date.weekday())
    this_week_days = ", ".join(
        f"{(monday_this_week + dt.timedelta(days=i)).strftime('%a %Y-%m-%d')}" for i in range(5)
    )
    next_week_mon = monday_this_week + dt.timedelta(days=7)
    next_week_days = ", ".join(
        f"{(next_week_mon + dt.timedelta(days=i)).strftime('%a %Y-%m-%d')}" for i in range(5)
    )

    # First Monday of next month (common staffing anchor)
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


def _parse_iso_date(val: str | None) -> dt.date | None:
    if not val:
        return None
    try:
        return dt.date.fromisoformat(val.strip()[:10])
    except ValueError:
        return None


def _normalize_slug(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", raw.strip().lower()).strip("_")
    return cleaned


def _dedupe_preserve(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _infer_region_from_city(city: str | None) -> str | None:
    if not city:
        return None
    return _CITY_TO_REGION.get(city.strip().lower())


def _merge_prior_request(
    extracted: LLMExtractedRequest,
    prior: dict[str, Any] | None,
    *,
    project_exclusive_override: bool | None = None,
) -> LLMExtractedRequest:
    """Protect already-known fields from being accidentally dropped during multi-turn rewrite,
    while respecting explicit constraint removals (remote_ok, region change, tri-state flags)."""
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

    if not merged_data.get("matched_job_slugs") and prior.get("matched_job_slugs"):
        merged_data["matched_job_slugs"] = list(prior["matched_job_slugs"])
    if not merged_data.get("primary_skill_slugs") and prior.get("primary_skill_slugs"):
        merged_data["primary_skill_slugs"] = list(prior["primary_skill_slugs"])
    if not merged_data.get("adjacent_skill_slugs") and prior.get("adjacent_skill_slugs"):
        merged_data["adjacent_skill_slugs"] = list(prior["adjacent_skill_slugs"])
    if not merged_data.get("emerging_skills") and prior.get("emerging_skills"):
        merged_data["emerging_skills"] = list(prior["emerging_skills"])

    # Tri-state required_languages: None = preserve prior; [] = explicitly cleared
    if merged_data.get("required_languages") is None and prior.get("required_languages"):
        merged_data["required_languages"] = list(prior["required_languages"])

    # Tri-state exclusive_focus: None = preserve prior unless project explicitly turned it off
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
    if not prior_state or not prior_state.get("requests"):
        return extracted_reqs

    prior_reqs: list[dict[str, Any]] = prior_state["requests"]
    if not extracted_reqs:
        return [LLMExtractedRequest.model_validate(p) for p in prior_reqs]

    # Match by index when counts match, otherwise align by kind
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


def _parse_bool_str(val: str | None) -> bool | None:
    if val is None:
        return None
    low = val.strip().lower()
    if low in ("true", "1", "yes", "on"):
        return True
    if low in ("false", "0", "no", "off"):
        return False
    return None


def _parse_float_str(val: str | None) -> float | None:
    if val is None:
        return None
    cleaned = val.strip().replace(",", "").replace("$", "").replace("€", "").lower()
    if not cleaned:
        return None
    is_pct = cleaned.endswith("%")
    if is_pct:
        cleaned = cleaned[:-1].strip()
    multiplier = 1.0
    if cleaned.endswith("k"):
        multiplier = 1_000.0
        cleaned = cleaned[:-1].strip()
    elif cleaned.endswith("m"):
        multiplier = 1_000_000.0
        cleaned = cleaned[:-1].strip()
    try:
        num = float(cleaned) * multiplier
        return num / 100.0 if is_pct else num
    except ValueError:
        return None


def _parse_int_str(val: str | None) -> int | None:
    f = _parse_float_str(val)
    return round(f) if f is not None else None


def _parse_csv_slugs(val: str | None) -> list[str]:
    if not val:
        return []
    cleaned = val.strip().strip("[]")
    parts = [p.strip().strip("'\"") for p in re.split(r"[,;]+", cleaned) if p.strip()]
    return [p for p in parts if p]


def apply_correction_patch(
    prior_state: dict[str, Any],
    patch: LLMCorrectionPatch,
) -> LLMIntakeExtraction:
    """Deterministically apply an order-independent `LLMCorrectionPatch` (`operations` list)
    onto authoritative `prior_state`.

    Guarantees that untouched fields (including manual UI edits in DB) are NEVER dropped or
    accidentally reverted to older Slack messages, while avoiding FSM key-ordering bugs.
    """
    if patch.intent in ("question_about_request", "off_topic", "analytics_redirect", "unsafe_or_rejected"):
        is_qa = patch.intent == "question_about_request"
        return LLMIntakeExtraction(
            intent=patch.intent,
            customer_name=prior_state.get("customer_name") if is_qa else None,
            project_title=prior_state.get("project_title") if is_qa else None,
            contract_value_usd=prior_state.get("contract_value_usd") if is_qa else None,
            exclusive_focus=False,
            requests=[],
            policy_flags=list(patch.policy_flags),
            assistant_reply=patch.assistant_reply,
        )

    customer_name = prior_state.get("customer_name")
    project_title = prior_state.get("project_title")
    contract_value_usd = prior_state.get("contract_value_usd")
    project_exclusive: bool | None = bool(prior_state.get("exclusive_focus", False))

    reqs: list[dict[str, Any]] = [copy.deepcopy(r) for r in prior_state.get("requests", [])]

    # Track explicit city, FTE, & scope targets in this same batch so operations are 100% order-independent
    explicit_city_targets: set[int] = set()
    explicit_fte_targets: set[int] = set()
    explicit_scope_targets: set[int] = set()
    explicit_jobs_targets: set[int] = set()
    for op in patch.operations:
        if op.field == "city" and op.value is not None and op.value.strip():
            if op.target_index is None:
                explicit_city_targets.update(range(len(reqs)))
            elif 0 <= op.target_index < len(reqs):
                explicit_city_targets.add(op.target_index)
        elif op.field == "fte_per_slot" and op.value is not None and op.value.strip():
            if op.target_index is None:
                explicit_fte_targets.update(range(len(reqs)))
            elif 0 <= op.target_index < len(reqs):
                explicit_fte_targets.add(op.target_index)
        elif op.field == "commercial_scope" and op.value is not None and op.value.strip():
            if op.target_index is None:
                explicit_scope_targets.update(range(len(reqs)))
            elif 0 <= op.target_index < len(reqs):
                explicit_scope_targets.add(op.target_index)
        elif op.field == "replace_jobs":
            if op.target_index is None:
                explicit_jobs_targets.update(range(len(reqs)))
            elif 0 <= op.target_index < len(reqs):
                explicit_jobs_targets.add(op.target_index)

    # 1. Apply atomic operations using ORIGINAL 0-based indices (before any deletions!)
    for op in patch.operations:
        raw_val = op.value.strip() if isinstance(op.value, str) else None
        if raw_val and raw_val.lower() in ("null", "none"):
            raw_val = None

        # Project-level fields
        if op.field == "customer_name":
            if raw_val:
                customer_name = raw_val
            continue
        if op.field == "project_title":
            project_title = raw_val
            continue
        if op.field == "contract_value_usd":
            parsed_money = _parse_float_str(raw_val)
            if parsed_money is not None:
                contract_value_usd = parsed_money
            continue

        if op.target_index is None:
            targets = list(range(len(reqs)))
        elif 0 <= op.target_index < len(reqs):
            targets = [op.target_index]
        else:
            targets = []

        if op.field == "exclusive_focus":
            parsed_bool = _parse_bool_str(raw_val)
            if parsed_bool is not None:
                if op.target_index is None:
                    project_exclusive = parsed_bool
                elif parsed_bool is False and len(reqs) == 1:
                    project_exclusive = False
                for t_idx in targets:
                    reqs[t_idx]["exclusive_focus"] = parsed_bool
            continue

        for t_idx in targets:
            r = reqs[t_idx]
            f = op.field
            if f == "kind" and raw_val in ("workshop", "scoping", "delivery"):
                old_kind = r.get("kind")
                r["kind"] = raw_val
                if raw_val != old_kind:
                    if raw_val in ("workshop", "scoping"):
                        if t_idx not in explicit_scope_targets and r.get("commercial_scope") == "customer_contract":
                            r["commercial_scope"] = "pre_sales"
                        if t_idx not in explicit_fte_targets and r.get("fte_per_slot") == 1.0:
                            r["fte_per_slot"] = None
                    elif raw_val == "delivery" and t_idx not in explicit_fte_targets and r.get("fte_per_slot") == 0.0:
                        r["fte_per_slot"] = None
            elif f == "commercial_scope" and raw_val in ("customer_contract", "pre_sales", "internal"):
                r["commercial_scope"] = raw_val
            elif f == "headcount_needed":
                hc = _parse_int_str(raw_val)
                if hc is not None:
                    r["headcount_needed"] = hc
            elif f == "fte_per_slot":
                fte = _parse_float_str(raw_val)
                if fte is not None:
                    r["fte_per_slot"] = fte
            elif f == "adhoc_hours":
                hrs = _parse_float_str(raw_val)
                if hrs is not None:
                    r["adhoc_hours"] = hrs
            elif f in ("start_date", "end_date", "workshop_datetime_iso"):
                r[f] = raw_val
            elif f == "region" and raw_val in ("EMEA", "NA", "APAC", "LATAM", "GLOBAL"):
                if raw_val == "GLOBAL" or (
                    r.get("region") is not None and raw_val != r.get("region") and t_idx not in explicit_city_targets
                ):
                    r["city"] = None
                r["region"] = raw_val
            elif f == "work_mode" and raw_val in ("remote_ok", "hybrid", "hard_onsite"):
                r["work_mode"] = raw_val
                if raw_val == "remote_ok":
                    r["city"] = None
                    if r.get("kind") == "workshop" and r.get("fte_per_slot") == 0.5:
                        r["fte_per_slot"] = 0.0
                elif raw_val == "hard_onsite" and r.get("kind") == "workshop" and r.get("fte_per_slot") in (None, 0, 0.0):
                    r["fte_per_slot"] = 0.5
            elif f == "city":
                r["city"] = raw_val
            elif f == "min_seniority":
                if raw_val is None:
                    r["min_seniority"] = None
                elif raw_val.lower() in ("mid", "senior", "staff", "principal"):
                    r["min_seniority"] = raw_val.lower()
            elif f == "clear_languages":
                r["required_languages"] = []
            elif f == "remove_language" and raw_val:
                _lang_alias = {"german": "de", "deutsch": "de", "french": "fr", "français": "fr", "japanese": "ja", "japonais": "ja", "spanish": "es", "espagnol": "es", "italian": "it", "portuguese": "pt", "chinese": "zh", "korean": "ko", "dutch": "nl", "english": "en"}
                drop_codes = {
                    _lang_alias.get(c.strip().lower().split(":")[0], c.strip().lower()[:2])
                    for c in _parse_csv_slugs(raw_val)
                }
                r["required_languages"] = [
                    lang
                    for lang in (r.get("required_languages") or [])
                    if (lang.get("language_code") or "").strip().lower()[:2] not in drop_codes
                ]
            elif f == "add_language" and raw_val:
                cur_langs = list(r.get("required_languages") or [])
                by_code = {
                    (lang.get("language_code") or "").strip().lower()[:2]: lang for lang in cur_langs
                }
                for item in _parse_csv_slugs(raw_val):
                    parts = [p.strip().lower() for p in item.split(":")]
                    code = parts[0][:2]
                    level = parts[1] if len(parts) > 1 and parts[1] in ("conversational", "fluent", "native") else "fluent"
                    if code:
                        by_code[code] = {"language_code": code, "min_level": level}
                r["required_languages"] = list(by_code.values())
            elif f == "add_primary_skill" and raw_val:
                r["primary_skill_slugs"] = _dedupe_preserve(
                    list(r.get("primary_skill_slugs") or []) + _parse_csv_slugs(raw_val)
                )
            elif f == "remove_primary_skill" and raw_val:
                drop_sk = {_normalize_slug(s) for s in _parse_csv_slugs(raw_val)}
                r["primary_skill_slugs"] = [
                    s for s in (r.get("primary_skill_slugs") or []) if _normalize_slug(s) not in drop_sk
                ]
            elif f == "replace_primary_skills" and raw_val:
                r["primary_skill_slugs"] = _dedupe_preserve(_parse_csv_slugs(raw_val))
                r["emerging_skills"] = []
                if t_idx not in explicit_jobs_targets:
                    r["matched_job_slugs"] = []
            elif f == "replace_jobs":
                r["matched_job_slugs"] = _dedupe_preserve(_parse_csv_slugs(raw_val)) if raw_val else []
                if raw_val:
                    r["emerging_skills"] = []
            elif f == "add_emerging_skill" and raw_val:
                r["emerging_skills"] = _dedupe_preserve(
                    list(r.get("emerging_skills") or []) + _parse_csv_slugs(raw_val)
                )
            elif f == "add_adjacent_skill" and raw_val:
                r["adjacent_skill_slugs"] = _dedupe_preserve(
                    list(r.get("adjacent_skill_slugs") or []) + _parse_csv_slugs(raw_val)
                )
            elif f == "add_bio_keyword" and raw_val:
                r["bio_keywords"] = _dedupe_preserve(
                    list(r.get("bio_keywords") or []) + _parse_csv_slugs(raw_val)
                )

    # 2. Remove explicitly dropped request indices
    remove_set = {i for i in patch.remove_request_indices if 0 <= i < len(reqs)}
    had_prior_reqs = len(reqs) > 0
    if remove_set:
        reqs = [r for idx, r in enumerate(reqs) if idx not in remove_set]
        for r in reqs:
            r["preceded_by_index"] = None

    # 3. Convert surviving prior requests back into LLMExtractedRequest + append newly added requests
    valid_fields = set(LLMExtractedRequest.model_fields.keys())
    extracted_reqs: list[LLMExtractedRequest] = []
    for r in reqs:
        clean = {k: v for k, v in r.items() if k in valid_fields}
        extracted_reqs.append(LLMExtractedRequest.model_validate(clean))
    extracted_reqs.extend(patch.add_requests)

    flags_out = list(patch.policy_flags)
    if had_prior_reqs and remove_set and not extracted_reqs:
        flags_out.append("all_requests_cancelled")
    elif had_prior_reqs and not patch.operations and not remove_set and not patch.add_requests:
        flags_out.append("no_op_confirmation")

    final_intent = "clarification_reply" if patch.intent == "staffing_request" else patch.intent
    return LLMIntakeExtraction(
        intent=final_intent,
        customer_name=customer_name,
        project_title=project_title,
        contract_value_usd=contract_value_usd,
        exclusive_focus=project_exclusive,
        requests=extracted_reqs,
        policy_flags=flags_out,
        assistant_reply=patch.assistant_reply,
    )


def _build_grouped_clarification(evaluated_reqs: list[EvaluatedRequest], flags: list[str]) -> str | None:
    """Render one concise, scoped clarification question asking ONLY for real missing/contradictory fields."""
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

    # Surface 1-click editable assumed defaults transparently (R3)
    defaults_summary: list[str] = []
    for idx, req in enumerate(evaluated_reqs, start=1):
        if req.assumed_defaults:
            kv = ", ".join(f"{k}={v}" for k, v in req.assumed_defaults.items())
            prefix = f"#{idx} " if len(evaluated_reqs) > 1 else ""
            defaults_summary.append(f"{prefix}{kv}")
    if defaults_summary:
        lines.append(f"(Assumed defaults unless you edit them: {'; '.join(defaults_summary)}.)")

    return "\n".join(lines)


def evaluate_intake(
    raw: LLMIntakeExtraction,
    *,
    prior_state: dict[str, Any] | None = None,
) -> EvaluatedIntakeResult:
    """Apply all deterministic R1-R3 business rules to a raw Mistral extraction."""
    flags = _dedupe_preserve([f.strip() for f in raw.policy_flags if f.strip()])

    # 1. Hard gate for non-staffing, read-only Q&A, or rejected intents (ZERO state mutations!)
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

    # 2. Preserve project-level fields from prior_state on clarification replies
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
    evaluated_reqs: list[EvaluatedRequest] = []
    all_hallucinated_slugs: list[str] = []

    for req in merged_reqs:
        missing: list[str] = []
        assumed_defaults: dict[str, Any] = {}
        warnings: list[str] = []

        # --- Commercial scope invariant (R1/R8): workshops & scoping are pre_sales unless internal ---
        commercial_scope: CommercialScope
        if req.commercial_scope == "internal":
            commercial_scope = "internal"
        elif req.kind in ("workshop", "scoping"):
            commercial_scope = "pre_sales"
        elif req.commercial_scope is not None:
            commercial_scope = req.commercial_scope
        else:
            commercial_scope = "customer_contract"

        # --- Headcount validation ---
        headcount = req.headcount_needed
        if headcount is None:
            headcount = 1
            assumed_defaults["headcount_needed"] = 1
        elif headcount < 1:
            flags.append("invalid_headcount")
            missing.append("headcount_needed")
            headcount = 1

        # --- FTE & adhoc_hours defaults + contradiction check (R2/R3/R4) ---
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
        else:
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

        # --- Dates & contradiction check ---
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
                    workshop_dt = None
                    start_str = None
                    end_str = None
                    missing.append("workshop_datetime_iso")
            elif start_str:
                start_dt = _parse_iso_date(start_str)
                end_dt = _parse_iso_date(end_str) if end_str else start_dt
                if start_dt is None:
                    start_str = None
                    end_str = None
                    missing.append("workshop_datetime_iso")
                elif end_dt is not None and end_dt < start_dt:
                    flags.append("contradictory_dates")
                    start_str = None
                    end_str = None
                    missing.append("workshop_datetime_iso")
                else:
                    start_str = start_dt.isoformat()
                    end_str = (end_dt or start_dt).isoformat()
        else:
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
                start_str = None
                end_str = None
                missing.extend(["start_date", "end_date"])

        # --- Location, region inference & work_mode (R3) ---
        city = normalize_city_name(req.city)
        region = req.region
        if (region is None or region == "GLOBAL") and city:
            inferred = _infer_region_from_city(city)
            if inferred:
                region = inferred  # type: ignore[assignment]
        elif region is not None and city:
            city_region = _infer_region_from_city(city)
            if city_region and city_region != region:
                # Cross-region switch (e.g. EMEA Paris -> NA): clear stale city so R3 asks for the new city
                city = None

        work_mode = req.work_mode
        if req.kind == "workshop" and work_mode is None:
            work_mode = "remote_ok"
            assumed_defaults["work_mode"] = "remote_ok"

        if work_mode == "remote_ok":
            # Remote engagements never carry a mandatory on-site city
            city = None

        if region is None:
            missing.append("region")
        if work_mode is None:
            missing.append("work_mode")
        if work_mode in ("hard_onsite", "hybrid") and not city:
            missing.append("city")

        # --- Canonical skill slug sanitization + deterministic Job -> Weighted Skills expansion ---
        valid_explicit_primary: list[str] = []
        valid_adjacent: list[str] = []
        emerging: list[str] = [_normalize_slug(s) for s in req.emerging_skills if s.strip()]

        for slug in req.primary_skill_slugs:
            norm = _normalize_slug(slug)
            if norm in CANONICAL_SKILL_SLUGS:
                valid_explicit_primary.append(norm)
            elif norm in CANONICAL_JOBS_BY_SLUG:
                # Defensive: if model put a job slug into primary_skill_slugs, treat it cleanly as a matched job
                pass
            elif norm:
                all_hallucinated_slugs.append(norm)
                emerging.append(norm)

        valid_job_slugs: list[str] = []
        for raw_js in list(req.matched_job_slugs) + [
            _normalize_slug(s) for s in req.primary_skill_slugs if _normalize_slug(s) in CANONICAL_JOBS_BY_SLUG
        ]:
            norm_j = _normalize_slug(raw_js)
            if norm_j in CANONICAL_JOBS_BY_SLUG:
                valid_job_slugs.append(norm_j)
        valid_job_slugs = _dedupe_preserve(valid_job_slugs)

        valid_explicit_primary = _dedupe_preserve(valid_explicit_primary)

        # Build unified weighted skills vector (100% pure skills downstream!):
        # - Explicit skills + Job(s): explicit skills get 1.5, ALL job skills enter at job_weight * 0.6 (zero truncation!)
        # - Job(s) ONLY: ALL job skills enter at their full native job_weight
        # - Explicit skills ONLY: explicit skills get weight 1.0 (100% identical to prior behavior)
        weighted_skills: dict[str, float] = {}
        has_explicit = bool(valid_explicit_primary)
        has_jobs = bool(valid_job_slugs)
        if has_explicit and has_jobs:
            for sk in valid_explicit_primary:
                weighted_skills[sk] = 1.5
            for j_slug in valid_job_slugs:
                for sk, jw in CANONICAL_JOBS_BY_SLUG[j_slug].skills:
                    scaled = round(jw * 0.6, 2)
                    weighted_skills[sk] = max(weighted_skills.get(sk, 0.0), scaled)
        elif has_jobs:
            for j_slug in valid_job_slugs:
                for sk, jw in CANONICAL_JOBS_BY_SLUG[j_slug].skills:
                    weighted_skills[sk] = max(weighted_skills.get(sk, 0.0), round(jw, 2))
        else:
            for sk in valid_explicit_primary:
                weighted_skills[sk] = 1.0

        # Order primary_skill_slugs by descending weight (stable sort preserves insertion order on ties)
        valid_primary = [
            sk for sk, _ in sorted(weighted_skills.items(), key=lambda kv: -kv[1])
        ]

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

        # --- Languages normalization ---
        valid_langs: list[LanguageRequirement] = []
        seen_lang_codes: set[str] = set()
        for lang in req.required_languages or []:
            code = lang.language_code.strip().lower()[:2]
            if code in CANONICAL_LANGUAGES and code not in seen_lang_codes:
                seen_lang_codes.add(code)
                valid_langs.append(LanguageRequirement(language_code=code, min_level=lang.min_level))

        # --- Non-blocking warnings (R3: NEVER block readiness!) ---
        if commercial_scope == "customer_contract" and contract_value_usd is None:
            warnings.append("contract_value_missing")
        if req.kind == "delivery" and req.min_seniority is None:
            warnings.append("min_seniority_unspecified")

        missing = _dedupe_preserve(missing)
        req_status: str = "ready" if not missing else "needs_info"

        evaluated_reqs.append(
            EvaluatedRequest(
                kind=req.kind,
                commercial_scope=commercial_scope,
                status=req_status,  # type: ignore[arg-type]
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
                    bool(req.exclusive_focus)
                    if req.exclusive_focus is not None
                    else project_exclusive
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
        )

    # --- Deterministic chronological ordering & preceded_by_index linking (R1) ---
    # If an email mentions delivery before scoping (e.g. t1_16), normalize order (workshop -> scoping -> delivery)
    # and auto-link sequential scoping -> delivery when dates confirm precedence.
    kind_rank = {"workshop": 0, "scoping": 1, "delivery": 2}
    if len(evaluated_reqs) > 1:
        has_scoping_or_ws = any(r.kind in ("workshop", "scoping") for r in evaluated_reqs)
        has_delivery = any(r.kind == "delivery" for r in evaluated_reqs)
        if has_scoping_or_ws and has_delivery:
            indexed = list(enumerate(evaluated_reqs))
            # Only reorder if requests aren't already in workshop -> scoping -> delivery order
            ranks = [kind_rank[r.kind] for r in evaluated_reqs]
            if ranks != sorted(ranks):
                indexed.sort(key=lambda pair: (kind_rank[pair[1].kind], pair[0]))
                old_to_new = {old_i: new_i for new_i, (old_i, _) in enumerate(indexed)}
                evaluated_reqs = [r for _, r in indexed]
                for r in evaluated_reqs:
                    if r.preceded_by_index is not None and r.preceded_by_index in old_to_new:
                        r.preceded_by_index = old_to_new[r.preceded_by_index]

            # Fill missing preceded_by_index deterministically from workshop/scoping -> delivery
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

            # Deterministic R1 composite inheritance: on an initial single-message scoping -> delivery,
            # when scoping omitted region/work_mode/city/skills that its linked delivery specified,
            # propagate them cleanly (dates are NEVER inherited so missing scoping dates still trigger R3!).
            if prior_state is None:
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

    clarification_q = _build_grouped_clarification(evaluated_reqs, flags)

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
        clarification_question=clarification_q,
        assistant_reply=None,
    )

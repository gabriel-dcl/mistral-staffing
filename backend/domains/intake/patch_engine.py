"""Order-Independent T1b Correction Patch Engine.

Applies atomic `LLMCorrectionPatch` operations cleanly onto authoritative `prior_state`
so untouched fields (including manual UI edits in DB) are NEVER dropped or accidentally
reverted to older thread messages.
"""

from __future__ import annotations

import copy
from typing import Any

from backend.core.utils import (
    dedupe_preserve,
    normalize_slug,
    parse_bool_str,
    parse_csv_slugs,
    parse_float_str,
    parse_int_str,
)
from backend.domains.intake.schemas import (
    LLMCorrectionPatch,
    LLMExtractedRequest,
    LLMIntakeExtraction,
    PatchOperation,
)

_LANGUAGE_ALIASES: dict[str, str] = {
    "german": "de",
    "deutsch": "de",
    "french": "fr",
    "français": "fr",
    "japanese": "ja",
    "japonais": "ja",
    "spanish": "es",
    "espagnol": "es",
    "italian": "it",
    "portuguese": "pt",
    "chinese": "zh",
    "korean": "ko",
    "dutch": "nl",
    "english": "en",
}


def _collect_explicit_targets(
    operations: list[PatchOperation],
    num_reqs: int,
) -> dict[str, set[int]]:
    """Pre-scan the whole patch batch to record which request indices explicitly set coupled fields.

    Why this exists: the LLM can emit `operations` in any order (e.g., `region="NA"` after `city="NYC"`,
    or `replace_primary_skills` before `replace_jobs`). Knowing up-front which fields were explicitly
    supplied prevents one operation's automatic cleanup from wiping out a sibling operation in the same turn.
    """
    tracked: dict[str, set[int]] = {
        "city": set(),
        "fte_per_slot": set(),
        "commercial_scope": set(),
        "replace_jobs": set(),
    }
    for op in operations:
        if op.field not in tracked:
            continue
        if op.field != "replace_jobs" and (op.value is None or not op.value.strip()):
            continue
        if op.target_index is None:
            tracked[op.field].update(range(num_reqs))
        elif 0 <= op.target_index < num_reqs:
            tracked[op.field].add(op.target_index)
    return tracked


def _apply_language_patch(req: dict[str, Any], field: str, raw_val: str | None) -> bool:
    """Mutate `req["required_languages"]` for `clear_languages`, `remove_language`, or `add_language`.

    Normalizes full language names (e.g., "German" -> "de", "Japonais" -> "ja") via `_LANGUAGE_ALIASES`
    and parses `"code:level"` pairs (defaulting level to `"fluent"`). Returns True if `field` was handled.
    """
    if field == "clear_languages":
        req["required_languages"] = []
        return True
    if field == "remove_language" and raw_val:
        drop_codes = {
            _LANGUAGE_ALIASES.get(c.strip().lower().split(":")[0], c.strip().lower()[:2])
            for c in parse_csv_slugs(raw_val)
        }
        req["required_languages"] = [
            lang
            for lang in (req.get("required_languages") or [])
            if (lang.get("language_code") or "").strip().lower()[:2] not in drop_codes
        ]
        return True
    if field == "add_language" and raw_val:
        by_code = {
            (lang.get("language_code") or "").strip().lower()[:2]: lang
            for lang in (req.get("required_languages") or [])
        }
        for item in parse_csv_slugs(raw_val):
            parts = [p.strip().lower() for p in item.split(":")]
            raw_lang = parts[0]
            code = _LANGUAGE_ALIASES.get(raw_lang, raw_lang[:2])
            level = parts[1] if len(parts) > 1 and parts[1] in ("conversational", "fluent", "native") else "fluent"
            if code:
                by_code[code] = {"language_code": code, "min_level": level}
        req["required_languages"] = list(by_code.values())
        return True
    return False


def _apply_skill_patch(
    req: dict[str, Any],
    field: str,
    raw_val: str | None,
    *,
    has_explicit_jobs_target: bool,
) -> bool:
    """Mutate skill, job-profile, and FTS5 bio-keyword lists on a single request.

    Handles `add_primary_skill`, `remove_primary_skill`, `replace_primary_skills`, `replace_jobs`,
    `add_emerging_skill`, `add_adjacent_skill`, and `add_bio_keyword`. On a full skill pivot
    (`replace_primary_skills`), clears stale `emerging_skills` and also clears `matched_job_slugs`
    unless `replace_jobs` was explicitly provided in the same batch. Returns True if handled.
    """
    if field == "add_primary_skill" and raw_val:
        req["primary_skill_slugs"] = dedupe_preserve(
            list(req.get("primary_skill_slugs") or []) + parse_csv_slugs(raw_val)
        )
        return True
    if field == "remove_primary_skill" and raw_val:
        drop_sk = {normalize_slug(s) for s in parse_csv_slugs(raw_val)}
        req["primary_skill_slugs"] = [
            s for s in (req.get("primary_skill_slugs") or []) if normalize_slug(s) not in drop_sk
        ]
        return True
    if field == "replace_primary_skills" and raw_val:
        req["primary_skill_slugs"] = dedupe_preserve(parse_csv_slugs(raw_val))
        req["emerging_skills"] = []
        if not has_explicit_jobs_target:
            req["matched_job_slugs"] = []
        return True
    if field == "replace_jobs":
        req["matched_job_slugs"] = dedupe_preserve(parse_csv_slugs(raw_val)) if raw_val else []
        if raw_val:
            req["emerging_skills"] = []
        return True
    if field == "add_emerging_skill" and raw_val:
        req["emerging_skills"] = dedupe_preserve(
            list(req.get("emerging_skills") or []) + parse_csv_slugs(raw_val)
        )
        return True
    if field == "add_adjacent_skill" and raw_val:
        req["adjacent_skill_slugs"] = dedupe_preserve(
            list(req.get("adjacent_skill_slugs") or []) + parse_csv_slugs(raw_val)
        )
        return True
    if field == "add_bio_keyword" and raw_val:
        req["bio_keywords"] = dedupe_preserve(
            list(req.get("bio_keywords") or []) + parse_csv_slugs(raw_val)
        )
        return True
    return False


def _apply_request_patch_op(
    req: dict[str, Any],
    *,
    t_idx: int,
    field: str,
    raw_val: str | None,
    explicit_targets: dict[str, set[int]],
) -> None:
    """Apply one atomic field mutation onto a single request dict, enforcing coupled domain invariants.

    Delegates language/skill list ops first, then updates scalar fields (`kind`, `commercial_scope`,
    `headcount_needed`, `fte_per_slot`, `adhoc_hours`, dates, `region`, `work_mode`, `city`, `min_seniority`)
    while maintaining cross-field consistency:
    - `kind` pivot (`delivery` <-> `workshop`/`scoping`): updates default `commercial_scope` (R8) and resets stale FTE.
    - `region` change / `GLOBAL`: clears stale `city` unless a new city is also supplied in the same batch.
    - `work_mode` switch on workshops (R2): `remote_ok` clears `city` & resets `0.5 -> 0.0 FTE`; `hard_onsite` sets `0.5 FTE`.
    """
    if _apply_language_patch(req, field, raw_val):
        return
    if _apply_skill_patch(
        req, field, raw_val, has_explicit_jobs_target=t_idx in explicit_targets["replace_jobs"]
    ):
        return

    if field == "kind" and raw_val in ("workshop", "scoping", "delivery"):
        old_kind = req.get("kind")
        req["kind"] = raw_val
        if raw_val != old_kind:
            if raw_val in ("workshop", "scoping"):
                if t_idx not in explicit_targets["commercial_scope"] and req.get("commercial_scope") == "customer_contract":
                    req["commercial_scope"] = "pre_sales"
                if t_idx not in explicit_targets["fte_per_slot"] and req.get("fte_per_slot") == 1.0:
                    req["fte_per_slot"] = None
            elif raw_val == "delivery" and t_idx not in explicit_targets["fte_per_slot"] and req.get("fte_per_slot") == 0.0:
                req["fte_per_slot"] = None
    elif field == "commercial_scope" and raw_val in ("customer_contract", "pre_sales", "internal"):
        req["commercial_scope"] = raw_val
    elif field == "headcount_needed":
        hc = parse_int_str(raw_val)
        if hc is not None:
            req["headcount_needed"] = hc
    elif field == "fte_per_slot":
        fte = parse_float_str(raw_val)
        if fte is not None:
            req["fte_per_slot"] = fte
    elif field == "adhoc_hours":
        hrs = parse_float_str(raw_val)
        if hrs is not None:
            req["adhoc_hours"] = hrs
    elif field in ("start_date", "end_date", "workshop_datetime_iso"):
        req[field] = raw_val
    elif field == "region" and raw_val in ("EMEA", "NA", "APAC", "LATAM", "GLOBAL"):
        if raw_val == "GLOBAL" or (
            req.get("region") is not None and raw_val != req.get("region") and t_idx not in explicit_targets["city"]
        ):
            req["city"] = None
        req["region"] = raw_val
    elif field == "work_mode" and raw_val in ("remote_ok", "hybrid", "hard_onsite"):
        req["work_mode"] = raw_val
        if raw_val == "remote_ok":
            req["city"] = None
            if req.get("kind") == "workshop" and req.get("fte_per_slot") == 0.5:
                req["fte_per_slot"] = 0.0
        elif raw_val == "hard_onsite" and req.get("kind") == "workshop" and req.get("fte_per_slot") in (None, 0, 0.0):
            req["fte_per_slot"] = 0.5
    elif field == "city":
        req["city"] = raw_val
    elif field == "min_seniority":
        if raw_val is None:
            req["min_seniority"] = None
        elif raw_val.lower() in ("mid", "senior", "staff", "principal"):
            req["min_seniority"] = raw_val.lower()


def apply_correction_patch(
    prior_state: dict[str, Any],
    patch: LLMCorrectionPatch,
) -> LLMIntakeExtraction:
    """Entrypoint: merge an `LLMCorrectionPatch` (T1b diff) onto DB `prior_state` -> `LLMIntakeExtraction`.

    Execution order (strictly deterministic so untouched fields & manual UI edits are preserved):
    0. Short-circuit read-only/blocked intents (`question_about_request`, `off_topic`, `analytics_redirect`,
       `unsafe_or_rejected`) with `requests=[]` (zero mutations).
    1. Apply every `PatchOperation` using ORIGINAL 0-based indices (project-level fields, `exclusive_focus`,
       or per-request updates via `_apply_request_patch_op`).
    2. Drop indices listed in `remove_request_indices` and reset broken `preceded_by_index` links.
    3. Re-validate surviving requests + append `add_requests`, tagging `all_requests_cancelled` (if all
       phases were dropped) or `no_op_confirmation` (if zero mutations were emitted) for `rules.py`.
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
    explicit_targets = _collect_explicit_targets(patch.operations, len(reqs))

    # 1. Apply atomic operations using ORIGINAL 0-based indices (before any deletions!)
    for op in patch.operations:
        raw_val = op.value.strip() if isinstance(op.value, str) else None
        if raw_val and raw_val.lower() in ("null", "none"):
            raw_val = None

        if op.field == "customer_name":
            if raw_val:
                customer_name = raw_val
            continue
        if op.field == "project_title":
            project_title = raw_val
            continue
        if op.field == "contract_value_usd":
            parsed_money = parse_float_str(raw_val)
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
            parsed_bool = parse_bool_str(raw_val)
            if parsed_bool is not None:
                if op.target_index is None:
                    project_exclusive = parsed_bool
                elif parsed_bool is False and len(reqs) == 1:
                    project_exclusive = False
                for t_idx in targets:
                    reqs[t_idx]["exclusive_focus"] = parsed_bool
            continue

        for t_idx in targets:
            _apply_request_patch_op(
                reqs[t_idx],
                t_idx=t_idx,
                field=op.field,
                raw_val=raw_val,
                explicit_targets=explicit_targets,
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
    extracted_reqs: list[LLMExtractedRequest] = [
        LLMExtractedRequest.model_validate({k: v for k, v in r.items() if k in valid_fields})
        for r in reqs
    ]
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

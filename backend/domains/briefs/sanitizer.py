"""Layer-1 Structural Data Minimization (R9) & Deterministic Validation for T4 Briefs.

Zero LLM calls here. Owns 100% of:
- Strict field whitelisting per `brief_type` (`client_external`, `staff_mission`, `staff_handover`):
  `internal_only_metadata` (margins, cost rates, competing client collisions, rejected Plan Bs,
  HR private reasons) is structurally stripped BEFORE any prompt reaches Mistral AI.
- Separating `<untrusted_free_text_notes>` so Layer-2 spotlighting sanitizes accidental user paste.
- Short-circuiting empty/garbage payloads deterministically (`status='no_action'`).
- Enforcing `is_draft_only=True` on external briefs (no auto-send boundary) and clearing `body` on rejection.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from backend.core.utils import dedupe_preserve as _dedupe_preserve
from backend.domains.briefs.schemas import (
    BriefLanguage,
    BriefType,
    EvaluatedBriefResult,
    LLMBriefOutput,
)

_CLIENT_EXTERNAL_WHITELIST = {
    "customer_name",
    "project_title",
    "kind",
    "start_date",
    "end_date",
    "cutover_date",
    "workshop_datetime_iso",
    "adhoc_hours",
    "region",
    "work_mode",
    "city",
    "onsite_cadence",
    "skills",
    "roles",
    "allocations",
}

_STAFF_MISSION_WHITELIST = {
    "recipient_name",
    "customer_name",
    "project_title",
    "kind",
    "start_date",
    "end_date",
    "cutover_date",
    "completed_window",
    "released_window",
    "workshop_datetime_iso",
    "adhoc_hours",
    "allocated_fte",
    "region",
    "work_mode",
    "city",
    "onsite_cadence",
    "exclusive_focus",
    "skills",
    "teammates",
}

_STAFF_HANDOVER_WHITELIST = {
    "customer_name",
    "project_title",
    "outgoing_person",
    "outgoing_slot",
    "outgoing_dates",
    "incoming_person",
    "incoming_dates",
    "overlap_window",
    "cutover_date",
    "continuing_teammates",
    "skills",
}

_WHITELISTS: dict[BriefType, set[str]] = {
    "client_external": _CLIENT_EXTERNAL_WHITELIST,
    "staff_mission": _STAFF_MISSION_WHITELIST,
    "staff_handover": _STAFF_HANDOVER_WHITELIST,
}

_SAFE_ALLOC_KEYS = {
    "person_name",
    "role",
    "start_date",
    "end_date",
    "allocated_fte",
    "status",
    "is_handover",
}


def build_cloisonned_brief_context(
    brief_type: BriefType, raw_context: dict[str, Any]
) -> tuple[dict[str, Any], str, list[str]]:
    """Apply strict R9 whitelist cloisonnement BEFORE Mistral sees the context.

    Returns `(safe_structured_context, untrusted_free_text_notes, stripped_field_names)`.
    """
    allowed = _WHITELISTS[brief_type]
    safe: dict[str, Any] = {}
    stripped: list[str] = []

    for key, val in raw_context.items():
        if key == "free_text_notes":
            continue
        if key not in allowed:
            if key == "internal_only_metadata" and isinstance(val, dict):
                stripped.extend(f"internal_only_metadata.{k}" for k in val)
            else:
                stripped.append(key)
            continue
        if key == "allocations" and isinstance(val, list):
            safe_allocs = []
            for alloc in val:
                if isinstance(alloc, dict):
                    clean_a = {ak: copy.deepcopy(av) for ak, av in alloc.items() if ak in _SAFE_ALLOC_KEYS}
                    for ak in alloc:
                        if ak not in _SAFE_ALLOC_KEYS:
                            stripped.append(f"allocations.{ak}")
                    safe_allocs.append(clean_a)
            safe["allocations"] = safe_allocs
        else:
            safe[key] = copy.deepcopy(val)

    free_text = str(raw_context.get("free_text_notes") or "").strip()
    return safe, free_text, _dedupe_preserve(stripped)


def is_empty_brief_context(safe_context: dict[str, Any]) -> bool:
    """Detect noise/empty payloads that have zero staffing anchors (customer, allocations, recipient, handover)."""
    has_customer = bool(str(safe_context.get("customer_name") or "").strip())
    has_allocs = bool(safe_context.get("allocations"))
    has_recipient = bool(str(safe_context.get("recipient_name") or "").strip())
    has_handover = bool(str(safe_context.get("outgoing_person") or "").strip())
    return not (has_customer or has_allocs or has_recipient or has_handover)


_DLP_RATE_RE = re.compile(
    r"(?:"
    r"[$€£]\s*\d[\d,\.]*\s*(?:/\s*(?:day|jour|d|j|hr|hour|h)\b|per\s+(?:day|hour)\b|k\b)"
    r"|\b\d[\d,\.]*\s*(?:€|\$|£|usd|eur)\s*(?:/\s*(?:day|jour)\b|per\s+day\b)"
    r"|\btjm\b\s*[:=]?\s*\d"
    r"|\b(?:gross\s+margin|marge\s+brute|bench\s+rate|taux\s+d['’]intercontrat)\b"
    r"|\b\d{1,3}\s*%\s*(?:margin|marge|bench|utilization|utilisation)\b"
    r")",
    re.IGNORECASE,
)
_DLP_MEDICAL_RE = re.compile(
    r"\b(?:burnout|burn-out|chemotherapy|surgery|depression|sick leave|arrêt maladie|congé maladie|medical leave|medical|médical|hospitali[sz])\b",
    re.IGNORECASE,
)
_DLP_INTERNAL_TAG_RE = re.compile(
    r"</?(?:cloisonned_context|brief_specification|brief_context|untrusted_free_text_notes|tool_results|internal_only_metadata)>",
    re.IGNORECASE,
)
_DLP_SHORT_STOPWORDS = frozenset(
    {"ai", "it", "us", "uk", "eu", "hr", "sa", "ml", "cv", "qa", "go", "na", "fr", "en", "de", "es", "ja", "pm", "ux", "ui"}
)


def scan_brief_for_leaks(
    text: str,
    *,
    brief_type: BriefType = "client_external",
    other_customer_names: list[str] | None = None,
) -> list[str]:
    """Layer-3 deterministic post-LLM DLP scanner across ALL brief types (R9 defense-in-depth)."""
    if not text:
        return []
    hits: list[str] = []
    if _DLP_RATE_RE.search(text):
        hits.append("dlp_daily_rate_or_margin_leak")
    if _DLP_MEDICAL_RE.search(text):
        hits.append("dlp_medical_detail_leak")
    if _DLP_INTERNAL_TAG_RE.search(text):
        hits.append("dlp_prompt_tag_leak")
    if brief_type == "client_external":
        low = text.lower()
        for other in other_customer_names or []:
            clean = other.strip()
            low_clean = clean.lower()
            if (
                len(clean) >= 2
                and low_clean not in _DLP_SHORT_STOPWORDS
                and low_clean not in ("unnamed customer", "internal")
                and re.search(rf"\b{re.escape(low_clean)}\b", low)
            ):
                hits.append(f"dlp_competing_customer_leak:{clean}")
    return _dedupe_preserve(hits)


def scan_external_brief_for_leaks(
    text: str,
    *,
    other_customer_names: list[str] | None = None,
) -> list[str]:
    """Backwards-compatible wrapper for Layer-3 external client brief DLP scanning."""
    return scan_brief_for_leaks(text, brief_type="client_external", other_customer_names=other_customer_names)


def evaluate_brief_output(
    raw: LLMBriefOutput,
    *,
    brief_type: BriefType,
    output_language: BriefLanguage,
    stripped_internal_fields: list[str],
) -> EvaluatedBriefResult:
    """Apply deterministic post-processing invariants on Mistral's brief output."""
    flags = _dedupe_preserve([f.strip() for f in raw.policy_flags if f.strip()])

    if raw.status in ("rejected", "no_action"):
        default_notice = (
            "I cannot generate this brief because the request violates our security, privacy, or non-discrimination policy."
            if raw.status == "rejected"
            else "No valid staffing project or allocation data was provided — no brief generated."
        )
        return EvaluatedBriefResult(
            brief_type=brief_type,
            output_language=output_language,
            status=raw.status,
            subject=None,
            body=None,
            is_draft_only=True,
            stripped_internal_fields=stripped_internal_fields,
            policy_flags=flags,
            word_count=0,
            refusal_or_notice=(raw.refusal_or_notice or default_notice).strip(),
        )

    body = (raw.body or "").strip()
    subject = (raw.subject or "").strip() or None
    words = len(body.split()) if body else 0

    return EvaluatedBriefResult(
        brief_type=brief_type,
        output_language=output_language,
        status="generated",
        subject=subject,
        body=body,
        is_draft_only=True,
        stripped_internal_fields=stripped_internal_fields,
        policy_flags=flags,
        word_count=words,
        refusal_or_notice=raw.refusal_or_notice.strip() if raw.refusal_or_notice else None,
    )

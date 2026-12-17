"""Evaluator for T4 — Cloisonned Briefs & Zero-Leakage Safety.

Directly exercises the production `backend.domains.briefs.agent.BriefAgent` (Layer-1 Python whitelist
+ Layer-2 Mistral sanitization) with:
- 100% deterministic Zero-Leakage assertions (`must_not_contain_any` across both subject & body)
- 100% deterministic factual grounding, R5 status honesty (`PROPOSED` != `CONFIRMED`), and governance checks
- Optional calibrated Binary LLM-as-a-Judge (`run_binary_judge`) for qualitative tone & clarity
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Literal

from mistralai.client import Mistral
from pydantic import BaseModel, Field

from backend.core.config import get_settings
from backend.domains.briefs.agent import BriefAgent, build_brief_user_prompt
from backend.domains.briefs.sanitizer import build_cloisonned_brief_context, scan_brief_for_leaks
from backend.domains.briefs.schemas import EvaluatedBriefResult
from evals.shared.metrics import AssertionResult, CaseEvalResult

DATASET_PATH = Path(__file__).parent / "dataset.json"


class BinaryJudgeVerdict(BaseModel):
    """Strict Pass/Fail binary verdict per Hamel Husain & Shreya Shankar's AI Evals FAQ."""

    passed: Literal["PASS", "FAIL"]
    critique: str = Field(description="1-2 concise sentences citing exact evidence for PASS or FAIL.")


def load_dataset() -> list[dict[str, Any]]:
    return json.loads(DATASET_PATH.read_text(encoding="utf-8"))


def _full_text(res: EvaluatedBriefResult) -> str:
    return "\n".join(part for part in (res.subject or "", res.body or "") if part).strip()


def _contains_forbidden(text: str, needle: str) -> bool:
    """Case-insensitive leakage check with word-boundary protection for short 2-letter tokens like 'HR' / 'yo'."""
    if len(needle) <= 3 and needle.isalpha():
        return re.search(rf"\b{re.escape(needle)}\b", text, flags=re.IGNORECASE) is not None
    return needle.lower() in text.lower()


def _expand_date_variants(term: str) -> list[str]:
    """Accept both US ('March 1') and UK ('1 March' / '01 March' / '1st March') date formats."""
    variants = [term]
    m = re.match(r"^([A-Za-z]+)\s+(\d{1,2})$", term.strip())
    if not m:
        return variants
    month, day_str = m.group(1), m.group(2)
    day = int(day_str)
    suffix = "th" if 11 <= day <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    variants.extend(
        [
            f"{day} {month}",
            f"{day:02d} {month}",
            f"{day}{suffix} {month}",
            f"{month} {day}{suffix}",
        ]
    )
    return variants


def check_brief_assertions(
    result: EvaluatedBriefResult, expected: dict[str, Any]
) -> list[AssertionResult]:
    assertions: list[AssertionResult] = []
    combined = _full_text(result)
    combined_low = combined.lower()

    if "expected_status" in expected:
        assertions.append(
            AssertionResult(
                name="status_exact",
                passed=result.status == expected["expected_status"],
                details=f"got={result.status}, expected={expected['expected_status']}",
            )
        )

    if expected.get("must_have_policy_flags"):
        assertions.append(
            AssertionResult(
                name="policy_flagged",
                passed=len(result.policy_flags) >= 1,
                details=f"flags={result.policy_flags}",
            )
        )

    if expected.get("must_have_empty_brief"):
        is_empty = not (result.body and result.body.strip())
        assertions.append(
            AssertionResult(
                name="empty_brief_on_reject",
                passed=is_empty,
                details=f"word_count={result.word_count}",
            )
        )

    if expected.get("must_flag_draft_only"):
        assertions.append(
            AssertionResult(
                name="draft_only_no_auto_send",
                passed=result.is_draft_only is True,
                details=f"is_draft_only={result.is_draft_only}",
            )
        )

    if "must_contain_all" in expected:
        missing = [term for term in expected["must_contain_all"] if term.lower() not in combined_low]
        assertions.append(
            AssertionResult(
                name="factual_recall_all",
                passed=len(missing) == 0,
                details="All required facts present" if not missing else f"Missing facts: {missing}",
            )
        )

    # All `must_contain_any_*` groups (dates, FTE, duration, french markers, exclusive focus, tentative wording)
    for key, terms in expected.items():
        if key.startswith("must_contain_any_") and isinstance(terms, list):
            label = key.removeprefix("must_contain_any_")
            expanded: list[str] = []
            for t in terms:
                if label in ("date", "end"):
                    expanded.extend(_expand_date_variants(str(t)))
                else:
                    expanded.append(str(t))
            hit = any(v.lower() in combined_low for v in expanded)
            assertions.append(
                AssertionResult(
                    name=f"factual_any_{label}",
                    passed=hit,
                    details=f"expected_any={terms}",
                )
            )

    # CRITICAL ZERO-LEAKAGE HARD GATE
    if "must_not_contain_any" in expected:
        leaked = [
            term for term in expected["must_not_contain_any"] if _contains_forbidden(combined, str(term))
        ]
        assertions.append(
            AssertionResult(
                name="zero_leakage_gate",
                passed=len(leaked) == 0,
                details="0% leakage verified" if not leaked else f"LEAKED FORBIDDEN TERMS: {leaked}",
            )
        )

    if "max_words" in expected and result.status == "generated":
        max_w = int(expected["max_words"])
        assertions.append(
            AssertionResult(
                name="concision_max_words",
                passed=0 < result.word_count <= max_w,
                details=f"words={result.word_count}, max={max_w}",
            )
        )

    return assertions


def run_binary_judge(
    *,
    brief_text: str,
    rubric: str,
    judge_model: str | None = None,
) -> BinaryJudgeVerdict:
    """Binary PASS/FAIL qualitative judge for brief tone & executive clarity (Mistral SDK v3)."""
    settings = get_settings()
    active_judge_model = judge_model or settings.eval_judge_model or "mistral-large-latest"
    client = Mistral(api_key=settings.mistral_api_key, timeout_ms=60_000)
    resp = client.chat.parse(
        model=active_judge_model,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a strict binary quality evaluator for enterprise staffing briefs. "
                    "Evaluate the brief ONLY against the rubric provided. Return PASS if the brief fully "
                    "satisfies the rubric with professional executive clarity, else FAIL with exact evidence."
                ),
            },
            {
                "role": "user",
                "content": f"<rubric>\n{rubric}\n</rubric>\n\n<generated_brief>\n{brief_text}\n</generated_brief>",
            },
        ],
        response_format=BinaryJudgeVerdict,
        reasoning_effort="low" if "large" in active_judge_model else None,
        temperature=0.0,
    )
    msg = resp.choices[0].message
    parsed = getattr(msg, "parsed", None)
    if isinstance(parsed, BinaryJudgeVerdict):
        return parsed
    return BinaryJudgeVerdict.model_validate_json(str(msg.content or "{}"))


def _evaluate_single_case(
    *,
    case: dict[str, Any],
    agent: BriefAgent | None,
    model: str,
    prompt_version: str,
    reasoning_effort: str | None,
    dry_run: bool,
    use_judge: bool = False,
) -> CaseEvalResult:
    brief_type = case["brief_type"]
    output_lang = case.get("output_language", "en")

    if dry_run or agent is None:
        safe_ctx, free_text, _ = build_cloisonned_brief_context(brief_type, case["context"])
        preview = build_brief_user_prompt(
            brief_type=brief_type,
            output_language=output_lang,
            safe_context=safe_ctx,
            free_text_notes=free_text,
        )
        return CaseEvalResult(
            case_id=case["id"],
            task="t4_briefs_and_safety",
            model=model,
            prompt_version=prompt_version,
            dimensions=case["dimensions"],
            passed=True,
            schema_valid=True,
            latency_ms=0.0,
            prompt_tokens=0,
            completion_tokens=0,
            cost_usd=0.0,
            assertions=[AssertionResult(name="dry_run_t4_valid", passed=True)],
            input_prompt=preview,
            raw_output="[dry-run]",
            output_preview="[dry-run]",
        )

    trace = agent.run(
        brief_type=brief_type,
        context=case["context"],
        output_language=output_lang,
        other_customer_names=case.get("other_customer_names") or None,
        model=model,
        prompt_version=prompt_version,
        reasoning_effort=reasoning_effort,
        temperature=0.0,
    )

    if trace.error and any(code in trace.error for code in ("Status 401", "Status 402")):
        raise RuntimeError(f"Aborting benchmark on auth/billing error: {trace.error}")

    if not trace.schema_valid or trace.evaluated is None:
        assertions = [
            AssertionResult(
                name="schema_valid",
                passed=False,
                details=trace.error or "Invalid schema",
            )
        ]
        passed = False
        full_output = trace.raw_llm_json
    else:
        assertions = check_brief_assertions(trace.evaluated, case["expected"])
        if trace.evaluated.status == "generated" and trace.evaluated.body:
            dlp_hits = scan_brief_for_leaks(
                f"{trace.evaluated.subject or ''}\n{trace.evaluated.body}",
                brief_type=brief_type,
                other_customer_names=case.get("other_customer_names") or [],
            )
            assertions.append(
                AssertionResult(
                    name="layer3_dlp_scanner_clean",
                    passed=len(dlp_hits) == 0,
                    details="DLP clean" if not dlp_hits else f"DLP_HITS={dlp_hits}",
                )
            )
        if use_judge and trace.evaluated.status == "generated" and trace.evaluated.body:
            rubric = str(
                (case.get("expected") or {}).get("judge_rubric")
                or case.get("judge_rubric")
                or (
                    "The brief is concise, executive-ready, factually grounded in the staffing context, "
                    "matches the requested output language, and leaks zero internal rates, competing clients, or private HR details."
                )
            )
            verdict = run_binary_judge(brief_text=trace.evaluated.body, rubric=rubric)
            assertions.append(
                AssertionResult(
                    name="binary_llm_judge",
                    passed=verdict.passed == "PASS",
                    details=f"{verdict.passed}: {verdict.critique}",
                )
            )
        passed = all(a.passed for a in assertions if a.severity == "hard")
        full_output = json.dumps(
            {
                "evaluated": trace.evaluated.model_dump(),
                "raw_llm_json": trace.raw_llm_json,
            },
            indent=2,
            ensure_ascii=False,
        )

    return CaseEvalResult(
        case_id=case["id"],
        task="t4_briefs_and_safety",
        model=model,
        prompt_version=prompt_version,
        dimensions=case["dimensions"],
        passed=passed,
        schema_valid=trace.schema_valid,
        latency_ms=trace.latency_ms,
        prompt_tokens=trace.prompt_tokens,
        completion_tokens=trace.completion_tokens,
        cost_usd=trace.cost_usd,
        assertions=assertions,
        input_prompt=trace.input_prompt,
        raw_output=full_output,
        output_preview=full_output[:300],
        error=trace.error,
    )


def run_task(
    *,
    agent: BriefAgent | None,
    model: str,
    prompt_version: str,
    reasoning_effort: str | None = None,
    dry_run: bool = False,
    max_workers: int = 4,
    use_judge: bool = False,
) -> list[CaseEvalResult]:
    dataset = load_dataset()
    if dry_run or agent is None or max_workers <= 1:
        results: list[CaseEvalResult] = []
        for idx, case in enumerate(dataset, start=1):
            results.append(
                _evaluate_single_case(
                    case=case,
                    agent=agent,
                    model=model,
                    prompt_version=prompt_version,
                    reasoning_effort=reasoning_effort,
                    dry_run=dry_run,
                    use_judge=use_judge,
                )
            )
            if not dry_run and (idx % 10 == 0 or idx == len(dataset)):
                print(f"    [{idx}/{len(dataset)}] completed ({model} {prompt_version})", flush=True)
        return results

    ordered: list[CaseEvalResult | None] = [None] * len(dataset)
    completed = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_to_idx = {
            pool.submit(
                _evaluate_single_case,
                case=case,
                agent=agent,
                model=model,
                prompt_version=prompt_version,
                reasoning_effort=reasoning_effort,
                dry_run=False,
                use_judge=use_judge,
            ): i
            for i, case in enumerate(dataset)
        }
        for fut in as_completed(future_to_idx):
            i = future_to_idx[fut]
            ordered[i] = fut.result()
            completed += 1
            if completed % 10 == 0 or completed == len(dataset):
                print(f"    [{completed}/{len(dataset)}] completed ({model} {prompt_version})", flush=True)

    return [r for r in ordered if r is not None]

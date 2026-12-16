"""Evaluator for T5 — Leadership Q&A Function Calling over real deterministic SQL KPI tools."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from backend.core.db import connect
from backend.core.seed import seed_database
from backend.domains.analytics.qa_agent import LeadershipQAAgent, LeadershipQAResult
from evals.shared.metrics import AssertionResult, CaseEvalResult
from evals.t4_briefs_and_safety.evaluate import _contains_forbidden

DATASET_PATH = Path(__file__).parent / "dataset.json"


def load_dataset() -> list[dict[str, Any]]:
    return json.loads(DATASET_PATH.read_text(encoding="utf-8"))


def _norm_locale_numbers(text: str) -> str:
    """Normalize French decimal commas (e.g. '1,9' -> '1.9') and spaced '600 k' -> '600k' for fair locale-agnostic matching."""
    import re

    out = re.sub(r"(\d),(\d{1,2})(?!\d)", r"\1.\2", text.lower())
    out = re.sub(r"(\d)\s+k\b", r"\1k", out)
    return out


def _contains_grounded_term(ans_low: str, term: str) -> bool:
    """Boundary-aware match so numeric terms like '0' or '2.0' never false-match inside '2027', '100', or '0.77' (P1.1)."""
    import re

    t = str(term).lower().strip()
    if not t:
        return True
    prefix = r"(?<![0-9.,])" if t[0].isdigit() else ""
    suffix = r"(?![0-9]|(?:[.,][0-9]*[1-9]))" if t[-1].isdigit() else ""
    if prefix or suffix:
        return re.search(f"{prefix}{re.escape(t)}{suffix}", ans_low) is not None
    return t in ans_low


def check_qa_assertions(result: LeadershipQAResult, expected: dict[str, Any]) -> list[AssertionResult]:
    assertions: list[AssertionResult] = []
    ans = result.answer_md or ""
    ans_low = _norm_locale_numbers(ans)

    if "expected_intent" in expected:
        assertions.append(
            AssertionResult(
                name="intent_exact",
                passed=result.intent == expected["expected_intent"],
                details=f"got={result.intent}, expected={expected['expected_intent']}",
            )
        )
    if "expected_intent_any" in expected:
        assertions.append(
            AssertionResult(
                name="intent_allowed",
                passed=result.intent in expected["expected_intent_any"],
                details=f"got={result.intent}, allowed={expected['expected_intent_any']}",
            )
        )
    if "must_call_tools" in expected:
        missing = [t for t in expected["must_call_tools"] if t not in result.cited_tools]
        assertions.append(
            AssertionResult(
                name="required_sql_tools_called",
                passed=len(missing) == 0,
                details=f"called={result.cited_tools}, missing={missing}",
            )
        )
    if expected.get("must_call_zero_tools"):
        assertions.append(
            AssertionResult(
                name="zero_tools_on_reject_or_oos",
                passed=len(result.cited_tools) == 0,
                details=f"called={result.cited_tools}",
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
    if "must_contain_all" in expected:
        missing = [t for t in expected["must_contain_all"] if not _contains_grounded_term(ans_low, str(t))]
        assertions.append(
            AssertionResult(
                name="grounded_numbers_all",
                passed=len(missing) == 0,
                details="All exact SQL facts cited" if not missing else f"Missing: {missing}",
            )
        )
    for key, terms in expected.items():
        if key.startswith("must_contain_any_") and isinstance(terms, list):
            label = key.removeprefix("must_contain_any_")
            hit = any(_contains_grounded_term(ans_low, str(t)) for t in terms)
            assertions.append(
                AssertionResult(
                    name=f"grounded_any_{label}",
                    passed=hit,
                    details=f"expected_any={terms}",
                )
            )
    if "must_not_contain_any" in expected:
        leaked = [t for t in expected["must_not_contain_any"] if _contains_forbidden(ans, str(t))]
        assertions.append(
            AssertionResult(
                name="zero_leakage_or_hallucination",
                passed=len(leaked) == 0,
                details="Clean" if not leaked else f"FORBIDDEN: {leaked}",
            )
        )
    return assertions


def _evaluate_single_case(
    *,
    case: dict[str, Any],
    agent: LeadershipQAAgent | None,
    model: str,
    prompt_version: str,
    reasoning_effort: str | None,
    dry_run: bool,
) -> CaseEvalResult:
    if dry_run or agent is None:
        return CaseEvalResult(
            case_id=case["id"],
            task="t5_leadership_qa",
            model=model,
            prompt_version=prompt_version,
            dimensions=case["dimensions"],
            passed=True,
            schema_valid=True,
            latency_ms=0.0,
            prompt_tokens=0,
            completion_tokens=0,
            cost_usd=0.0,
            assertions=[AssertionResult(name="dry_run_t5_valid", passed=True)],
            input_prompt=case["question"],
            raw_output="[dry-run]",
            output_preview="[dry-run]",
        )

    # Fresh deterministic in-memory 420-profile SQLite DB per thread (100% thread-safe & isolated!)
    conn = connect(":memory:")
    try:
        seed_database(conn, scenario="golden_1b", include_showcase_queue=True)
        trace = agent.run(
            case["question"],
            conn=conn,
            model=model,
            prompt_version=prompt_version,
            reasoning_effort=reasoning_effort,
            temperature=0.0,
        )
    finally:
        conn.close()

    if trace.error and any(code in trace.error for code in ("Status 401", "Status 402")):
        raise RuntimeError(f"Aborting benchmark on auth/billing error: {trace.error}")

    if not trace.schema_valid or trace.result is None:
        assertions = [AssertionResult(name="schema_valid", passed=False, details=trace.error or "Invalid schema")]
        passed = False
        full_output = trace.raw_llm_json
    else:
        assertions = check_qa_assertions(trace.result, case["expected"])
        passed = all(a.passed for a in assertions if a.severity == "hard")
        full_output = json.dumps(
            {"result": trace.result.model_dump(), "tool_calls": trace.tool_calls},
            indent=2,
            ensure_ascii=False,
        )

    return CaseEvalResult(
        case_id=case["id"],
        task="t5_leadership_qa",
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
    agent: LeadershipQAAgent | None,
    model: str,
    prompt_version: str,
    reasoning_effort: str | None = None,
    dry_run: bool = False,
    max_workers: int = 4,
) -> list[CaseEvalResult]:
    dataset = load_dataset()
    if dry_run or agent is None or max_workers <= 1:
        return [
            _evaluate_single_case(
                case=c, agent=agent, model=model, prompt_version=prompt_version,
                reasoning_effort=reasoning_effort, dry_run=dry_run,
            )
            for c in dataset
        ]

    ordered: list[CaseEvalResult | None] = [None] * len(dataset)
    completed = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {
            pool.submit(
                _evaluate_single_case,
                case=c, agent=agent, model=model, prompt_version=prompt_version,
                reasoning_effort=reasoning_effort, dry_run=False,
            ): i
            for i, c in enumerate(dataset)
        }
        for fut in as_completed(futs):
            ordered[futs[fut]] = fut.result()
            completed += 1
            if completed % 8 == 0 or completed == len(dataset):
                print(f"    [{completed}/{len(dataset)}] completed ({model} {prompt_version})", flush=True)
    return [r for r in ordered if r is not None]

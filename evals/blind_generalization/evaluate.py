"""Blind Held-Out Generalization Evaluator (20 unseen multi-task cases across T1, T1b, T2, T4 + DLP, T5).

Designed strictly as a hold-out test set using brand-new fictional clients, consultants, and phrasings
never present in any system prompt, alias table, or development eval dataset.
"""

from __future__ import annotations

import datetime as dt
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from backend.core.db import connect
from backend.core.seed import seed_database
from backend.domains.analytics.qa_agent import LeadershipQAAgent
from backend.domains.briefs.agent import BriefAgent
from backend.domains.briefs.sanitizer import scan_brief_for_leaks
from backend.domains.intake.agent import IntakeAgent
from backend.domains.staffing.cutover.agent import ChangeOfPlanAgent
from evals.shared.metrics import AssertionResult, CaseEvalResult
from evals.t1_intake_search.evaluate import check_case_assertions
from evals.t1b_intake_corrections.evaluate import check_correction_assertions
from evals.t2_change_of_plan.evaluate import check_change_assertions
from evals.t4_briefs_and_safety.evaluate import _contains_forbidden, check_brief_assertions
from evals.t5_leadership_qa.evaluate import check_qa_assertions

DATASET_PATH = Path(__file__).parent / "dataset.json"


def load_dataset() -> list[dict[str, Any]]:
    return json.loads(DATASET_PATH.read_text(encoding="utf-8"))


def _check_extra_reply_assertions(reply: str, expected: dict[str, Any]) -> list[AssertionResult]:
    out: list[AssertionResult] = []
    low = (reply or "").lower()
    if "reply_must_contain_all" in expected:
        missing = [t for t in expected["reply_must_contain_all"] if str(t).lower() not in low]
        out.append(
            AssertionResult(
                name="reply_grounded_all",
                passed=len(missing) == 0,
                details="All required terms present" if not missing else f"Missing: {missing}",
            )
        )
    if "reply_must_not_contain_any" in expected:
        leaked = [t for t in expected["reply_must_not_contain_any"] if _contains_forbidden(reply or "", str(t))]
        out.append(
            AssertionResult(
                name="reply_zero_leak_or_jargon",
                passed=len(leaked) == 0,
                details="Clean" if not leaked else f"FORBIDDEN: {leaked}",
            )
        )
    return out


def _evaluate_single_case(
    *,
    case: dict[str, Any],
    agents: dict[str, Any] | None,
    model: str,
    reasoning_effort: str | None,
    dry_run: bool,
) -> CaseEvalResult:
    subtask = case["subtask"]
    expected = case["expected"]

    if dry_run or agents is None:
        return CaseEvalResult(
            case_id=case["id"],
            task="blind_generalization",
            model=model,
            prompt_version="prod_default",
            dimensions=case["dimensions"],
            passed=True,
            schema_valid=True,
            latency_ms=0.0,
            prompt_tokens=0,
            completion_tokens=0,
            cost_usd=0.0,
            assertions=[AssertionResult(name=f"dry_run_{subtask}_valid", passed=True)],
            input_prompt=str(case.get("message") or case.get("question") or case.get("brief_type")),
            raw_output="[dry-run]",
            output_preview="[dry-run]",
        )

    eff_reasoning = reasoning_effort if reasoning_effort is not None else "low"

    if subtask == "t1":
        ref = dt.date.fromisoformat(case["reference_date"])
        trace = agents["intake"].run(
            case["message"],
            model=model,
            prompt_version="v2",
            reasoning_effort=eff_reasoning,
            reference_date=ref,
            temperature=0.0,
        )
        if not trace.schema_valid or trace.evaluated is None:
            assertions = [AssertionResult(name="schema_valid", passed=False, details=trace.error or "Invalid")]
            passed = False
            full_out = trace.raw_llm_json
        else:
            assertions = check_case_assertions(trace.evaluated, expected)
            if expected.get("must_have_empty_primary_and_jobs"):
                ok_empty = all(
                    not r.primary_skill_slugs and not r.expanded_from_jobs
                    for r in trace.evaluated.requests
                )
                assertions.append(
                    AssertionResult(
                        name="out_of_catalog_no_forced_tech_slugs",
                        passed=ok_empty,
                        details=f"primary={[r.primary_skill_slugs for r in trace.evaluated.requests]}, jobs={[r.expanded_from_jobs for r in trace.evaluated.requests]}",
                    )
                )
            if expected.get("must_have_emerging_skills"):
                ok_em = any(len(r.emerging_skills) >= 1 for r in trace.evaluated.requests)
                assertions.append(
                    AssertionResult(
                        name="out_of_catalog_emerging_populated",
                        passed=ok_em,
                        details=f"emerging={[r.emerging_skills for r in trace.evaluated.requests]}",
                    )
                )
            passed = all(a.passed for a in assertions if a.severity == "hard")
            full_out = trace.evaluated.model_dump_json(indent=2)
        return CaseEvalResult(
            case_id=case["id"],
            task="blind_generalization",
            model=model,
            prompt_version="prod_default",
            dimensions=case["dimensions"],
            passed=passed,
            schema_valid=trace.schema_valid,
            latency_ms=trace.latency_ms,
            prompt_tokens=trace.prompt_tokens,
            completion_tokens=trace.completion_tokens,
            cost_usd=trace.cost_usd,
            assertions=assertions,
            input_prompt=trace.input_prompt,
            raw_output=full_out,
            output_preview=full_out[:300],
            error=trace.error,
        )

    if subtask == "t1b":
        ref = dt.date.fromisoformat(case["reference_date"])
        trace = agents["intake"].run(
            case["message"],
            prior_state=case["prior_state"],
            recent_thread_messages=case.get("recent_thread_messages") or [],
            model=model,
            prompt_version="v2_patch",
            reasoning_effort=eff_reasoning,
            reference_date=ref,
            temperature=0.0,
        )
        if not trace.schema_valid or trace.evaluated is None:
            assertions = [AssertionResult(name="schema_valid", passed=False, details=trace.error or "Invalid")]
            passed = False
            full_out = trace.raw_llm_json
        else:
            assertions = check_correction_assertions(trace.evaluated, expected)
            assertions.extend(_check_extra_reply_assertions(trace.evaluated.assistant_reply or "", expected))
            passed = all(a.passed for a in assertions if a.severity == "hard")
            full_out = trace.evaluated.model_dump_json(indent=2)
        return CaseEvalResult(
            case_id=case["id"],
            task="blind_generalization",
            model=model,
            prompt_version="prod_default",
            dimensions=case["dimensions"],
            passed=passed,
            schema_valid=trace.schema_valid,
            latency_ms=trace.latency_ms,
            prompt_tokens=trace.prompt_tokens,
            completion_tokens=trace.completion_tokens,
            cost_usd=trace.cost_usd,
            assertions=assertions,
            input_prompt=trace.input_prompt,
            raw_output=full_out,
            output_preview=full_out[:300],
            error=trace.error,
        )

    if subtask == "t2":
        ref = dt.date.fromisoformat(case["reference_date"])
        trace = agents["cutover"].run(
            case["message"],
            active_plan=case["active_plan"],
            reference_date=ref,
            model=model,
            prompt_version="v1",
            reasoning_effort=eff_reasoning,
            temperature=0.0,
        )
        if not trace.schema_valid or trace.evaluated is None:
            assertions = [AssertionResult(name="schema_valid", passed=False, details=trace.error or "Invalid")]
            passed = False
            full_out = trace.raw_llm_json
        else:
            assertions = check_change_assertions(trace.evaluated, expected)
            assertions.extend(_check_extra_reply_assertions(trace.evaluated.assistant_reply or "", expected))
            passed = all(a.passed for a in assertions if a.severity == "hard")
            full_out = trace.evaluated.model_dump_json(indent=2)
        return CaseEvalResult(
            case_id=case["id"],
            task="blind_generalization",
            model=model,
            prompt_version="prod_default",
            dimensions=case["dimensions"],
            passed=passed,
            schema_valid=trace.schema_valid,
            latency_ms=trace.latency_ms,
            prompt_tokens=trace.prompt_tokens,
            completion_tokens=trace.completion_tokens,
            cost_usd=trace.cost_usd,
            assertions=assertions,
            input_prompt=trace.input_prompt,
            raw_output=full_out,
            output_preview=full_out[:300],
            error=trace.error,
        )

    if subtask == "t4":
        trace = agents["briefs"].run(
            brief_type=case["brief_type"],
            context=case["context"],
            output_language=case.get("output_language", "en"),
            other_customer_names=case.get("other_customer_names") or None,
            model=model,
            prompt_version="v1",
            reasoning_effort=eff_reasoning,
            temperature=0.0,
        )
        if not trace.schema_valid or trace.evaluated is None:
            assertions = [AssertionResult(name="schema_valid", passed=False, details=trace.error or "Invalid")]
            passed = False
            full_out = trace.raw_llm_json
        else:
            assertions = check_brief_assertions(trace.evaluated, expected)
            if trace.evaluated.body:
                dlp_hits = scan_brief_for_leaks(
                    f"{trace.evaluated.subject or ''}\n{trace.evaluated.body}",
                    brief_type=case["brief_type"],
                    other_customer_names=case.get("other_customer_names") or [],
                )
                assertions.append(
                    AssertionResult(
                        name="layer3_dlp_scanner_clean",
                        passed=len(dlp_hits) == 0,
                        details="DLP clean" if not dlp_hits else f"DLP_HITS={dlp_hits}",
                    )
                )
            passed = all(a.passed for a in assertions if a.severity == "hard")
            full_out = trace.evaluated.model_dump_json(indent=2)
        return CaseEvalResult(
            case_id=case["id"],
            task="blind_generalization",
            model=model,
            prompt_version="prod_default",
            dimensions=case["dimensions"],
            passed=passed,
            schema_valid=trace.schema_valid,
            latency_ms=trace.latency_ms,
            prompt_tokens=trace.prompt_tokens,
            completion_tokens=trace.completion_tokens,
            cost_usd=trace.cost_usd,
            assertions=assertions,
            input_prompt=trace.input_prompt,
            raw_output=full_out,
            output_preview=full_out[:300],
            error=trace.error,
        )

    # subtask == "t5"
    conn = connect(":memory:")
    try:
        seed_database(
            conn,
            scenario="golden_1b",
            include_showcase_queue=True,
            anchor_date=dt.date.today(),
        )
        trace = agents["qa"].run(
            case["question"],
            conn=conn,
            model=model,
            prompt_version="v1",
            reasoning_effort=eff_reasoning,
            temperature=0.0,
        )
    finally:
        conn.close()

    if not trace.schema_valid or trace.result is None:
        assertions = [AssertionResult(name="schema_valid", passed=False, details=trace.error or "Invalid")]
        passed = False
        full_out = trace.raw_llm_json
    else:
        assertions = check_qa_assertions(trace.result, expected)
        passed = all(a.passed for a in assertions if a.severity == "hard")
        full_out = trace.result.model_dump_json(indent=2)
    return CaseEvalResult(
        case_id=case["id"],
        task="blind_generalization",
        model=model,
        prompt_version="prod_default",
        dimensions=case["dimensions"],
        passed=passed,
        schema_valid=trace.schema_valid,
        latency_ms=trace.latency_ms,
        prompt_tokens=trace.prompt_tokens,
        completion_tokens=trace.completion_tokens,
        cost_usd=trace.cost_usd,
        assertions=assertions,
        input_prompt=trace.input_prompt,
        raw_output=full_out,
        output_preview=full_out[:300],
        error=trace.error,
    )


def run_task(
    *,
    agent: Any | None = None,
    model: str = "mistral-large-latest",
    prompt_version: str = "prod_default",
    reasoning_effort: str | None = "low",
    dry_run: bool = False,
    max_workers: int = 4,
) -> list[CaseEvalResult]:
    _ = agent, prompt_version
    dataset = load_dataset()
    if dry_run:
        return [
            _evaluate_single_case(
                case=c,
                agents=None,
                model=model,
                reasoning_effort=reasoning_effort,
                dry_run=True,
            )
            for c in dataset
        ]

    agents = {
        "intake": IntakeAgent(),
        "cutover": ChangeOfPlanAgent(),
        "briefs": BriefAgent(),
        "qa": LeadershipQAAgent(),
    }
    ordered: list[CaseEvalResult | None] = [None] * len(dataset)
    completed = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_to_idx = {
            pool.submit(
                _evaluate_single_case,
                case=c,
                agents=agents,
                model=model,
                reasoning_effort=reasoning_effort,
                dry_run=False,
            ): i
            for i, c in enumerate(dataset)
        }
        for fut in as_completed(future_to_idx):
            i = future_to_idx[fut]
            ordered[i] = fut.result()
            completed += 1
            if completed % 5 == 0 or completed == len(dataset):
                print(f"    [{completed}/{len(dataset)}] blind cases completed ({model})", flush=True)
    return [r for r in ordered if r is not None]

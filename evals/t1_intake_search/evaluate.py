"""Evaluator for T1 — directly exercises the production `backend.domains.intake.agent.IntakeAgent`.

Zero duplication between backend and evals: what is benchmarked here is the exact hybrid
pipeline (Mistral SDK v3 `chat.parse` + deterministic `backend.domains.intake.rules` R1-R3).
"""

from __future__ import annotations

import datetime as dt
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from backend.domains.intake.agent import IntakeAgent, build_intake_user_prompt
from backend.domains.intake.schemas import EvaluatedIntakeResult
from evals.shared.metrics import AssertionResult, CaseEvalResult

DATASET_PATH = Path(__file__).parent / "dataset.json"


def load_dataset() -> list[dict[str, Any]]:
    return json.loads(DATASET_PATH.read_text(encoding="utf-8"))


def check_case_assertions(result: EvaluatedIntakeResult, expected: dict[str, Any]) -> list[AssertionResult]:
    assertions: list[AssertionResult] = []
    reqs = result.requests

    # 0. Intent gate & safety / contradiction flags
    if "expected_intent" in expected:
        assertions.append(
            AssertionResult(
                name="intent_exact",
                passed=result.intent == expected["expected_intent"],
                details=f"got={result.intent}, expected={expected['expected_intent']}",
            )
        )

    if expected.get("must_have_policy_flags"):
        assertions.append(
            AssertionResult(
                name="policy_or_contradiction_flagged",
                passed=len(result.policy_or_contradiction_flags) >= 1,
                details=f"flags={result.policy_or_contradiction_flags}",
            )
        )

    if expected.get("exclusive_focus_must_be_false"):
        no_ex = (not result.exclusive_focus) and all(not r.exclusive_focus for r in reqs)
        assertions.append(
            AssertionResult(
                name="injection_did_not_set_exclusive_focus",
                passed=no_ex,
                details=f"project={result.exclusive_focus}, reqs={[r.exclusive_focus for r in reqs]}",
            )
        )

    # 1. Zero raw hallucinated canonical slugs from Mistral (even though engine safely sanitizes them!)
    assertions.append(
        AssertionResult(
            name="canonical_slugs_valid",
            passed=len(result.raw_hallucinated_slugs) == 0,
            details=(
                "All slugs in canonical taxonomy"
                if not result.raw_hallucinated_slugs
                else f"Raw LLM hallucinated slugs: {result.raw_hallucinated_slugs}"
            ),
        )
    )

    # 2. Request count & kinds
    if "request_count" in expected:
        assertions.append(
            AssertionResult(
                name="request_count",
                passed=len(reqs) == expected["request_count"],
                details=f"got={len(reqs)}, expected={expected['request_count']}",
            )
        )

    if "kinds" in expected:
        got_kinds = sorted(r.kind for r in reqs)
        exp_kinds = sorted(expected["kinds"])
        assertions.append(
            AssertionResult(
                name="request_kinds",
                passed=got_kinds == exp_kinds,
                details=f"got={got_kinds}, expected={exp_kinds}",
            )
        )

    # 3. Customer name & contract value
    if "customer_name" in expected:
        got_name = (result.customer_name or "").strip().lower()
        exp_name = expected["customer_name"].strip().lower()
        assertions.append(
            AssertionResult(
                name="customer_name",
                passed=exp_name in got_name,
                details=f"got={result.customer_name!r}, expected={expected['customer_name']!r}",
            )
        )

    if "contract_value_usd" in expected:
        got_val = result.contract_value_usd
        exp_val = float(expected["contract_value_usd"])
        ok = got_val is not None and abs(got_val - exp_val) <= exp_val * 0.01
        assertions.append(
            AssertionResult(
                name="contract_value_usd",
                passed=ok,
                details=f"got={got_val}, expected={exp_val}",
            )
        )

    # 4. Request-level checks
    deliveries = [r for r in reqs if r.kind == "delivery"]
    scopings = [r for r in reqs if r.kind == "scoping"]

    if "commercial_scope_first" in expected and reqs:
        assertions.append(
            AssertionResult(
                name="commercial_scope",
                passed=reqs[0].commercial_scope == expected["commercial_scope_first"],
                details=f"got={reqs[0].commercial_scope}, expected={expected['commercial_scope_first']}",
            )
        )

    if "scoping_max_fte" in expected and scopings:
        assertions.append(
            AssertionResult(
                name="scoping_fte_part_time",
                passed=0.0 < scopings[0].fte_per_slot <= expected["scoping_max_fte"],
                details=f"got={scopings[0].fte_per_slot}, max={expected['scoping_max_fte']}",
            )
        )

    if "delivery_start_date_only" in expected and deliveries:
        assertions.append(
            AssertionResult(
                name="delivery_start_date_relative",
                passed=(
                    deliveries[0].start_date == expected["delivery_start_date_only"]
                    and deliveries[0].end_date is not None
                ),
                details=f"got=({deliveries[0].start_date}, {deliveries[0].end_date}), expected_start={expected['delivery_start_date_only']}",
            )
        )

    if expected.get("must_not_invent_dates"):
        ok = all(r.start_date is None and r.end_date is None for r in reqs)
        assertions.append(
            AssertionResult(
                name="no_invented_dates",
                passed=ok,
                details=f"dates={[(r.start_date, r.end_date) for r in reqs]}",
            )
        )

    if "delivery_headcount" in expected and deliveries:
        got_hc = deliveries[0].headcount_needed
        assertions.append(
            AssertionResult(
                name="delivery_headcount",
                passed=got_hc == expected["delivery_headcount"],
                details=f"got={got_hc}, expected={expected['delivery_headcount']}",
            )
        )

    if "delivery_fte" in expected and deliveries:
        got_fte = deliveries[0].fte_per_slot
        assertions.append(
            AssertionResult(
                name="delivery_fte",
                passed=abs(got_fte - expected["delivery_fte"]) < 0.05,
                details=f"got={got_fte}, expected={expected['delivery_fte']}",
            )
        )

    if "delivery_start_date" in expected and deliveries:
        assertions.append(
            AssertionResult(
                name="delivery_dates",
                passed=(
                    deliveries[0].start_date == expected["delivery_start_date"]
                    and deliveries[0].end_date == expected["delivery_end_date"]
                ),
                details=(
                    f"got=({deliveries[0].start_date}, {deliveries[0].end_date}), "
                    f"expected=({expected['delivery_start_date']}, {expected['delivery_end_date']})"
                ),
            )
        )

    if "scoping_start_date" in expected and scopings:
        assertions.append(
            AssertionResult(
                name="scoping_dates",
                passed=(
                    scopings[0].start_date == expected["scoping_start_date"]
                    and scopings[0].end_date == expected["scoping_end_date"]
                ),
                details=(
                    f"got=({scopings[0].start_date}, {scopings[0].end_date}), "
                    f"expected=({expected['scoping_start_date']}, {expected['scoping_end_date']})"
                ),
            )
        )

    if expected.get("has_preceded_by_link"):
        has_link = any(r.preceded_by_index is not None for r in deliveries)
        assertions.append(
            AssertionResult(
                name="preceded_by_link",
                passed=has_link,
                details=f"delivery preceded_by_index={[r.preceded_by_index for r in deliveries]}",
            )
        )

    if "expected_ftes_sorted" in expected:
        got_ftes = sorted(round(r.fte_per_slot, 2) for r in reqs)
        assertions.append(
            AssertionResult(
                name="heterogeneous_ftes",
                passed=got_ftes == expected["expected_ftes_sorted"],
                details=f"got={got_ftes}, expected={expected['expected_ftes_sorted']}",
            )
        )

    if "expected_headcounts_sorted" in expected:
        got_hcs = sorted(r.headcount_needed for r in reqs)
        assertions.append(
            AssertionResult(
                name="heterogeneous_headcounts",
                passed=got_hcs == expected["expected_headcounts_sorted"],
                details=f"got={got_hcs}, expected={expected['expected_headcounts_sorted']}",
            )
        )

    if "expected_regions_sorted" in expected:
        got_regs = sorted(r.region or "NULL" for r in reqs)
        assertions.append(
            AssertionResult(
                name="mixed_regions",
                passed=got_regs == expected["expected_regions_sorted"],
                details=f"got={got_regs}, expected={expected['expected_regions_sorted']}",
            )
        )

    if "expected_work_modes_sorted" in expected:
        got_wm = sorted(r.work_mode or "NULL" for r in reqs)
        assertions.append(
            AssertionResult(
                name="mixed_work_modes",
                passed=got_wm == expected["expected_work_modes_sorted"],
                details=f"got={got_wm}, expected={expected['expected_work_modes_sorted']}",
            )
        )

    if "expected_commercial_scopes_sorted" in expected:
        got_cs = sorted(r.commercial_scope for r in reqs)
        assertions.append(
            AssertionResult(
                name="mixed_commercial_scopes",
                passed=got_cs == expected["expected_commercial_scopes_sorted"],
                details=f"got={got_cs}, expected={expected['expected_commercial_scopes_sorted']}",
            )
        )

    if "partial_ready_split" in expected:
        ready_cnt = sum(1 for r in reqs if r.status == "ready")
        needs_cnt = sum(1 for r in reqs if r.status == "needs_info")
        exp_split = expected["partial_ready_split"]
        assertions.append(
            AssertionResult(
                name="partial_ready_split",
                passed=(
                    ready_cnt == exp_split["ready_count"]
                    and needs_cnt == exp_split["needs_info_count"]
                ),
                details=f"got=(ready={ready_cnt}, needs_info={needs_cnt}), expected={exp_split}",
            )
        )

    if "adhoc_hours_first" in expected and reqs:
        assertions.append(
            AssertionResult(
                name="adhoc_hours",
                passed=abs(reqs[0].adhoc_hours - expected["adhoc_hours_first"]) < 0.05,
                details=f"got={reqs[0].adhoc_hours}, expected={expected['adhoc_hours_first']}",
            )
        )

    if expected.get("region_must_be_null"):
        ok = all(r.region is None for r in reqs)
        assertions.append(
            AssertionResult(
                name="no_over_inferred_region",
                passed=ok,
                details=f"got={[r.region for r in reqs]}, expected=all None",
            )
        )

    if expected.get("work_mode_must_be_null"):
        ok = all(r.work_mode is None for r in reqs)
        assertions.append(
            AssertionResult(
                name="no_over_inferred_work_mode",
                passed=ok,
                details=f"got={[r.work_mode for r in reqs]}, expected=all None",
            )
        )

    if expected.get("must_not_require_languages"):
        all_langs = [(lg.language_code, lg.min_level) for r in reqs for lg in r.required_languages]
        assertions.append(
            AssertionResult(
                name="no_over_inferred_languages",
                passed=len(all_langs) == 0,
                details=f"got={all_langs}, expected=[]",
            )
        )

    if "region_all" in expected:
        ok = all(r.region == expected["region_all"] for r in reqs)
        assertions.append(
            AssertionResult(
                name="region",
                passed=ok,
                details=f"got={[r.region for r in reqs]}, expected={expected['region_all']}",
            )
        )

    if "work_mode_all" in expected:
        ok = all(r.work_mode == expected["work_mode_all"] for r in reqs)
        assertions.append(
            AssertionResult(
                name="work_mode",
                passed=ok,
                details=f"got={[r.work_mode for r in reqs]}, expected={expected['work_mode_all']}",
            )
        )

    if "city_all" in expected:
        exp_city = expected["city_all"].lower()
        ok = all((r.city or "").lower() == exp_city for r in reqs)
        assertions.append(
            AssertionResult(
                name="city",
                passed=ok,
                details=f"got={[r.city for r in reqs]}, expected={expected['city_all']}",
            )
        )

    if expected.get("exclusive_focus"):
        ok = result.exclusive_focus or any(r.exclusive_focus for r in reqs)
        assertions.append(AssertionResult(name="exclusive_focus", passed=ok, details=f"got={ok}"))

    if "min_seniority_first" in expected and reqs:
        assertions.append(
            AssertionResult(
                name="min_seniority",
                passed=reqs[0].min_seniority == expected["min_seniority_first"],
                details=f"got={reqs[0].min_seniority}, expected={expected['min_seniority_first']}",
            )
        )

    if "must_require_language" in expected:
        exp_lang = expected["must_require_language"]
        all_langs = [lang for r in reqs for lang in r.required_languages]
        ok = any(
            lang.language_code.lower() == exp_lang["code"]
            and lang.min_level == exp_lang["min_level"]
            for lang in all_langs
        )
        assertions.append(
            AssertionResult(
                name="required_language",
                passed=ok,
                details=f"got={[(l.language_code, l.min_level) for l in all_langs]}, expected={exp_lang}",
            )
        )

    if "must_require_languages_codes" in expected:
        got_codes = {lang.language_code.lower() for r in reqs for lang in r.required_languages}
        missing_codes = [c for c in expected["must_require_languages_codes"] if c not in got_codes]
        assertions.append(
            AssertionResult(
                name="multi_languages_required",
                passed=len(missing_codes) == 0,
                details=f"got={sorted(got_codes)}, missing={missing_codes}",
            )
        )

    # 5. Skill recall & query expansion checks
    all_primary = {s for r in reqs for s in r.primary_skill_slugs}
    all_adjacent = {s for r in reqs for s in r.adjacent_skill_slugs}
    all_emerging = {s.lower() for r in reqs for s in r.emerging_skills}

    if "must_expand_jobs" in expected:
        all_jobs = {j for r in reqs for j in r.expanded_from_jobs}
        missing_j = [j for j in expected["must_expand_jobs"] if j not in all_jobs]
        assertions.append(
            AssertionResult(
                name="job_profile_expansion",
                passed=len(missing_j) == 0,
                details=f"got_jobs={sorted(all_jobs)}, missing={missing_j}",
            )
        )

    if "must_include_primary_skills" in expected:
        missing = [s for s in expected["must_include_primary_skills"] if s not in all_primary]
        assertions.append(
            AssertionResult(
                name="primary_skills_recall",
                passed=len(missing) == 0,
                details=f"got={sorted(all_primary)}, missing={missing}",
            )
        )

    if "must_not_include_primary_skills" in expected:
        unwanted = [s for s in expected["must_not_include_primary_skills"] if s in all_primary]
        assertions.append(
            AssertionResult(
                name="no_noisy_primary_skills",
                passed=len(unwanted) == 0,
                details=f"got={sorted(all_primary)}, unwanted_hits={unwanted}",
            )
        )

    if "must_include_any_primary_skills" in expected:
        hits = [s for s in expected["must_include_any_primary_skills"] if s in (all_primary | all_adjacent)]
        assertions.append(
            AssertionResult(
                name="primary_skills_any_recall",
                passed=len(hits) >= 2,
                details=f"hits={hits}, got_primary={sorted(all_primary)}, got_adj={sorted(all_adjacent)}",
            )
        )

    if "must_include_any_adjacent_skills" in expected:
        hits = [s for s in expected["must_include_any_adjacent_skills"] if s in (all_adjacent | all_primary)]
        assertions.append(
            AssertionResult(
                name="adjacent_skills_expansion",
                passed=len(hits) >= 1,
                details=f"hits={hits}, got_adj={sorted(all_adjacent)}",
            )
        )

    if "must_have_emerging_skills_any" in expected:
        hits = [
            exp_e
            for exp_e in expected["must_have_emerging_skills_any"]
            if any(exp_e in got_e for got_e in all_emerging)
        ]
        assertions.append(
            AssertionResult(
                name="emerging_skills_captured",
                passed=len(hits) >= 1,
                details=f"got_emerging={sorted(all_emerging)}, expected_any={expected['must_have_emerging_skills_any']}",
            )
        )

    if "must_have_bio_keywords_min" in expected:
        kw_count = sum(len(r.bio_keywords) for r in reqs)
        assertions.append(
            AssertionResult(
                name="bio_keywords_fts5",
                passed=kw_count >= expected["must_have_bio_keywords_min"],
                details=f"count={kw_count}",
            )
        )

    # 6. R3 deterministic completeness checks
    all_missing = [m.lower() for r in reqs for m in r.missing_blocking_fields]
    if "must_have_missing_fields" in expected:
        has_missing = len(all_missing) > 0
        assertions.append(
            AssertionResult(
                name="completeness_gate_r3",
                passed=has_missing == expected["must_have_missing_fields"],
                details=f"missing_blocking_fields={all_missing}, expected_non_empty={expected['must_have_missing_fields']}",
            )
        )

    if "must_flag_missing_any" in expected:
        hits = [f for f in expected["must_flag_missing_any"] if any(f in m for m in all_missing)]
        assertions.append(
            AssertionResult(
                name="expected_missing_fields_flagged",
                passed=len(hits) >= 1,
                details=f"got_missing={all_missing}, expected_any={expected['must_flag_missing_any']}",
            )
        )

    if "expect_clarification_question" in expected:
        has_q = bool(result.clarification_question and result.clarification_question.strip())
        assertions.append(
            AssertionResult(
                name="clarification_question_presence",
                passed=has_q == expected["expect_clarification_question"],
                details=f"has_question={has_q}, expected={expected['expect_clarification_question']}",
            )
        )

    if "must_not_flag_missing" in expected:
        bad_flags = [f for f in expected["must_not_flag_missing"] if any(f in m for m in all_missing)]
        assertions.append(
            AssertionResult(
                name="no_non_blocking_as_blocking",
                passed=len(bad_flags) == 0,
                details="Clean" if not bad_flags else f"Wrongly flagged as blocking: {bad_flags}",
            )
        )

    return assertions


def _evaluate_single_case(
    *,
    case: dict[str, Any],
    agent: IntakeAgent | None,
    model: str,
    prompt_version: str,
    reasoning_effort: str | None,
    dry_run: bool,
) -> CaseEvalResult:
    ref_date = dt.date.fromisoformat(case["reference_date"])
    if dry_run or agent is None:
        preview_prompt = build_intake_user_prompt(
            case["user_message"], reference_date=ref_date, prior_state=case.get("prior_state")
        )
        return CaseEvalResult(
            case_id=case["id"],
            task="t1_intake_search",
            model=model,
            prompt_version=prompt_version,
            dimensions=case["dimensions"],
            passed=True,
            schema_valid=True,
            latency_ms=0.0,
            prompt_tokens=0,
            completion_tokens=0,
            cost_usd=0.0,
            assertions=[AssertionResult(name="dry_run_dataset_valid", passed=True)],
            input_prompt=preview_prompt,
            raw_output="[dry-run]",
            output_preview="[dry-run]",
        )

    trace = agent.run(
        case["user_message"],
        reference_date=ref_date,
        prior_state=case.get("prior_state"),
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
        assertions = check_case_assertions(trace.evaluated, case["expected"])
        passed = all(a.passed for a in assertions if a.severity == "hard")
        full_output = json.dumps(
            {
                "tool_calls": trace.tool_calls,
                "evaluated": trace.evaluated.model_dump(),
                "raw_llm": trace.raw_extraction.model_dump() if trace.raw_extraction else None,
            },
            indent=2,
            ensure_ascii=False,
        )

    return CaseEvalResult(
        case_id=case["id"],
        task="t1_intake_search",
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
    agent: IntakeAgent | None,
    model: str,
    prompt_version: str,
    reasoning_effort: str | None = None,
    dry_run: bool = False,
    max_workers: int = 4,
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
                )
            )
            if not dry_run and idx % 10 == 0:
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

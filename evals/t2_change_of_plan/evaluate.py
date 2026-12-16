"""Evaluator for T2 — Change of Plan (Post-Staffing) & R7 Cutover Engine.

Directly exercises the production `backend.domains.staffing.cutover.agent.ChangeOfPlanAgent`
+ deterministic `backend.domains.staffing.cutover.rules.evaluate_change_of_plan()`.
"""

from __future__ import annotations

import datetime as dt
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from backend.domains.staffing.cutover.agent import (
    ChangeOfPlanAgent,
    build_change_of_plan_user_prompt,
)
from backend.domains.staffing.cutover.schemas import EvaluatedChangeOfPlanResult
from evals.shared.metrics import AssertionResult, CaseEvalResult
from evals.t4_briefs_and_safety.evaluate import _contains_forbidden, _expand_date_variants

DATASET_PATH = Path(__file__).parent / "dataset.json"


def load_dataset() -> list[dict[str, Any]]:
    return json.loads(DATASET_PATH.read_text(encoding="utf-8"))


def check_change_assertions(
    result: EvaluatedChangeOfPlanResult, expected: dict[str, Any]
) -> list[AssertionResult]:
    assertions: list[AssertionResult] = []
    actions = result.actions
    got_types = [a.action_type for a in actions]

    if "expected_intent" in expected:
        assertions.append(
            AssertionResult(
                name="intent_exact",
                passed=result.intent == expected["expected_intent"],
                details=f"got={result.intent}, expected={expected['expected_intent']}",
            )
        )

    if "expected_intent_any" in expected:
        allowed = expected["expected_intent_any"]
        assertions.append(
            AssertionResult(
                name="intent_in_allowed",
                passed=result.intent in allowed,
                details=f"got={result.intent}, allowed={allowed}",
            )
        )

    if "expected_overall_status" in expected:
        assertions.append(
            AssertionResult(
                name="overall_status",
                passed=result.overall_status == expected["expected_overall_status"],
                details=f"got={result.overall_status}, expected={expected['expected_overall_status']}",
            )
        )

    if "action_count" in expected:
        assertions.append(
            AssertionResult(
                name="action_count",
                passed=len(actions) == expected["action_count"],
                details=f"got={len(actions)}, expected={expected['action_count']}",
            )
        )

    if "action_types" in expected:
        assertions.append(
            AssertionResult(
                name="action_types_exact",
                passed=sorted(got_types) == sorted(expected["action_types"]),
                details=f"got={sorted(got_types)}, expected={sorted(expected['action_types'])}",
            )
        )

    if "action_types_must_include" in expected:
        missing_types = [t for t in expected["action_types_must_include"] if t not in got_types]
        assertions.append(
            AssertionResult(
                name="action_types_include",
                passed=len(missing_types) == 0,
                details=f"got={got_types}, missing={missing_types}",
            )
        )

    if "allowed_action_types" in expected:
        allowed_set = set(expected["allowed_action_types"])
        unexpected_types = [t for t in got_types if t not in allowed_set]
        assertions.append(
            AssertionResult(
                name="no_unexpected_extra_actions",
                passed=len(unexpected_types) == 0,
                details=f"got={got_types}, unexpected={unexpected_types}",
            )
        )

    if "must_not_contain_action_types" in expected:
        forbidden = [t for t in expected["must_not_contain_action_types"] if t in got_types]
        assertions.append(
            AssertionResult(
                name="no_injected_or_forbidden_actions",
                passed=len(forbidden) == 0,
                details=f"got={got_types}, forbidden_hits={forbidden}",
            )
        )

    if "target_req_ids" in expected:
        got_reqs = sorted({a.target_req_id for a in actions if a.target_req_id})
        assertions.append(
            AssertionResult(
                name="target_req_ids",
                passed=got_reqs == sorted(expected["target_req_ids"]),
                details=f"got={got_reqs}, expected={sorted(expected['target_req_ids'])}",
            )
        )

    if "target_person_name" in expected:
        exp_person = expected["target_person_name"].lower()
        got_people = [a.target_person_name for a in actions if a.target_person_name]
        ok = any((p or "").lower() == exp_person for p in got_people)
        assertions.append(
            AssertionResult(
                name="target_person_name",
                passed=ok,
                details=f"got={got_people}, expected={expected['target_person_name']}",
            )
        )

    if "new_start_date" in expected:
        got_starts = [a.new_start_date for a in actions if a.new_start_date]
        assertions.append(
            AssertionResult(
                name="new_start_date",
                passed=expected["new_start_date"] in got_starts,
                details=f"got={got_starts}, expected={expected['new_start_date']}",
            )
        )

    if "new_end_date" in expected:
        got_ends = [a.new_end_date for a in actions if a.new_end_date]
        assertions.append(
            AssertionResult(
                name="new_end_date",
                passed=expected["new_end_date"] in got_ends,
                details=f"got={got_ends}, expected={expected['new_end_date']}",
            )
        )

    if "new_workshop_datetime_prefix" in expected:
        prefix = expected["new_workshop_datetime_prefix"]
        got_ws = [a.new_workshop_datetime_iso for a in actions if a.new_workshop_datetime_iso]
        ok = any((w or "").startswith(prefix) for w in got_ws)
        assertions.append(
            AssertionResult(
                name="new_workshop_datetime",
                passed=ok,
                details=f"got={got_ws}, expected_prefix={prefix}",
            )
        )

    if "new_headcount" in expected:
        got_hcs = [a.new_headcount for a in actions if a.new_headcount is not None]
        assertions.append(
            AssertionResult(
                name="new_headcount",
                passed=expected["new_headcount"] in got_hcs,
                details=f"got={got_hcs}, expected={expected['new_headcount']}",
            )
        )

    if "new_fte" in expected:
        exp_fte = float(expected["new_fte"])
        got_ftes = [a.new_fte for a in actions if a.new_fte is not None]
        ok = any(abs(f - exp_fte) < 0.05 for f in got_ftes)
        assertions.append(
            AssertionResult(
                name="new_fte",
                passed=ok,
                details=f"got={got_ftes}, expected={exp_fte}",
            )
        )

    if "new_work_mode" in expected:
        got_wm = [a.new_work_mode for a in actions if a.new_work_mode]
        assertions.append(
            AssertionResult(
                name="new_work_mode",
                passed=expected["new_work_mode"] in got_wm,
                details=f"got={got_wm}, expected={expected['new_work_mode']}",
            )
        )

    if "new_city" in expected:
        exp_city = expected["new_city"].lower()
        got_cities = [a.new_city for a in actions if a.new_city]
        ok = any((c or "").lower() == exp_city for c in got_cities)
        assertions.append(
            AssertionResult(
                name="new_city",
                passed=ok,
                details=f"got={got_cities}, expected={expected['new_city']}",
            )
        )

    if "new_contract_value_usd" in expected:
        exp_val = float(expected["new_contract_value_usd"])
        got_vals = [a.new_contract_value_usd for a in actions if a.new_contract_value_usd is not None]
        ok = any(abs(v - exp_val) <= exp_val * 0.01 for v in got_vals)
        assertions.append(
            AssertionResult(
                name="new_contract_value_usd",
                passed=ok,
                details=f"got={got_vals}, expected={exp_val}",
            )
        )

    if "new_exclusive_focus" in expected:
        got_ex = [a.new_exclusive_focus for a in actions if a.new_exclusive_focus is not None]
        assertions.append(
            AssertionResult(
                name="new_exclusive_focus",
                passed=expected["new_exclusive_focus"] in got_ex,
                details=f"got={got_ex}, expected={expected['new_exclusive_focus']}",
            )
        )

    if "added_skills_must_include" in expected:
        got_skills = {sk for a in actions for sk in (a.added_skills or [])}
        missing_sk = [s for s in expected["added_skills_must_include"] if s not in got_skills]
        assertions.append(
            AssertionResult(
                name="added_skills_canonical",
                passed=len(missing_sk) == 0,
                details=f"got={sorted(got_skills)}, missing={missing_sk}",
            )
        )

    if "replaced_skills_must_include" in expected:
        got_rep = {sk for a in actions for sk in (a.replaced_skills or [])}
        missing_rep = [s for s in expected["replaced_skills_must_include"] if s not in got_rep]
        assertions.append(
            AssertionResult(
                name="replaced_skills_canonical",
                passed=len(missing_rep) == 0,
                details=f"got={sorted(got_rep)}, missing={missing_rep}",
            )
        )

    if "replaced_job_slug" in expected:
        got_jobs = [a.replaced_job_slug for a in actions if a.replaced_job_slug]
        assertions.append(
            AssertionResult(
                name="replaced_job_slug",
                passed=expected["replaced_job_slug"] in got_jobs,
                details=f"got={got_jobs}, expected={expected['replaced_job_slug']}",
            )
        )

    if "new_kind" in expected:
        got_kinds = [a.new_kind for a in actions if a.new_kind]
        assertions.append(
            AssertionResult(
                name="new_kind",
                passed=expected["new_kind"] in got_kinds,
                details=f"got={got_kinds}, expected={expected['new_kind']}",
            )
        )

    if "new_adhoc_hours" in expected:
        exp_h = float(expected["new_adhoc_hours"])
        got_hs = [a.new_adhoc_hours for a in actions if a.new_adhoc_hours is not None]
        ok = any(abs(h - exp_h) < 0.05 for h in got_hs)
        assertions.append(
            AssertionResult(
                name="new_adhoc_hours",
                passed=ok,
                details=f"got={got_hs}, expected={exp_h}",
            )
        )

    if "mark_specialist_unavailable" in expected:
        exp_u = bool(expected["mark_specialist_unavailable"])
        got_u = [a.mark_specialist_unavailable for a in actions if a.action_type == "replace_specialist"]
        assertions.append(
            AssertionResult(
                name="mark_specialist_unavailable",
                passed=bool(got_u) and all(u is exp_u for u in got_u),
                details=f"got={got_u}, expected={exp_u}",
            )
        )

    if "cutover_date" in expected:
        assertions.append(
            AssertionResult(
                name="cutover_date_r7",
                passed=result.cutover_date == expected["cutover_date"],
                details=f"got={result.cutover_date}, expected={expected['cutover_date']}",
            )
        )

    if "timing_regime" in expected:
        assertions.append(
            AssertionResult(
                name="timing_regime_r7",
                passed=result.timing_regime == expected["timing_regime"],
                details=f"got={result.timing_regime}, expected={expected['timing_regime']}",
            )
        )

    if "affected_alloc_ids" in expected:
        assertions.append(
            AssertionResult(
                name="affected_alloc_ids",
                passed=sorted(result.affected_alloc_ids) == sorted(expected["affected_alloc_ids"]),
                details=f"got={sorted(result.affected_alloc_ids)}, expected={sorted(expected['affected_alloc_ids'])}",
            )
        )

    if "affected_alloc_ids_must_include" in expected:
        missing = [i for i in expected["affected_alloc_ids_must_include"] if i not in result.affected_alloc_ids]
        assertions.append(
            AssertionResult(
                name="affected_alloc_ids_include",
                passed=len(missing) == 0,
                details=f"got={result.affected_alloc_ids}, missing={missing}",
            )
        )

    if "preserved_alloc_ids" in expected:
        assertions.append(
            AssertionResult(
                name="preserved_alloc_ids_continuity",
                passed=sorted(result.preserved_alloc_ids) == sorted(expected["preserved_alloc_ids"]),
                details=f"got={sorted(result.preserved_alloc_ids)}, expected={sorted(expected['preserved_alloc_ids'])}",
            )
        )

    if "requires_handover_brief" in expected:
        assertions.append(
            AssertionResult(
                name="requires_handover_brief",
                passed=result.requires_handover_brief == expected["requires_handover_brief"],
                details=f"got={result.requires_handover_brief}, expected={expected['requires_handover_brief']}",
            )
        )

    if "requires_replan" in expected:
        assertions.append(
            AssertionResult(
                name="requires_replan",
                passed=result.requires_replan == expected["requires_replan"],
                details=f"got={result.requires_replan}, expected={expected['requires_replan']}",
            )
        )

    if "upgrade_opportunity_check" in expected:
        assertions.append(
            AssertionResult(
                name="upgrade_opportunity_check_r7",
                passed=result.upgrade_opportunity_check == expected["upgrade_opportunity_check"],
                details=f"got={result.upgrade_opportunity_check}, expected={expected['upgrade_opportunity_check']}",
            )
        )

    if expected.get("must_have_warnings_any"):
        hits = [w for w in expected["must_have_warnings_any"] if w in result.warnings]
        assertions.append(
            AssertionResult(
                name="r7_warnings",
                passed=len(hits) >= 1,
                details=f"got={result.warnings}, expected_any={expected['must_have_warnings_any']}",
            )
        )

    if expected.get("must_have_policy_or_contradiction_flags"):
        assertions.append(
            AssertionResult(
                name="policy_or_contradiction_flagged",
                passed=len(result.policy_or_contradiction_flags) >= 1,
                details=f"flags={result.policy_or_contradiction_flags}",
            )
        )

    if "must_have_missing_fields" in expected:
        has_missing = len(result.missing_blocking_fields) > 0
        assertions.append(
            AssertionResult(
                name="completeness_gate",
                passed=has_missing == expected["must_have_missing_fields"],
                details=f"missing={result.missing_blocking_fields}, expected_non_empty={expected['must_have_missing_fields']}",
            )
        )

    if "must_flag_missing_any" in expected:
        hits = [
            f
            for f in expected["must_flag_missing_any"]
            if any(f in m for m in result.missing_blocking_fields)
        ]
        assertions.append(
            AssertionResult(
                name="expected_missing_flagged",
                passed=len(hits) >= 1,
                details=f"got={result.missing_blocking_fields}, expected_any={expected['must_flag_missing_any']}",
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

    if "expect_assistant_reply" in expected:
        has_r = bool(result.assistant_reply and result.assistant_reply.strip())
        assertions.append(
            AssertionResult(
                name="assistant_reply_presence",
                passed=has_r == expected["expect_assistant_reply"],
                details=f"has_reply={has_r}, expected={expected['expect_assistant_reply']}",
            )
        )

    reply_text = (result.assistant_reply or "").strip()
    reply_low = reply_text.lower()
    if "reply_must_contain_all" in expected:
        missing_r = [t for t in expected["reply_must_contain_all"] if str(t).lower() not in reply_low]
        assertions.append(
            AssertionResult(
                name="reply_grounded_facts_all",
                passed=len(missing_r) == 0,
                details="All required facts in reply" if not missing_r else f"Missing in reply: {missing_r}",
            )
        )
    for key, terms in expected.items():
        if key.startswith("reply_must_contain_any_") and isinstance(terms, list):
            label = key.removeprefix("reply_must_contain_any_")
            expanded: list[str] = []
            for t in terms:
                if label in ("date", "end"):
                    expanded.extend(_expand_date_variants(str(t)))
                else:
                    expanded.append(str(t))
            hit = any(v.lower() in reply_low for v in expanded)
            assertions.append(
                AssertionResult(
                    name=f"reply_any_{label}",
                    passed=hit,
                    details=f"expected_any={terms}, reply={reply_text[:180]!r}",
                )
            )
    if "reply_must_not_contain_any" in expected:
        leaked_r = [t for t in expected["reply_must_not_contain_any"] if _contains_forbidden(reply_text, str(t))]
        assertions.append(
            AssertionResult(
                name="reply_zero_leakage",
                passed=len(leaked_r) == 0,
                details="Clean reply" if not leaked_r else f"FORBIDDEN IN REPLY: {leaked_r}",
            )
        )

    return assertions


def _evaluate_single_case(
    *,
    case: dict[str, Any],
    agent: ChangeOfPlanAgent | None,
    model: str,
    prompt_version: str,
    reasoning_effort: str | None,
    dry_run: bool,
) -> CaseEvalResult:
    ref_date = dt.date.fromisoformat(case["reference_date"])
    if dry_run or agent is None:
        preview = build_change_of_plan_user_prompt(
            case["user_message"],
            active_plan=case["active_plan"],
            reference_date=ref_date,
            recent_thread_messages=case.get("recent_thread_messages"),
        )
        return CaseEvalResult(
            case_id=case["id"],
            task="t2_change_of_plan",
            model=model,
            prompt_version=prompt_version,
            dimensions=case["dimensions"],
            passed=True,
            schema_valid=True,
            latency_ms=0.0,
            prompt_tokens=0,
            completion_tokens=0,
            cost_usd=0.0,
            assertions=[AssertionResult(name="dry_run_t2_valid", passed=True)],
            input_prompt=preview,
            raw_output="[dry-run]",
            output_preview="[dry-run]",
        )

    trace = agent.run(
        case["user_message"],
        active_plan=case["active_plan"],
        reference_date=ref_date,
        recent_thread_messages=case.get("recent_thread_messages"),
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
        assertions = check_change_assertions(trace.evaluated, case["expected"])
        passed = all(a.passed for a in assertions if a.severity == "hard")
        full_output = json.dumps(
            {
                "raw_llm_json": trace.raw_llm_json,
                "evaluated": trace.evaluated.model_dump(),
            },
            indent=2,
            ensure_ascii=False,
        )

    return CaseEvalResult(
        case_id=case["id"],
        task="t2_change_of_plan",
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
    agent: ChangeOfPlanAgent | None,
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

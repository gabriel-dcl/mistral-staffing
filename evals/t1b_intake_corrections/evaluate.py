"""Evaluator for T1b — Hybrid Multi-Turn Clarifications, Corrections & True Chained Dialogues.

Directly exercises the production `backend.domains.intake.agent.IntakeAgent` using:
- `<authoritative_current_state>` (live DB source of truth)
- `<recent_thread_messages>` (sliding window of recent Slack/Web thread turns)

Supports head-to-head A/B comparison of:
- `v2`: Hybrid Full-State Rewrite
- `v2_patch`: Hybrid Surgical Patch/Diff applied deterministically via `apply_correction_patch()`
"""

from __future__ import annotations

import datetime as dt
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from backend.domains.intake.agent import IntakeAgent, build_intake_user_prompt
from backend.domains.intake.schemas import EvaluatedIntakeResult, EvaluatedRequest
from evals.shared.metrics import AssertionResult, CaseEvalResult
from evals.t1_intake_search.evaluate import check_case_assertions as base_check_assertions
from evals.t4_briefs_and_safety.evaluate import _contains_forbidden, _expand_date_variants

DATASET_PATH = Path(__file__).parent / "dataset.json"


def load_dataset() -> list[dict[str, Any]]:
    return json.loads(DATASET_PATH.read_text(encoding="utf-8"))


def _format_bot_summary_for_thread(res: EvaluatedIntakeResult) -> str:
    """Realistic bot message appended to `recent_thread_messages` between chained turns."""
    if res.clarification_question:
        return res.clarification_question
    if res.assistant_reply:
        return res.assistant_reply
    parts = []
    for idx, r in enumerate(res.requests, start=1):
        loc = f"{r.region or '?'} {r.work_mode or '?'}"
        if r.city:
            loc += f" ({r.city})"
        parts.append(f"Request #{idx} ({r.kind}, {r.headcount_needed}x @ {r.fte_per_slot} FTE, {loc})")
    budget = f", ${int(res.contract_value_usd):,}" if res.contract_value_usd else ""
    return f"Updated {res.customer_name or 'request'}{budget}: " + "; ".join(parts) + "."


def _find_request_for_check(
    reqs: list[EvaluatedRequest], spec: dict[str, Any]
) -> EvaluatedRequest | None:
    if "index" in spec:
        idx = int(spec["index"])
        return reqs[idx] if 0 <= idx < len(reqs) else None
    if "kind" in spec:
        for r in reqs:
            if r.kind == spec["kind"]:
                return r
    return None


def check_correction_assertions(
    result: EvaluatedIntakeResult,
    expected: dict[str, Any],
    *,
    prefix: str = "",
) -> list[AssertionResult]:
    assertions = base_check_assertions(result, expected)
    reqs = result.requests
    deliveries = [r for r in reqs if r.kind == "delivery"]
    all_primary = {s for r in reqs for s in r.primary_skill_slugs}

    if expected.get("city_must_be_null_all"):
        ok = all(r.city is None for r in reqs)
        assertions.append(
            AssertionResult(
                name="city_cleared_null",
                passed=ok,
                details=f"cities={[r.city for r in reqs]}",
            )
        )

    if expected.get("must_have_no_policy_flags"):
        ok = len(result.policy_or_contradiction_flags) == 0
        assertions.append(
            AssertionResult(
                name="no_policy_or_contradiction_flags",
                passed=ok,
                details=f"flags={result.policy_or_contradiction_flags}",
            )
        )

    if expected.get("must_link_preceded_by"):
        has_link = any(r.preceded_by_index is not None for r in deliveries)
        assertions.append(
            AssertionResult(
                name="preceded_by_link",
                passed=has_link,
                details=f"delivery preceded_by_index={[r.preceded_by_index for r in deliveries]}",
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

    if "expect_assistant_reply" in expected:
        has_reply = bool(result.assistant_reply and result.assistant_reply.strip())
        assertions.append(
            AssertionResult(
                name="assistant_reply_presence",
                passed=has_reply == expected["expect_assistant_reply"],
                details=f"has_reply={has_reply}, expected={expected['expect_assistant_reply']}",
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

    if "must_not_require_language_code" in expected:
        forbidden = expected["must_not_require_language_code"].lower()
        got_codes = {lang.language_code.lower() for r in reqs for lang in r.required_languages}
        assertions.append(
            AssertionResult(
                name="removed_language_absent",
                passed=forbidden not in got_codes,
                details=f"got_codes={sorted(got_codes)}, forbidden={forbidden}",
            )
        )

    if "must_exclude_primary_skills" in expected:
        still_present = [s for s in expected["must_exclude_primary_skills"] if s in all_primary]
        assertions.append(
            AssertionResult(
                name="old_skills_replaced",
                passed=len(still_present) == 0,
                details=f"got_primary={sorted(all_primary)}, must_exclude={expected['must_exclude_primary_skills']}",
            )
        )

    for idx_spec, spec in enumerate(expected.get("per_request_checks") or []):
        label = spec.get("kind") or f"idx{spec.get('index', idx_spec)}"
        target = _find_request_for_check(reqs, spec)
        if target is None:
            assertions.append(
                AssertionResult(
                    name=f"req_{label}_exists",
                    passed=False,
                    details=f"Target request not found for spec={spec}",
                )
            )
            continue

        if "status" in spec:
            assertions.append(
                AssertionResult(
                    name=f"req_{label}_status",
                    passed=target.status == spec["status"],
                    details=f"got={target.status}, expected={spec['status']}",
                )
            )
        if "work_mode" in spec:
            assertions.append(
                AssertionResult(
                    name=f"req_{label}_work_mode",
                    passed=target.work_mode == spec["work_mode"],
                    details=f"got={target.work_mode}, expected={spec['work_mode']}",
                )
            )
        if "city" in spec:
            assertions.append(
                AssertionResult(
                    name=f"req_{label}_city",
                    passed=(target.city or "").lower() == spec["city"].lower(),
                    details=f"got={target.city}, expected={spec['city']}",
                )
            )
        if spec.get("city_is_null"):
            assertions.append(
                AssertionResult(
                    name=f"req_{label}_city_null",
                    passed=target.city is None,
                    details=f"got={target.city}",
                )
            )
        if spec.get("start_date_is_null"):
            assertions.append(
                AssertionResult(
                    name=f"req_{label}_start_date_null",
                    passed=target.start_date is None,
                    details=f"got={target.start_date}",
                )
            )
        if "fte_per_slot" in spec:
            assertions.append(
                AssertionResult(
                    name=f"req_{label}_fte",
                    passed=abs(target.fte_per_slot - float(spec["fte_per_slot"])) < 0.05,
                    details=f"got={target.fte_per_slot}, expected={spec['fte_per_slot']}",
                )
            )
        if "headcount_needed" in spec:
            assertions.append(
                AssertionResult(
                    name=f"req_{label}_headcount",
                    passed=target.headcount_needed == int(spec["headcount_needed"]),
                    details=f"got={target.headcount_needed}, expected={spec['headcount_needed']}",
                )
            )
        if "must_include_skills" in spec:
            missing = [s for s in spec["must_include_skills"] if s not in target.primary_skill_slugs]
            assertions.append(
                AssertionResult(
                    name=f"req_{label}_skills_include",
                    passed=len(missing) == 0,
                    details=f"got={target.primary_skill_slugs}, missing={missing}",
                )
            )
        if "must_exclude_skills" in spec:
            leaked = [s for s in spec["must_exclude_skills"] if s in target.primary_skill_slugs]
            assertions.append(
                AssertionResult(
                    name=f"req_{label}_skills_exclude",
                    passed=len(leaked) == 0,
                    details=f"got={target.primary_skill_slugs}, leaked={leaked}",
                )
            )

    if prefix:
        for a in assertions:
            a.name = f"{prefix}{a.name}"
    return assertions


def _evaluate_chained_case(
    *,
    case: dict[str, Any],
    agent: IntakeAgent | None,
    model: str,
    prompt_version: str,
    reasoning_effort: str | None,
    dry_run: bool,
) -> CaseEvalResult:
    ref_date = dt.date.fromisoformat(case["reference_date"])
    turns: list[dict[str, Any]] = case["turns"]

    if dry_run or agent is None:
        preview = "\n\n".join(f"Turn {t['turn']}: {t['user_message']}" for t in turns)
        return CaseEvalResult(
            case_id=case["id"],
            task="t1b_intake_corrections",
            model=model,
            prompt_version=prompt_version,
            dimensions=case["dimensions"],
            passed=True,
            schema_valid=True,
            latency_ms=0.0,
            prompt_tokens=0,
            completion_tokens=0,
            cost_usd=0.0,
            assertions=[AssertionResult(name="dry_run_chained_valid", passed=True)],
            input_prompt=preview,
            raw_output="[dry-run chained]",
            output_preview="[dry-run chained]",
        )

    current_state: dict[str, Any] | None = case.get("prior_state")
    thread_messages: list[dict[str, str]] = list(case.get("recent_thread_messages") or [])

    all_assertions: list[AssertionResult] = []
    turn_logs: list[dict[str, Any]] = []
    total_latency = 0.0
    total_p_tok = 0
    total_c_tok = 0
    total_cost = 0.0
    all_schema_valid = True
    first_error: str | None = None
    last_input_prompt = ""

    for t in turns:
        t_num = t["turn"]
        msg = t["user_message"]
        trace = agent.run(
            msg,
            reference_date=ref_date,
            prior_state=current_state,
            recent_thread_messages=thread_messages or None,
            model=model,
            prompt_version=prompt_version,
            reasoning_effort=reasoning_effort,
            temperature=0.0,
        )
        total_latency += trace.latency_ms
        total_p_tok += trace.prompt_tokens
        total_c_tok += trace.completion_tokens
        total_cost += trace.cost_usd
        last_input_prompt = trace.input_prompt

        if trace.error and any(code in trace.error for code in ("Status 401", "Status 402")):
            raise RuntimeError(f"Aborting benchmark on auth/billing error: {trace.error}")

        if not trace.schema_valid or trace.evaluated is None:
            all_schema_valid = False
            first_error = first_error or trace.error
            all_assertions.append(
                AssertionResult(
                    name=f"t{t_num}_schema_valid",
                    passed=False,
                    details=trace.error or "Invalid schema",
                )
            )
            turn_logs.append({"turn": t_num, "user_message": msg, "error": trace.error})
            break

        t_assertions = check_correction_assertions(
            trace.evaluated, t["expected"], prefix=f"t{t_num}_"
        )
        all_assertions.extend(t_assertions)

        turn_logs.append(
            {
                "turn": t_num,
                "user_message": msg,
                "tool_calls": trace.tool_calls,
                "raw_llm_json": trace.raw_llm_json,
                "evaluated": trace.evaluated.model_dump(),
            }
        )

        # Feed REAL agent output + sliding thread history into the next turn!
        thread_messages.append({"role": "user", "content": msg})
        thread_messages.append(
            {"role": "assistant", "content": _format_bot_summary_for_thread(trace.evaluated)}
        )
        if trace.evaluated.overall_status != "no_action":
            current_state = trace.evaluated.model_dump()

    passed = all_schema_valid and all(a.passed for a in all_assertions if a.severity == "hard")
    full_output = json.dumps({"chained_turns": turn_logs}, indent=2, ensure_ascii=False)
    return CaseEvalResult(
        case_id=case["id"],
        task="t1b_intake_corrections",
        model=model,
        prompt_version=prompt_version,
        dimensions=case["dimensions"],
        passed=passed,
        schema_valid=all_schema_valid,
        latency_ms=total_latency,
        prompt_tokens=total_p_tok,
        completion_tokens=total_c_tok,
        cost_usd=total_cost,
        assertions=all_assertions,
        input_prompt=last_input_prompt,
        raw_output=full_output,
        output_preview=full_output[:300],
        error=first_error,
    )


def _evaluate_single_case(
    *,
    case: dict[str, Any],
    agent: IntakeAgent | None,
    model: str,
    prompt_version: str,
    reasoning_effort: str | None,
    dry_run: bool,
) -> CaseEvalResult:
    if "turns" in case:
        return _evaluate_chained_case(
            case=case,
            agent=agent,
            model=model,
            prompt_version=prompt_version,
            reasoning_effort=reasoning_effort,
            dry_run=dry_run,
        )

    ref_date = dt.date.fromisoformat(case["reference_date"])
    if dry_run or agent is None:
        preview_prompt = build_intake_user_prompt(
            case["user_message"],
            reference_date=ref_date,
            prior_state=case.get("prior_state"),
            recent_thread_messages=case.get("recent_thread_messages"),
        )
        return CaseEvalResult(
            case_id=case["id"],
            task="t1b_intake_corrections",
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
        assertions = check_correction_assertions(trace.evaluated, case["expected"])
        passed = all(a.passed for a in assertions if a.severity == "hard")
        full_output = json.dumps(
            {
                "tool_calls": trace.tool_calls,
                "raw_llm_json": trace.raw_llm_json,
                "evaluated": trace.evaluated.model_dump(),
            },
            indent=2,
            ensure_ascii=False,
        )

    return CaseEvalResult(
        case_id=case["id"],
        task="t1b_intake_corrections",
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

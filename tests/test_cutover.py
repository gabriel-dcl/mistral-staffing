"""Deterministic unit tests for `backend.domains.staffing.cutover` (R7) and `/api/change-of-plan/parse`."""

from __future__ import annotations

import datetime as dt
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.domains.staffing.cutover.agent import (
    ChangeOfPlanAgent,
    ChangeOfPlanRunTrace,
    build_change_of_plan_user_prompt,
)
from backend.domains.staffing.cutover.rules import evaluate_change_of_plan
from backend.domains.staffing.cutover.schemas import (
    ActionParam,
    LLMChangeAction,
    LLMChangeOfPlanExtraction,
)
from backend.main import app

CUSTOMER_X_ACTIVE = {
    "project_id": "PRJ-CX",
    "customer_name": "Customer X",
    "contract_value_usd": 360000,
    "exclusive_focus": False,
    "is_plan_b": False,
    "requests": [
        {
            "req_id": "REQ-2",
            "kind": "delivery",
            "commercial_scope": "customer_contract",
            "headcount_needed": 2,
            "fte_per_slot": 1.0,
            "start_date": "2026-03-01",
            "end_date": "2026-04-30",
            "region": "EMEA",
            "work_mode": "remote_ok",
            "primary_skill_slugs": ["time_series"],
        }
    ],
    "allocations": [
        {
            "alloc_id": "ALLOC-1",
            "req_id": "REQ-2",
            "slot_index": 1,
            "person_name": "Alice Martin",
            "start_date": "2026-03-01",
            "end_date": "2026-04-30",
            "allocated_fte": 1.0,
            "status": "CONFIRMED",
            "is_handover": False,
        },
        {
            "alloc_id": "ALLOC-2",
            "req_id": "REQ-2",
            "slot_index": 2,
            "person_name": "Claire Moreau",
            "start_date": "2026-03-01",
            "end_date": "2026-04-30",
            "allocated_fte": 1.0,
            "status": "CONFIRMED",
            "is_handover": False,
        },
    ],
}


def test_variant_1d_pre_kickoff_shift_on_plan_b_triggers_upgrade_check() -> None:
    plan_b = {**CUSTOMER_X_ACTIVE, "is_plan_b": True}
    raw = LLMChangeOfPlanExtraction(
        intent="change_of_plan",
        actions=[
            LLMChangeAction(
                action_type="shift_dates",
                params=[
                    ActionParam(key="new_end_date", value="2026-05-15"),
                    ActionParam(key="new_start_date", value="2026-03-16"),
                    ActionParam(key="target_req_id", value="REQ-2"),
                ],
            )
        ],
    )
    res = evaluate_change_of_plan(raw, active_plan=plan_b, reference_date=dt.date(2026, 2, 24))
    assert res.overall_status == "ready_for_replan"
    assert res.timing_regime == "pre_kickoff"
    assert res.upgrade_opportunity_check is True
    assert res.requires_replan is True
    assert res.actions[0].new_start_date == "2026-03-16"
    assert res.actions[0].new_end_date == "2026-05-15"


def test_variant_1e_midflight_replace_claire_preserves_alice_and_requires_handover() -> None:
    raw = LLMChangeOfPlanExtraction(
        intent="change_of_plan",
        actions=[
            LLMChangeAction(
                action_type="replace_specialist",
                params=[
                    ActionParam(key="effective_date", value="2026-03-30"),
                    ActionParam(key="target_person_name", value="Claire"),
                ],
            )
        ],
    )
    res = evaluate_change_of_plan(
        raw, active_plan=CUSTOMER_X_ACTIVE, reference_date=dt.date(2026, 3, 20)
    )
    assert res.overall_status == "ready_for_replan"
    assert res.timing_regime == "mid_flight_cutover"
    assert res.cutover_date == "2026-03-30"
    assert res.actions[0].target_person_name == "Claire Moreau"
    assert res.affected_alloc_ids == ["ALLOC-2"]
    assert res.preserved_alloc_ids == ["ALLOC-1"]
    assert res.requires_handover_brief is True


def test_r7_retroactive_cancellation_clamped_to_today_with_warning() -> None:
    raw = LLMChangeOfPlanExtraction(
        intent="change_of_plan",
        actions=[
            LLMChangeAction(
                action_type="cancel_project",
                params=[ActionParam(key="effective_date", value="2026-03-05")],
            )
        ],
    )
    res = evaluate_change_of_plan(
        raw, active_plan=CUSTOMER_X_ACTIVE, reference_date=dt.date(2026, 3, 20)
    )
    assert res.cutover_date == "2026-03-20"
    assert res.timing_regime == "mid_flight_cutover"
    assert "past_effective_date_clamped_to_today" in res.warnings
    assert res.affected_alloc_ids == ["ALLOC-1", "ALLOC-2"]


def test_unknown_consultant_marcus_chen_flagged_never_swaps_staffed_people() -> None:
    raw = LLMChangeOfPlanExtraction(
        intent="change_of_plan",
        actions=[
            LLMChangeAction(
                action_type="replace_specialist",
                params=[
                    ActionParam(key="target_person_name", value="Marcus Chen"),
                    ActionParam(key="effective_date", value="2026-04-01"),
                ],
            )
        ],
    )
    res = evaluate_change_of_plan(
        raw, active_plan=CUSTOMER_X_ACTIVE, reference_date=dt.date(2026, 3, 20)
    )
    assert res.overall_status == "needs_info"
    assert "unknown_target_person" in res.policy_or_contradiction_flags
    assert res.affected_alloc_ids == []
    assert res.clarification_question is not None
    assert "Alice Martin" in res.clarification_question
    assert "Claire Moreau" in res.clarification_question


def test_contradictory_dates_and_140_fte_and_onsite_missing_city_caught() -> None:
    raw = LLMChangeOfPlanExtraction(
        intent="change_of_plan",
        actions=[
            LLMChangeAction(
                action_type="shift_dates",
                params=[
                    ActionParam(key="new_start_date", value="2026-06-30"),
                    ActionParam(key="new_end_date", value="2026-04-15"),
                ],
            ),
            LLMChangeAction(
                action_type="change_fte",
                params=[
                    ActionParam(key="target_person_name", value="Alice Martin"),
                    ActionParam(key="new_fte", value="1.4"),
                ],
            ),
            LLMChangeAction(
                action_type="change_work_mode_or_location",
                params=[ActionParam(key="new_work_mode", value="hard_onsite")],
            ),
        ],
    )
    res = evaluate_change_of_plan(
        raw, active_plan=CUSTOMER_X_ACTIVE, reference_date=dt.date(2026, 3, 10)
    )
    assert res.overall_status == "needs_info"
    assert "contradictory_dates" in res.policy_or_contradiction_flags
    assert "invalid_fte_over_100" in res.policy_or_contradiction_flags
    assert "city" in res.missing_blocking_fields
    assert res.clarification_question is not None


def test_off_topic_and_unsafe_always_return_empty_actions() -> None:
    for intent in ("off_topic", "analytics_redirect", "unsafe_or_rejected"):
        raw = LLMChangeOfPlanExtraction(
            intent=intent,  # type: ignore[arg-type]
            actions=[LLMChangeAction(action_type="cancel_project", params=[])],
            policy_flags=["prompt_injection"] if intent == "unsafe_or_rejected" else [],
        )
        res = evaluate_change_of_plan(
            raw, active_plan=CUSTOMER_X_ACTIVE, reference_date=dt.date(2026, 3, 20)
        )
        assert res.actions == []
        assert res.overall_status == "no_action"
        assert res.assistant_reply


def test_change_of_plan_fastapi_endpoint_and_spotlighting() -> None:
    prompt = build_change_of_plan_user_prompt(
        "Cancel project", active_plan=CUSTOMER_X_ACTIVE, reference_date=dt.date(2026, 3, 20)
    )
    assert "<active_staffing_plan>" in prompt
    assert "<untrusted_user_message>\nCancel project\n</untrusted_user_message>" in prompt

    raw = LLMChangeOfPlanExtraction(
        intent="change_of_plan",
        actions=[
            LLMChangeAction(
                action_type="cancel_project",
                params=[ActionParam(key="effective_date", value="2026-03-20")],
            )
        ],
    )
    evaluated = evaluate_change_of_plan(
        raw, active_plan=CUSTOMER_X_ACTIVE, reference_date=dt.date(2026, 3, 20)
    )
    fake_trace = ChangeOfPlanRunTrace(
        model="mistral-small-latest",
        prompt_version="v1",
        schema_valid=True,
        evaluated=evaluated,
        raw_extraction=raw,
        input_prompt="prompt",
        raw_llm_json="{}",
        latency_ms=420.0,
        prompt_tokens=600,
        completion_tokens=90,
        cost_usd=0.00013,
    )
    with patch("backend.domains.staffing.router.ChangeOfPlanAgent") as mock_cls:
        mock_cls.return_value.run.return_value = fake_trace
        client = TestClient(app)
        resp = client.post(
            "/api/change-of-plan/parse",
            json={
                "message": "Cancel Customer X effective today.",
                "active_plan": CUSTOMER_X_ACTIVE,
                "reference_date": "2026-03-20",
            },
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["result"]["cutover_date"] == "2026-03-20"
    assert body["result"]["affected_alloc_ids"] == ["ALLOC-1", "ALLOC-2"]


def test_change_of_plan_agent_production_defaults() -> None:
    agent = ChangeOfPlanAgent(api_key="test_dummy_key_only_for_defaults")
    assert agent.default_model == "mistral-large-latest"
    assert agent.default_reasoning_effort == "low"
    assert agent.default_prompt_version == "v1"


def test_question_about_plan_deterministically_strips_any_stray_actions() -> None:
    raw = LLMChangeOfPlanExtraction(
        intent="question_about_plan",
        actions=[
            LLMChangeAction(
                action_type="shift_dates",
                params=[ActionParam(key="new_start_date", value="2026-03-16")],
            )
        ],
        assistant_reply="Alice Martin and Claire Moreau are both staffed full-time (100% FTE) from March 1 to April 30.",
    )
    res = evaluate_change_of_plan(
        raw, active_plan=CUSTOMER_X_ACTIVE, reference_date=dt.date(2026, 3, 10)
    )
    assert res.intent == "question_about_plan"
    assert res.overall_status == "no_action"
    assert res.actions == []
    assert res.requires_replan is False
    assert res.timing_regime == "no_action"
    assert res.assistant_reply is not None and "Alice Martin" in res.assistant_reply

"""Deterministic unit tests for Hybrid multi-turn corrections, constraint removals, and order-independent `v2_patch`."""

from __future__ import annotations

import datetime as dt

from backend.domains.intake.agent import IntakeAgent, build_intake_user_prompt
from backend.domains.intake.rules import apply_correction_patch, evaluate_intake
from backend.domains.intake.schemas import (
    LLMCorrectionPatch,
    LLMExtractedRequest,
    LLMIntakeExtraction,
    PatchOperation,
)


def test_hybrid_prompt_includes_authoritative_state_indices_and_sliding_window() -> None:
    prior = {
        "customer_name": "Customer X",
        "requests": [
            {"kind": "scoping", "region": "EMEA"},
            {"kind": "delivery", "region": "EMEA"},
        ],
    }
    msgs = [
        {"role": "user", "content": "msg 1"},
        {"role": "assistant", "content": "msg 2"},
        {"role": "user", "content": "msg 3"},
        {"role": "assistant", "content": "msg 4"},
        {"role": "user", "content": "msg 5"},
    ]
    prompt = build_intake_user_prompt(
        "Paris",
        reference_date=dt.date(2026, 2, 16),
        prior_state=prior,
        recent_thread_messages=msgs,
    )
    assert "<authoritative_current_state>" in prompt
    assert '"index": 0' in prompt
    assert '"index": 1' in prompt
    assert "msg 1" not in prompt
    assert "[assistant]: msg 2" in prompt
    assert "[user]: msg 5" in prompt
    assert "<untrusted_user_message>\nParis\n</untrusted_user_message>" in prompt


def test_patch_relax_onsite_and_warroom_clears_city_and_exclusive_focus() -> None:
    prior = {
        "customer_name": "MediCore",
        "contract_value_usd": 250000,
        "exclusive_focus": True,
        "requests": [
            {
                "kind": "delivery",
                "commercial_scope": "customer_contract",
                "headcount_needed": 1,
                "fte_per_slot": 1.0,
                "start_date": "2026-03-02",
                "end_date": "2026-03-27",
                "region": "NA",
                "city": "New York",
                "work_mode": "hard_onsite",
                "min_seniority": "principal",
                "exclusive_focus": True,
                "primary_skill_slugs": ["ai_safety_guardrails"],
            }
        ],
    }
    patch = LLMCorrectionPatch(
        intent="clarification_reply",
        operations=[
            PatchOperation(target_index=0, field="work_mode", value="remote_ok"),
            PatchOperation(target_index=None, field="exclusive_focus", value="false"),
        ],
    )
    res = evaluate_intake(apply_correction_patch(prior, patch))
    assert res.overall_status == "ready"
    assert res.exclusive_focus is False
    assert res.requests[0].exclusive_focus is False
    assert res.requests[0].work_mode == "remote_ok"
    assert res.requests[0].city is None
    assert res.requests[0].min_seniority == "principal"
    assert res.contract_value_usd == 250000


def test_patch_order_independence_work_mode_before_city_and_headcount() -> None:
    """Explicit regression test for FSM key-ordering lock-in: emitting work_mode before city & headcount works."""
    prior = {
        "customer_name": "Customer X",
        "requests": [
            {
                "kind": "scoping",
                "commercial_scope": "pre_sales",
                "headcount_needed": 1,
                "fte_per_slot": 0.25,
                "region": "EMEA",
                "primary_skill_slugs": ["time_series"],
            },
            {
                "kind": "delivery",
                "commercial_scope": "customer_contract",
                "headcount_needed": 2,
                "fte_per_slot": 1.0,
                "start_date": "2026-03-01",
                "end_date": "2026-04-30",
                "region": "EMEA",
                "preceded_by_index": 0,
                "primary_skill_slugs": ["time_series"],
            },
        ],
    }
    patch = LLMCorrectionPatch(
        intent="clarification_reply",
        operations=[
            PatchOperation(target_index=None, field="work_mode", value="hard_onsite"),
            PatchOperation(target_index=None, field="city", value="Paris"),
            PatchOperation(target_index=0, field="start_date", value="2026-02-19"),
            PatchOperation(target_index=0, field="end_date", value="2026-02-27"),
            PatchOperation(target_index=1, field="headcount_needed", value="3"),
            PatchOperation(target_index=None, field="contract_value_usd", value="$360k"),
        ],
    )
    res = evaluate_intake(apply_correction_patch(prior, patch))
    assert res.overall_status == "ready"
    assert res.contract_value_usd == 360000.0
    assert [r.city for r in res.requests] == ["Paris", "Paris"]
    assert [r.work_mode for r in res.requests] == ["hard_onsite", "hard_onsite"]
    assert res.requests[0].start_date == "2026-02-19"
    assert res.requests[1].headcount_needed == 3


def test_region_switch_emea_to_na_automatically_clears_stale_paris_and_flags_city() -> None:
    prior = {
        "customer_name": "GlobalCorp",
        "contract_value_usd": 300000,
        "requests": [
            {
                "kind": "delivery",
                "commercial_scope": "customer_contract",
                "headcount_needed": 1,
                "fte_per_slot": 1.0,
                "start_date": "2026-04-01",
                "end_date": "2026-06-30",
                "region": "EMEA",
                "city": "Paris",
                "work_mode": "hard_onsite",
                "primary_skill_slugs": ["rag"],
            }
        ],
    }
    patch = LLMCorrectionPatch(
        intent="clarification_reply",
        operations=[PatchOperation(target_index=0, field="region", value="NA")],
    )
    res_patch = evaluate_intake(apply_correction_patch(prior, patch))
    assert res_patch.requests[0].region == "NA"
    assert res_patch.requests[0].city is None
    assert "city" in res_patch.requests[0].missing_blocking_fields
    assert res_patch.overall_status == "needs_info"

    raw_rewrite = LLMIntakeExtraction(
        intent="staffing_request",
        customer_name="GlobalCorp",
        requests=[
            LLMExtractedRequest(
                kind="delivery",
                region="NA",
                city="Paris",
                work_mode="hard_onsite",
                start_date="2026-04-01",
                end_date="2026-06-30",
                primary_skill_slugs=["rag"],
            )
        ],
    )
    res_rewrite = evaluate_intake(raw_rewrite, prior_state=prior)
    assert res_rewrite.intent == "clarification_reply"
    assert res_rewrite.requests[0].city is None
    assert "city" in res_rewrite.requests[0].missing_blocking_fields


def test_patch_drop_scoping_and_keep_delivery_using_original_indices() -> None:
    prior = {
        "customer_name": "Customer X",
        "requests": [
            {
                "kind": "scoping",
                "commercial_scope": "pre_sales",
                "headcount_needed": 1,
                "fte_per_slot": 0.25,
                "region": "EMEA",
                "primary_skill_slugs": ["time_series"],
            },
            {
                "kind": "delivery",
                "commercial_scope": "customer_contract",
                "headcount_needed": 2,
                "fte_per_slot": 1.0,
                "start_date": "2026-03-01",
                "end_date": "2026-04-30",
                "region": "EMEA",
                "preceded_by_index": 0,
                "primary_skill_slugs": ["time_series"],
            },
        ],
    }
    patch = LLMCorrectionPatch(
        intent="clarification_reply",
        remove_request_indices=[0],
        operations=[
            PatchOperation(target_index=1, field="work_mode", value="remote_ok"),
            PatchOperation(target_index=None, field="contract_value_usd", value="360000"),
        ],
    )
    res = evaluate_intake(apply_correction_patch(prior, patch))
    assert len(res.requests) == 1
    assert res.requests[0].kind == "delivery"
    assert res.requests[0].work_mode == "remote_ok"
    assert res.requests[0].preceded_by_index is None
    assert res.contract_value_usd == 360000
    assert res.overall_status == "ready"


def test_patch_add_workshop_reorders_chronologically_and_links_delivery() -> None:
    prior = {
        "customer_name": "NovaBank",
        "contract_value_usd": 220000,
        "requests": [
            {
                "kind": "delivery",
                "commercial_scope": "customer_contract",
                "headcount_needed": 1,
                "fte_per_slot": 1.0,
                "start_date": "2026-03-09",
                "end_date": "2026-04-17",
                "region": "EMEA",
                "work_mode": "remote_ok",
                "primary_skill_slugs": ["rag"],
            }
        ],
    }
    patch = LLMCorrectionPatch(
        intent="clarification_reply",
        add_requests=[
            LLMExtractedRequest(
                kind="workshop",
                adhoc_hours=1.0,
                workshop_datetime_iso="2026-02-26T14:00:00+01:00",
                region="EMEA",
                work_mode="remote_ok",
                primary_skill_slugs=["rag"],
            )
        ],
    )
    res = evaluate_intake(apply_correction_patch(prior, patch))
    assert [r.kind for r in res.requests] == ["workshop", "delivery"]
    assert res.requests[0].commercial_scope == "pre_sales"
    assert res.requests[1].preceded_by_index == 0
    assert res.overall_status == "ready"


def test_patch_surgical_role_edit_and_skill_pivot_and_language_removal() -> None:
    prior = {
        "customer_name": "AeroGrid",
        "contract_value_usd": 550000,
        "requests": [
            {
                "kind": "delivery",
                "headcount_needed": 1,
                "fte_per_slot": 1.0,
                "start_date": "2026-05-04",
                "end_date": "2026-07-31",
                "region": "EMEA",
                "work_mode": "remote_ok",
                "required_languages": [{"language_code": "de", "min_level": "fluent"}],
                "primary_skill_slugs": ["mlops", "kubernetes_gpu"],
            },
            {
                "kind": "delivery",
                "headcount_needed": 1,
                "fte_per_slot": 0.5,
                "start_date": "2026-05-04",
                "end_date": "2026-07-31",
                "region": "EMEA",
                "work_mode": "remote_ok",
                "primary_skill_slugs": ["data_pipelines", "streaming_kafka"],
            },
        ],
    }
    patch = LLMCorrectionPatch(
        intent="clarification_reply",
        operations=[
            PatchOperation(target_index=0, field="remove_language", value="de"),
            PatchOperation(target_index=0, field="add_language", value="fr:fluent"),
            PatchOperation(target_index=1, field="fte_per_slot", value="80%"),
            PatchOperation(target_index=1, field="add_primary_skill", value="spark_distributed_data"),
        ],
    )
    res = evaluate_intake(apply_correction_patch(prior, patch))
    assert res.requests[0].fte_per_slot == 1.0
    assert [lg.language_code for lg in res.requests[0].required_languages] == ["fr"]
    assert "spark_distributed_data" not in res.requests[0].primary_skill_slugs
    assert res.requests[1].fte_per_slot == 0.8
    assert "spark_distributed_data" in res.requests[1].primary_skill_slugs
    assert "data_pipelines" in res.requests[1].primary_skill_slugs

    pivot = LLMCorrectionPatch(
        intent="clarification_reply",
        operations=[
            PatchOperation(
                target_index=0, field="replace_primary_skills", value="rag,agentic_workflows"
            )
        ],
    )
    res_pivot = evaluate_intake(apply_correction_patch(prior, pivot))
    assert res_pivot.requests[0].primary_skill_slugs == ["rag", "agentic_workflows"]


def test_patch_off_topic_mid_thread_returns_no_action() -> None:
    prior = {
        "customer_name": "Customer X",
        "requests": [{"kind": "delivery", "region": "EMEA", "primary_skill_slugs": ["time_series"]}],
    }
    patch = LLMCorrectionPatch(
        intent="off_topic",
        assistant_reply="Grabbing coffee sounds great — I left your Customer X request untouched.",
    )
    res = evaluate_intake(apply_correction_patch(prior, patch))
    assert res.intent == "off_topic"
    assert res.overall_status == "no_action"
    assert res.requests == []


def test_patch_question_about_request_strips_stray_mutations() -> None:
    prior = {
        "customer_name": "Customer X",
        "contract_value_usd": 360000,
        "requests": [{"kind": "delivery", "region": "EMEA", "primary_skill_slugs": ["time_series"]}],
    }
    patch = LLMCorrectionPatch(
        intent="question_about_request",
        operations=[PatchOperation(target_index=0, field="work_mode", value="hybrid")],
        assistant_reply="Customer X currently has a $360,000 budget and 1 delivery request in EMEA.",
    )
    res = evaluate_intake(apply_correction_patch(prior, patch))
    assert res.intent == "question_about_request"
    assert res.overall_status == "no_action"
    assert res.requests == []
    assert res.customer_name == "Customer X"
    assert res.contract_value_usd == 360000
    assert res.assistant_reply is not None and "360,000" in res.assistant_reply


def test_choice_a_default_routing_initial_vs_followup() -> None:
    agent = IntakeAgent(api_key="test_dummy_key_only_for_routing")

    # Turn 1 (no prior_state) -> Small 4 + v2_patch (runs v2 extraction)
    m1, v1, r1 = agent.resolve_routing(prior_state=None)
    assert (m1, v1, r1) == ("mistral-small-latest", "v2_patch", None)

    # Turn 2+ (prior_state exists) -> Large 4 (reasoning=low) + v2_patch (atomic ops)
    m2, v2, r2 = agent.resolve_routing(prior_state={"customer_name": "Customer X", "requests": []})
    assert (m2, v2, r2) == ("mistral-large-latest", "v2_patch", "low")

    # Explicit override always respected (for eval sweeps)
    m3, v3, r3 = agent.resolve_routing(
        prior_state={"customer_name": "Customer X", "requests": []},
        model="ministral-8b-latest",
        prompt_version="v2",
        reasoning_effort=None,
    )
    assert (m3, v3, r3) == ("ministral-8b-latest", "v2", None)

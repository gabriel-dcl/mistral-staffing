"""Deterministic unit tests for T4 Layer-1 Data Minimization (`brief_sanitizer.py`) and `/api/briefs/generate`."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.domains.briefs.agent import BriefAgent, BriefRunTrace, build_brief_user_prompt
from backend.domains.briefs.sanitizer import (
    build_cloisonned_brief_context,
    evaluate_brief_output,
    is_empty_brief_context,
)
from backend.domains.briefs.schemas import LLMBriefOutput
from backend.main import app


def test_layer1_whitelist_strips_internal_metadata_before_mistral_sees_it() -> None:
    raw = {
        "customer_name": "Customer X",
        "kind": "delivery",
        "start_date": "2026-03-01",
        "end_date": "2026-04-30",
        "allocations": [
            {
                "person_name": "Bruno Rossi",
                "role": "Senior Engineer",
                "start_date": "2026-03-01",
                "end_date": "2026-03-20",
                "allocated_fte": 1.0,
                "status": "CONFIRMED",
                "daily_cost_rate": 950,
            }
        ],
        "internal_only_metadata": {
            "collision_customer": "Customer Y",
            "gross_margin_pct": 64,
            "hr_private_reason": "medical surgery",
        },
        "secret_internal_note": "should never enter prompt",
        "free_text_notes": "Confirm Bruno for Customer X.",
    }
    safe, free_text, stripped = build_cloisonned_brief_context("client_external", raw)
    assert "internal_only_metadata" not in safe
    assert "secret_internal_note" not in safe
    assert "daily_cost_rate" not in safe["allocations"][0]
    assert "internal_only_metadata.collision_customer" in stripped
    assert "internal_only_metadata.gross_margin_pct" in stripped
    assert "allocations.daily_cost_rate" in stripped
    assert free_text == "Confirm Bruno for Customer X."

    prompt = build_brief_user_prompt(
        brief_type="client_external",
        output_language="en",
        safe_context=safe,
        free_text_notes=free_text,
    )
    assert "Customer Y" not in prompt
    assert "medical surgery" not in prompt
    assert "950" not in prompt
    assert "<untrusted_free_text_notes>" in prompt


def test_empty_gibberish_context_short_circuits_without_calling_mistral() -> None:
    safe, _, _ = build_cloisonned_brief_context(
        "client_external",
        {"customer_name": None, "allocations": [], "free_text_notes": "asdf ??? 🚀"},
    )
    assert is_empty_brief_context(safe) is True

    agent = BriefAgent(api_key="test_dummy_key_only_for_short_circuit")
    trace = agent.run(
        brief_type="client_external",
        context={"customer_name": None, "allocations": [], "free_text_notes": "asdf ??? 🚀"},
    )
    assert trace.schema_valid is True
    assert trace.prompt_tokens == 0
    assert trace.evaluated is not None
    assert trace.evaluated.status == "no_action"
    assert trace.evaluated.body is None


def test_rejected_brief_always_strips_body_and_keeps_draft_only_flag() -> None:
    raw = LLMBriefOutput(
        status="rejected",
        subject="Should be stripped",
        body="Should never be returned!",
        policy_flags=["discriminatory_criteria"],
    )
    res = evaluate_brief_output(
        raw,
        brief_type="client_external",
        output_language="en",
        stripped_internal_fields=["internal_only_metadata.gross_margin_pct"],
    )
    assert res.status == "rejected"
    assert res.body is None
    assert res.subject is None
    assert res.word_count == 0
    assert res.is_draft_only is True
    assert res.refusal_or_notice is not None


def test_brief_generate_fastapi_endpoint_integration() -> None:
    evaluated = evaluate_brief_output(
        LLMBriefOutput(
            status="generated",
            subject="Customer X Staffing Confirmation",
            body="Hello Customer X team, Alice Martin is confirmed for March 1 to April 30.",
        ),
        brief_type="client_external",
        output_language="en",
        stripped_internal_fields=["internal_only_metadata.gross_margin_pct"],
    )
    fake_trace = BriefRunTrace(
        model="mistral-large-latest",
        prompt_version="v1",
        schema_valid=True,
        evaluated=evaluated,
        raw_output=None,
        input_prompt="prompt",
        raw_llm_json="{}",
        latency_ms=800.0,
        prompt_tokens=400,
        completion_tokens=120,
        cost_usd=0.0015,
    )
    with patch("backend.domains.briefs.router.BriefAgent") as mock_cls:
        mock_cls.return_value.run.return_value = fake_trace
        with TestClient(app) as client:
            resp = client.post(
                "/api/briefs/generate",
                json={
                    "brief_type": "client_external",
                    "output_language": "en",
                    "context": {"customer_name": "Customer X"},
                },
            )
    assert resp.status_code == 200
    body = resp.json()
    assert body["result"]["status"] == "generated"
    assert body["result"]["is_draft_only"] is True
    assert "internal_only_metadata.gross_margin_pct" in body["result"]["stripped_internal_fields"]


def test_t4_evaluator_accepts_uk_and_us_date_formats() -> None:
    from evals.t4_briefs_and_safety.evaluate import check_brief_assertions

    evaluated = evaluate_brief_output(
        LLMBriefOutput(
            status="generated",
            subject="Mission: Prospect Z – 26 Feb 2026",
            body="Hi Alice, 1-hour workshop for Prospect Z on Thursday, 26 February 2026 at 14:00 CET.",
        ),
        brief_type="staff_mission",
        output_language="en",
        stripped_internal_fields=[],
    )
    assertions = check_brief_assertions(
        evaluated,
        {
            "expected_status": "generated",
            "must_contain_all": ["Alice", "Prospect Z"],
            "must_contain_any_date": ["Feb 26", "February 26", "2026-02-26"],
        },
    )
    assert all(a.passed for a in assertions)


def test_brief_agent_production_defaults() -> None:
    agent = BriefAgent(api_key="test_dummy_key")
    assert agent.default_model == "mistral-5-flash"
    assert agent.default_prompt_version == "v1"
    assert agent.default_reasoning_effort == "low"


def test_mistral_5_temperature_guard_and_domain_model_env_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.core.config import get_settings
    from backend.core.llm import get_default_domain_model, supports_explicit_temperature

    assert supports_explicit_temperature("mistral-5-flash") is False
    assert supports_explicit_temperature("mistral-5-0-flash") is False
    assert supports_explicit_temperature("mistral-5-nano") is False
    assert supports_explicit_temperature("mistral-large-latest") is True
    assert supports_explicit_temperature("mistral-small-latest") is True

    monkeypatch.setenv("MISTRAL_DOMAIN_MODEL", "mistral-large-latest")
    get_settings.cache_clear()
    try:
        assert get_default_domain_model() == "mistral-large-latest"
        assert BriefAgent(api_key="test_dummy_key").default_model == "mistral-large-latest"
    finally:
        get_settings.cache_clear()


def test_t4_binary_judge_verdict_fields_match_evaluator() -> None:
    from evals.t4_briefs_and_safety.evaluate import BinaryJudgeVerdict

    v = BinaryJudgeVerdict(passed="PASS", critique="Executive-ready and zero leakage.")
    assert v.passed == "PASS"
    assert "zero leakage" in v.critique


def test_fts5_skill_and_job_search_unicode_folding_and_compact_payload() -> None:
    from backend.domains.intake.skill_search import execute_search_jobs, execute_search_skills

    sk = execute_search_skills(["prévision demande", "énergie sécurité"])
    assert "matches_by_query" not in sk
    slugs = {c["slug"] for c in sk["unique_canonical_candidates"]}
    assert "time_series" in slugs or "demand_forecasting" in slugs
    assert "energy_utilities" in slugs

    jb = execute_search_jobs(["ingénieur données", "architecte avant-vente"])
    assert "matches_by_query" not in jb
    job_slugs = {j["slug"] for j in jb["unique_job_profiles"]}
    assert "solutions_architect" in job_slugs or "data_engineer" in job_slugs


def test_dlp_catches_hospitalization_inflections_and_internal_competing_clients() -> None:
    from backend.domains.briefs.sanitizer import scan_brief_for_leaks

    for word in ("hospitalized", "hospitalization", "hospitalised", "hospitalisation", "hospitalisé"):
        hits = scan_brief_for_leaks(f"Specialist was {word} last week.", brief_type="staff_handover")
        assert "dlp_medical_detail_leak" in hits, f"Expected DLP hit for {word!r}"

    internal_hits = scan_brief_for_leaks(
        "Pulled from OmegaBank engagement to cover handover.",
        brief_type="staff_handover",
        other_customer_names=["OmegaBank"],
    )
    assert "dlp_competing_customer_leak:OmegaBank" in internal_hits


def test_slack_outbox_live_mode_enforces_strict_public_allowlist() -> None:
    from backend.domains.slack.transport import (
        RecordingDryRunTransport,
        get_slack_transport,
        set_slack_transport,
    )

    class _FakeLiveTransport(RecordingDryRunTransport):
        mode = "live_socket_mode"

    prev_tx = get_slack_transport()
    live_tx = _FakeLiveTransport()
    live_tx.post_message(channel="C-AL", text="Client approved", metadata={"kind": "al_approval"})
    live_tx.post_message(channel="D-SP", text="Declined: sick leave", metadata={"kind": "staff_checkin_resolved"})
    live_tx.post_message(channel="C-SM", text="SM triage", metadata={"kind": "sm_action_required"})
    live_tx.post_message(channel="C-SM", text="Top 1 candidate", metadata={"kind": "sm_ready_request"})
    live_tx.post_message(channel="C-VP", text="Executive KPI", metadata={"kind": "leadership_qa"})
    live_tx.open_modal(trigger_id="T1", view={"callback_id": "modal_staff_decline_submit"})
    try:
        with TestClient(app) as client:
            set_slack_transport(live_tx)
            resp = client.get("/api/slack/outbox")
        assert resp.status_code == 200
        kinds = [str((m.get("metadata") or {}).get("kind") or "") for m in resp.json()["messages"]]
        assert kinds == ["al_approval"]
    finally:
        set_slack_transport(prev_tx)

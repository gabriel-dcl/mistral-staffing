"""Deterministic unit tests for T5 Leadership Q&A SQL tools, anti-flicage R9 governance, and `/api/analytics/qa`."""

from __future__ import annotations

from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.core.db import connect
from backend.core.seed import seed_database
from backend.domains.analytics.qa_agent import (
    LeadershipQAAgent,
    LeadershipQAResult,
    LeadershipQATrace,
    execute_leadership_tool,
)
from backend.main import app


def test_deterministic_leadership_sql_tools_return_real_grounded_kpis() -> None:
    conn = connect(":memory:")
    seed_database(conn, scenario="golden_1b", include_showcase_queue=True)

    kpis = execute_leadership_tool(conn, "get_contract_staffing_kpis", {"month": "2026-03"})
    assert kpis["active_headcount"] == 420
    assert kpis["staffed_headcount_on_contracts"] == 308
    assert kpis["staffed_fte_on_contracts"] == 286.41

    unfilled = execute_leadership_tool(conn, "get_unfilled_demand", {"month": "2026-03", "region": "APAC"})
    assert unfilled["total_unfilled_fte"] == 2.0
    assert unfilled["total_revenue_at_risk_usd"] == 480000.0

    latency = execute_leadership_tool(conn, "get_systemic_latency_and_closing_stats", {})
    assert "individual Staffing Manager" in latency["governance_note"]

    alerts = execute_leadership_tool(conn, "get_open_leadership_alerts", {})
    assert alerts["open_alerts_count"] >= 1


def test_leadership_qa_endpoint_and_production_defaults() -> None:
    agent = LeadershipQAAgent(api_key="test_dummy_key")
    assert agent.default_model == "mistral-large-latest"
    assert agent.default_reasoning_effort == "low"

    fake_trace = LeadershipQATrace(
        model="mistral-large-latest",
        prompt_version="v1",
        schema_valid=True,
        result=LeadershipQAResult(
            intent="kpi_answer",
            answer_md="APAC has 2.0 FTE unfilled demand ($480,000 at risk on NipponRetail).",
            cited_tools=["get_unfilled_demand"],
        ),
        input_prompt="q",
        raw_llm_json="{}",
        latency_ms=1100.0,
        prompt_tokens=600,
        completion_tokens=100,
        cost_usd=0.002,
        tool_calls=[{"tool": "get_unfilled_demand", "args": {"region": "APAC"}}],
    )
    with patch("backend.domains.analytics.router.LeadershipQAAgent") as mock_cls:
        mock_cls.return_value.run.return_value = fake_trace
        client = TestClient(app)
        resp = client.post("/api/analytics/qa", json={"question": "What is APAC unfilled demand?"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["result"]["intent"] == "kpi_answer"
    assert "get_unfilled_demand" in body["result"]["cited_tools"]

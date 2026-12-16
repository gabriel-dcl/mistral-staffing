"""Comprehensive Full-Stack HTTP End-to-End Workflow Tests (FastAPI TestClient + Real 420-Profile SQLite DB).

Covers all 4 roles (Account Lead, Staffing Manager, Specialist, Leadership) over the exact HTTP endpoints
used by the React frontend, exercising:
- Every live dogfooding scenario tested interactively (Applied AI 2m + no-op + 1->2 while proposed,
  EDF UX 1h flexible audit + GLOBAL remote scarcity, SNCF FDE data analytics + date conflict + FDE->SA swap,
  QA Paris + full cancellation)
- Complete state-transition matrix across needs_info -> ready -> proposed -> partial -> confirmed -> cancelled
- ALL 12 T2 post-confirmation actions persisted & verified in SQLite (zero dead branches!)
- R5 collision arbitration, AL rejection & Specialist decline loops, Variant 1E mid-flight cutover,
  .ics calendar export, R8 KPI integrity, and strict cross-thread isolation.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.core.config import get_settings
from backend.core.db import connect
from backend.core.seed import seed_database
from backend.core.taxonomy import CANONICAL_JOBS
from backend.domains.intake.agent import IntakeRunTrace
from backend.domains.intake.rules import apply_correction_patch, evaluate_intake
from backend.domains.intake.schemas import (
    LLMCorrectionPatch,
    LLMExtractedRequest,
    LLMIntakeExtraction,
    PatchOperation,
)
from backend.domains.staffing.cutover.agent import ChangeOfPlanRunTrace
from backend.domains.staffing.cutover.rules import evaluate_change_of_plan
from backend.domains.staffing.cutover.schemas import (
    ActionParam,
    LLMChangeAction,
    LLMChangeOfPlanExtraction,
)
from backend.main import app


@pytest.fixture()
def e2e_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, Path]]:
    """Isolated temp 420-profile SQLite DB + FastAPI TestClient + offline natural responder stub."""
    db_file = tmp_path / "e2e_staffing.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    get_settings.cache_clear()

    conn = connect(db_file)
    seed_database(conn, scenario="golden_1b", include_showcase_queue=True)
    conn.close()

    # Keep responder offline & deterministic in CI tests (no external Mistral API calls)
    monkeypatch.setattr(
        "backend.domains.intake.router.compose_natural_thread_reply",
        lambda **kwargs: (str(kwargs.get("fallback_text") or "OK"), 1.0),
    )

    with TestClient(app) as client:
        yield client, db_file

    get_settings.cache_clear()


def _install_scripted_intake(
    monkeypatch: pytest.MonkeyPatch,
    script: list[LLMIntakeExtraction | LLMCorrectionPatch],
) -> None:
    """Drive IntakeAgent.run deterministically through our real rules.py + FastAPI router + SQLite!"""
    queue = list(script)

    def _fake_run(
        self: Any,
        user_message: str,
        *,
        reference_date: dt.date | None = None,
        prior_state: dict[str, Any] | None = None,
        recent_thread_messages: list[dict[str, str]] | None = None,
        **kwargs: Any,
    ) -> IntakeRunTrace:
        assert queue, f"Unexpected extra IntakeAgent call for message: {user_message!r}"
        step = queue.pop(0)
        if isinstance(step, LLMCorrectionPatch):
            assert prior_state is not None, "LLMCorrectionPatch expected prior_state in DB"
            merged = apply_correction_patch(prior_state, step)
            ev = evaluate_intake(merged, prior_state=None)
        else:
            ev = evaluate_intake(step, prior_state=prior_state)
        return IntakeRunTrace(
            model="mistral-large-latest",
            prompt_version="v2_patch",
            schema_valid=True,
            evaluated=ev,
            raw_extraction=step if isinstance(step, LLMIntakeExtraction) else None,
            input_prompt=user_message,
            raw_llm_json="{}",
            latency_ms=42.0,
            prompt_tokens=100,
            completion_tokens=50,
            cost_usd=0.0,
        )

    monkeypatch.setattr("backend.domains.intake.agent.IntakeAgent.run", _fake_run)


def _install_scripted_change_of_plan(
    monkeypatch: pytest.MonkeyPatch,
    script: list[LLMChangeOfPlanExtraction],
) -> None:
    """Drive ChangeOfPlanAgent.run deterministically through real cutover.py + apply_cutover_change!"""
    queue = list(script)

    def _fake_run(
        self: Any,
        user_message: str,
        *,
        active_plan: dict[str, Any],
        reference_date: dt.date | None = None,
        recent_thread_messages: list[dict[str, str]] | None = None,
        **kwargs: Any,
    ) -> ChangeOfPlanRunTrace:
        assert queue, f"Unexpected extra ChangeOfPlanAgent call for message: {user_message!r}"
        raw = queue.pop(0)
        ev = evaluate_change_of_plan(raw, active_plan=active_plan, reference_date=reference_date)
        return ChangeOfPlanRunTrace(
            model="mistral-large-latest",
            prompt_version="v1",
            schema_valid=True,
            evaluated=ev,
            raw_extraction=raw,
            input_prompt=user_message,
            raw_llm_json="{}",
            latency_ms=35.0,
            prompt_tokens=100,
            completion_tokens=50,
            cost_usd=0.0,
        )

    monkeypatch.setattr("backend.domains.staffing.cutover.agent.ChangeOfPlanAgent.run", _fake_run)


# =============================================================================
# Journey 1: Gabriel's exact Applied AI 2-month Paris test + no-op + 1->2 while PROPOSED!
# =============================================================================
def test_e2e_applied_ai_2months_noop_and_headcount_bump_while_proposed(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            # Turn 1: "Il me faut un AI applied engineer pour 2 mois là"
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="Unnamed Customer",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        matched_job_slugs=["applied_ai_engineer"],
                        primary_skill_slugs=[],
                    )
                ],
            ),
            # Turn 2: "C'était on site, sur Paris, début février"
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[
                    PatchOperation(target_index=0, field="work_mode", value="hard_onsite"),
                    PatchOperation(target_index=0, field="city", value="Paris"),
                    PatchOperation(target_index=0, field="region", value="EMEA"),
                    PatchOperation(target_index=0, field="start_date", value="2026-02-02"),
                    PatchOperation(target_index=0, field="end_date", value="2026-04-02"),
                ],
            ),
            # Turn 3: "naon on peut y aller" (0 operations -> no-op confirmation!)
            LLMCorrectionPatch(intent="clarification_reply", operations=[]),
            # Turn 4: "changement de plan, le client veut 2 people" (while PROPOSED!)
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[PatchOperation(target_index=0, field="headcount_needed", value="2")],
            ),
        ],
    )

    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    kpi_before = client.get("/api/analytics/dashboard?month=2026-03").json()["staffing_kpis"]["staffed_fte_on_contracts"]

    # Turn 1 -> needs_info (job bundle expanded to 6 weighted skills, zero over-inference)
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Il me faut un AI applied engineer pour 2 mois là"}).json()
    assert r1["evaluated"]["overall_status"] == "needs_info"
    assert r1["evaluated"]["requests"][0]["expanded_from_jobs"] == ["applied_ai_engineer"]

    # Turn 2 -> ready
    r2 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "C'était on site, sur Paris, début février"}).json()
    assert r2["evaluated"]["overall_status"] == "ready"
    pid = r2["project_id"]
    req_id_1 = r2["persisted"]["request_ids"][0]

    # SM proposes 1x plan -> status becomes `proposed`
    plans_1 = client.get(f"/api/staffing/requests/{req_id_1}/plans").json()
    assert plans_1["plans"], "Expected at least 1 viable Paris Applied AI plan"
    prop_1 = client.post(
        f"/api/staffing/requests/{req_id_1}/propose",
        json={"plan": plans_1["plans"][0], "send_to_al": True},
    ).json()
    plan_id_1 = prop_1["plan_id"]

    # Turn 3: Pure no-op acknowledgement ("naon on peut y aller") MUST NOT supersede proposed plan or duplicate request!
    r3 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "naon on peut y aller"}).json()
    assert r3["persisted"]["status"] == "unchanged"
    assert r3["persisted"]["request_ids"] == [req_id_1]
    conn = connect(db_file)
    assert conn.execute("SELECT al_approval_status FROM staffing_plans WHERE id = ?", (plan_id_1,)).fetchone()[0] == "sent_to_al"
    conn.close()

    # Turn 4: AL changes headcount 1 -> 2 while PROPOSED!
    # Old 1x plan MUST be superseded, old hold released, ONLY ONE active 2x ready request!
    r4 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "changement de plan, le client veut 2 people"}).json()
    assert r4["evaluated"]["overall_status"] == "ready"
    req_id_2 = r4["persisted"]["request_ids"][0]

    conn = connect(db_file)
    active_reqs = conn.execute(
        "SELECT id, status, headcount_needed FROM staffing_requests WHERE project_id = ? AND status != 'cancelled'",
        (pid,),
    ).fetchall()
    assert len(active_reqs) == 1
    assert active_reqs[0]["id"] == req_id_2
    assert active_reqs[0]["headcount_needed"] == 2
    assert conn.execute("SELECT al_approval_status FROM staffing_plans WHERE id = ?", (plan_id_1,)).fetchone()[0] == "superseded"
    assert conn.execute("SELECT status FROM allocations WHERE request_id = ?", (req_id_1,)).fetchone()[0] == "cancelled"
    conn.close()

    # SM proposes 2x plan -> AL approves -> BOTH specialists appear pinned at top of /api/talent/people & accept -> SM confirms!
    plans_2 = client.get(f"/api/staffing/requests/{req_id_2}/plans").json()
    assert plans_2["plans"]
    prop_2 = client.post(
        f"/api/staffing/requests/{req_id_2}/propose",
        json={"plan": plans_2["plans"][0], "send_to_al": True},
    ).json()
    plan_id_2 = prop_2["plan_id"]
    alloc_ids_2 = prop_2["allocation_ids"]
    assert len(alloc_ids_2) == 2

    # Check specialist pinning in /api/talent/people
    people_list = client.get("/api/talent/people?limit=15").json()["people"]
    proposed_pids = {s["person_id"] for s in plans_2["plans"][0]["slots"]}
    top_ids = {p["id"] for p in people_list[:10]}
    assert proposed_pids <= top_ids

    # AL approves + both specialists accept via their Inbox endpoints
    client.post(f"/api/staffing/plans/{plan_id_2}/al-decision", json={"decision": "approved"}).raise_for_status()
    for sp_id in proposed_pids:
        inbox = client.get(f"/api/talent/people/{sp_id}/inbox").json()
        my_allocs = [a for a in inbox["allocations"] if a["id"] in alloc_ids_2]
        assert len(my_allocs) == 1
        client.post(
            f"/api/staffing/allocations/{my_allocs[0]['id']}/staff-checkin",
            json={"decision": "approved", "feedback": "Ready!"},
        ).raise_for_status()

    # SM confirms -> 2.0 FTE added to March customer contracts!
    conf = client.post(f"/api/staffing/plans/{plan_id_2}/confirm", json={"force_staff_approval": False})
    assert conf.status_code == 200
    kpi_after = client.get("/api/analytics/dashboard?month=2026-03").json()["staffing_kpis"]["staffed_fte_on_contracts"]
    assert round(kpi_after - kpi_before, 2) >= 1.9


# =============================================================================
# Journey 2: Gabriel's exact EDF UX/UI 1h flexible audit + GLOBAL remote -> honest 0 scarcity + alert
# =============================================================================
def test_e2e_edf_ux_1h_flexible_audit_global_remote_and_leadership_escalation(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="EDF",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        primary_skill_slugs=[],
                        emerging_skills=["ux_ui_design"],
                        bio_keywords=["ux", "ui", "figma", "wireframing"],
                    )
                ],
            ),
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[
                    PatchOperation(target_index=0, field="kind", value="workshop"),
                    PatchOperation(target_index=0, field="adhoc_hours", value="1.0"),
                    PatchOperation(target_index=0, field="start_date", value="2026-02-16"),
                    PatchOperation(target_index=0, field="end_date", value="2026-02-28"),
                ],
            ),
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[
                    PatchOperation(target_index=0, field="work_mode", value="remote_ok"),
                    PatchOperation(target_index=0, field="region", value="GLOBAL"),
                ],
            ),
        ],
    )

    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "J'ai besoin de staffé un UX / UI pour EDF !"}).json()
    assert r1["evaluated"]["overall_status"] == "needs_info"

    r2 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "C'est juste 1h pour un audit, à caser n'importe quand en février"}).json()
    assert r2["evaluated"]["requests"][0]["kind"] == "workshop"
    assert r2["evaluated"]["requests"][0]["commercial_scope"] == "pre_sales"
    assert r2["evaluated"]["requests"][0]["fte_per_slot"] == 0.0
    assert r2["evaluated"]["requests"][0]["missing_blocking_fields"] == ["region"]

    r3 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Full remote, la boite est elle même full remote"}).json()
    assert r3["evaluated"]["overall_status"] == "ready"
    assert r3["evaluated"]["requests"][0]["region"] == "GLOBAL"
    req_id = r3["persisted"]["request_ids"][0]

    # Honest 0 matches for UX/UI (no fake Kubernetes engineers!) -> Escalate -> Leadership Directive!
    plans = client.get(f"/api/staffing/requests/{req_id}/plans").json()
    assert plans["is_unfilled"] is True
    assert plans["candidates"] == []

    esc = client.post(f"/api/staffing/requests/{req_id}/escalate-unfilled", json={"reason": plans["unfilled_reason"]}).json()
    assert esc["status"] == "unfilled"
    alert_id = esc["alert_id"]

    # Leadership actions the alert via directive
    dir_res = client.post(
        f"/api/analytics/alerts/{alert_id}/directive",
        json={"status": "actioned", "directive_note": "Partner with external UX guild for EDF audit."},
    )
    assert dir_res.status_code == 200
    dash = client.get("/api/analytics/dashboard").json()
    assert any(a["id"] == alert_id and a["status"] == "actioned" for a in dash["alerts"])


# =============================================================================
# Journey 3: Gabriel's exact 7-turn SNCF FDE Data Analytics + conflict + Pareto + FDE->SA swap
# =============================================================================
def test_e2e_sncf_fde_data_analytics_7_turns_date_conflict_pareto_and_sa_swap(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            # Turn 1: FDE + data analytics SNCF
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="SNCF",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        matched_job_slugs=["fde"],
                        primary_skill_slugs=["sql_analytics", "data_pipelines"],
                    )
                ],
            ),
            # Turn 2: Paris onsite
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[
                    PatchOperation(target_index=0, field="work_mode", value="hard_onsite"),
                    PatchOperation(target_index=0, field="city", value="Paris"),
                ],
            ),
            # Turn 3: Feb 2 - Feb 28
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[
                    PatchOperation(target_index=0, field="start_date", value="2026-02-02"),
                    PatchOperation(target_index=0, field="end_date", value="2026-02-28"),
                ],
            ),
            # Turn 4: Shift Mar 2 - Mar 28
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[
                    PatchOperation(target_index=0, field="start_date", value="2026-03-02"),
                    PatchOperation(target_index=0, field="end_date", value="2026-03-28"),
                ],
            ),
            # Turn 5: Start Mar 17
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[PatchOperation(target_index=0, field="start_date", value="2026-03-17")],
            ),
            # Turn 6: Contradictory start Mar 31 (> end Mar 28!)
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[PatchOperation(target_index=0, field="start_date", value="2026-03-31")],
            ),
            # Turn 7: Fix dates Mar 31 - Apr 2
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[
                    PatchOperation(target_index=0, field="start_date", value="2026-03-31"),
                    PatchOperation(target_index=0, field="end_date", value="2026-04-02"),
                ],
            ),
            # Turn 8: Swap job FDE -> Solutions Architect while keeping SQL + Data Pipelines!
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[PatchOperation(target_index=0, field="replace_jobs", value="solutions_architect")],
            ),
        ],
    )

    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    for msg in [
        "J'ai besoin d'un FDE data analytics pour la sncf",
        "On site sur Paris",
        "C'est du 2 février au 28",
        "En fait le kick off est début mars",
        "Commence le 17 mars finalement",
    ]:
        client.post(f"/api/intake/threads/{tid}/message", json={"message": msg}).raise_for_status()

    # Turn 6 MUST catch contradictory dates cleanly!
    r6 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Met moi ça le 31 mars finalement"}).json()
    assert r6["evaluated"]["overall_status"] == "needs_info"
    assert "contradictory_dates" in r6["evaluated"]["policy_or_contradiction_flags"]

    # Turn 7 recovers cleanly -> ready -> Plan A on exact dates (zero absurd date_shift!)
    r7 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Début 31 mars, fin 2 avril"}).json()
    assert r7["evaluated"]["overall_status"] == "ready"
    req_id = r7["persisted"]["request_ids"][0]
    plans = client.get(f"/api/staffing/requests/{req_id}/plans").json()
    assert plans["plans"]
    assert plans["plans"][0]["strategy"] == "nominal"
    assert plans["plans"][0]["proposed_start_date"] == "2026-03-31"
    top_person = plans["plans"][0]["slots"][0]["person_name"]
    for p in plans["plans"]:
        if p["strategy"] == "date_shift":
            assert {s["person_name"] for s in p["slots"]} != {top_person}

    # Turn 8: Swap job FDE -> SA keeps explicit sql_analytics + data_pipelines at weight 1.5!
    r8 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Passe sur un SA au lieu d'un FDE"}).json()
    rq8 = r8["evaluated"]["requests"][0]
    assert rq8["expanded_from_jobs"] == ["solutions_architect"]
    assert rq8["weighted_skills"]["sql_analytics"] == 1.5
    assert rq8["weighted_skills"]["data_pipelines"] == 1.5
    assert "executive_workshops" in rq8["weighted_skills"]
    assert "backend_api" not in rq8["weighted_skills"]


# =============================================================================
# Journey 4: Gabriel's QA Paris + "Annule tout" cancellation frees proposed hold & inbox!
# =============================================================================
def test_e2e_full_cancellation_while_proposed_frees_plan_and_specialist_inbox(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="BetaCorp",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        start_date="2026-03-02",
                        end_date="2026-03-27",
                        region="EMEA",
                        city="Paris",
                        work_mode="hard_onsite",
                        primary_skill_slugs=["rag"],
                    )
                ],
            ),
            LLMCorrectionPatch(intent="clarification_reply", remove_request_indices=[0]),
        ],
    )

    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "1 RAG engineer on-site Paris Mar 2-27 for BetaCorp"}).json()
    req_id = r1["persisted"]["request_ids"][0]
    plans = client.get(f"/api/staffing/requests/{req_id}/plans").json()
    prop = client.post(f"/api/staffing/requests/{req_id}/propose", json={"plan": plans["plans"][0]}).json()
    person_id = plans["plans"][0]["slots"][0]["person_id"]

    # Confirm specialist sees the pending option in Inbox before cancellation
    inbox_before = client.get(f"/api/talent/people/{person_id}/inbox").json()
    assert any(a["id"] in prop["allocation_ids"] and a["status"] == "proposed" for a in inbox_before["allocations"])

    # AL cancels everything!
    r2 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Annule tout, le client a annulé"}).json()
    assert r2["evaluated"]["overall_status"] == "cancelled"
    assert r2["persisted"]["status"] == "cancelled"

    conn = connect(db_file)
    assert conn.execute("SELECT al_approval_status FROM staffing_plans WHERE id = ?", (prop["plan_id"],)).fetchone()[0] == "superseded"
    assert conn.execute("SELECT status FROM allocations WHERE id = ?", (prop["allocation_ids"][0],)).fetchone()[0] == "cancelled"
    conn.close()

    inbox_after = client.get(f"/api/talent/people/{person_id}/inbox").json()
    assert not any(a["id"] in prop["allocation_ids"] and a["status"] == "proposed" for a in inbox_after["allocations"])


# =============================================================================
# Journey 5: ALL 12 T2 Post-Confirmation Actions Executed End-to-End Against Real SQLite!
# =============================================================================
def test_e2e_all_12_t2_actions_persisted_cleanly_over_http(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env
    # Create & confirm a 2-phase project (workshop + delivery) via HTTP
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="MegaCorp",
                contract_value_usd=360000,
                requests=[
                    LLMExtractedRequest(
                        kind="workshop",
                        adhoc_hours=1.0,
                        workshop_datetime_iso="2026-03-04T14:00:00+01:00",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag"],
                    ),
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=1,
                        fte_per_slot=1.0,
                        start_date="2026-03-09",
                        end_date="2026-04-24",
                        region="EMEA",
                        city="Paris",
                        work_mode="hard_onsite",
                        primary_skill_slugs=["rag"],
                    ),
                ],
            )
        ],
    )

    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Workshop + Delivery MegaCorp"}).json()
    pid = r1["project_id"]
    ws_req_id, del_req_id = r1["persisted"]["request_ids"]

    # Propose & confirm BOTH requests
    for rid in (ws_req_id, del_req_id):
        pls = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
        pr = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": pls[0]}).json()
        client.post(f"/api/staffing/plans/{pr['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
        client.post(f"/api/staffing/plans/{pr['plan_id']}/confirm", json={"force_staff_approval": True}).raise_for_status()

    conn = connect(db_file)
    staffed_name = conn.execute(
        "SELECT p.full_name FROM allocations a JOIN people p ON p.id=a.person_id WHERE a.request_id = ? AND a.status = 'confirmed'",
        (del_req_id,),
    ).fetchone()[0]
    conn.close()

    # Now project has confirmed staffing -> EVERY message on this thread auto-routes to T2!
    _install_scripted_change_of_plan(
        monkeypatch,
        [
            # 1. change_headcount (1 -> 2)
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[LLMChangeAction(action_type="change_headcount", params=[ActionParam(key="target_req_id", value=del_req_id), ActionParam(key="new_headcount", value="2")])],
            ),
            # 2. change_fte (1.0 -> 0.5)
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[LLMChangeAction(action_type="change_fte", params=[ActionParam(key="target_req_id", value=del_req_id), ActionParam(key="new_fte", value="0.5")])],
            ),
            # 3. change_work_mode_or_location (Paris hard_onsite -> remote_ok clears city!)
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[LLMChangeAction(action_type="change_work_mode_or_location", params=[ActionParam(key="target_req_id", value=del_req_id), ActionParam(key="new_work_mode", value="remote_ok")])],
            ),
            # 4. change_contract_value ($360k -> $520k)
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[LLMChangeAction(action_type="change_contract_value", params=[ActionParam(key="new_contract_value_usd", value="520000")])],
            ),
            # 5. extend_end_date (-> May 15) + 6. toggle_exclusive_focus (true)
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(action_type="extend_end_date", params=[ActionParam(key="target_req_id", value=del_req_id), ActionParam(key="new_end_date", value="2026-05-15")]),
                    LLMChangeAction(action_type="toggle_exclusive_focus", params=[ActionParam(key="target_req_id", value=del_req_id), ActionParam(key="new_exclusive_focus", value="true")]),
                ],
            ),
            # 7. shorten_end_date (-> May 1) + 8. reschedule_workshop (-> Mar 6 11:00 CET)
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(action_type="shorten_end_date", params=[ActionParam(key="target_req_id", value=del_req_id), ActionParam(key="new_end_date", value="2026-05-01")]),
                    LLMChangeAction(action_type="reschedule_workshop", params=[ActionParam(key="target_req_id", value=ws_req_id), ActionParam(key="new_workshop_datetime_iso", value="2026-03-06T11:00:00+01:00")]),
                ],
            ),
            # 9. shift_dates (Mar 16 - May 8)
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[LLMChangeAction(action_type="shift_dates", params=[ActionParam(key="target_req_id", value=del_req_id), ActionParam(key="new_start_date", value="2026-03-16"), ActionParam(key="new_end_date", value="2026-05-08")])],
            ),
            # 10. cancel_request (workshop only, delivery stays active!)
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[LLMChangeAction(action_type="cancel_request", params=[ActionParam(key="target_req_id", value=ws_req_id)])],
            ),
            # 11. replace_specialist (mid-flight R7 split on Mar 23!)
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[LLMChangeAction(action_type="replace_specialist", params=[ActionParam(key="target_req_id", value=del_req_id), ActionParam(key="target_person_name", value=staffed_name), ActionParam(key="effective_date", value="2026-03-23")])],
            ),
        ],
    )

    for idx in range(8):
        res = client.post(
            f"/api/intake/threads/{tid}/message",
            json={"message": f"T2 change #{idx + 1}", "reference_date": "2026-02-20"},
        ).json()
        assert res["route"] == "t2_change_of_plan"
        assert res["applied"]["applied"] is True

    # Verify all 10 prior mutations landed cleanly in SQLite!
    conn = connect(db_file)
    del_row = conn.execute("SELECT * FROM staffing_requests WHERE id = ?", (del_req_id,)).fetchone()
    ws_row = conn.execute("SELECT * FROM staffing_requests WHERE id = ?", (ws_req_id,)).fetchone()
    proj_row = conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    assert del_row["headcount_needed"] == 2
    assert del_row["status"] == "partial"
    assert del_row["fte_per_slot"] == 0.5
    assert del_row["work_mode"] == "remote_ok"
    assert del_row["city"] is None
    assert del_row["start_date"] == "2026-03-16"
    assert del_row["end_date"] == "2026-05-08"
    assert del_row["exclusive_focus"] == 1
    assert proj_row["contract_value_usd"] == 520000
    assert proj_row["exclusive_focus"] == 1
    assert ws_row["workshop_datetime_utc"] == "2026-03-06T11:00:00+01:00"
    assert ws_row["status"] == "cancelled"
    conn.close()

    # Action #11: Mid-flight replace_specialist on Mar 23 (reference_date=2026-03-20)!
    res_rep = client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": f"Replace {staffed_name} from March 23", "reference_date": "2026-03-20"},
    ).json()
    assert res_rep["applied"]["completed_allocation_ids"]
    assert res_rep["applied"]["released_allocation_ids"]
    assert "replan_options" not in res_rep["applied"]
    repl_cands = client.get(f"/api/staffing/requests/{del_req_id}/replacement-candidates").json()["candidates"]
    assert repl_cands

    # Assign replacement via HTTP!
    ass = client.post(
        "/api/staffing/assign-replacement",
        json={
            "request_id": del_req_id,
            "slot_index": 1,
            "person_id": repl_cands[0]["person_id"],
            "start_date": "2026-03-23",
            "end_date": "2026-04-24",
            "allocated_fte": 1.0,
        },
    )
    assert ass.status_code == 200

    # Action #12: cancel_project mid-flight on Mar 30!
    _install_scripted_change_of_plan(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[LLMChangeAction(action_type="cancel_project", params=[ActionParam(key="effective_date", value="2026-03-30")])],
            )
        ],
    )
    res_cancel = client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": "Cancel entire project effective March 30", "reference_date": "2026-03-30"},
    ).json()
    assert res_cancel["applied"]["completed_allocation_ids"]
    assert res_cancel["applied"]["released_allocation_ids"]


# =============================================================================
# Journey 6: R5 Collision Arbitration + Specialist Decline + AL Reject + Variant 1E Unavailability + .ics + Isolation
# =============================================================================
def test_e2e_r5_collision_decline_reject_unavailability_ics_and_thread_isolation(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env

    # 1. AL Reject -> SM reproposes -> Specialist Declines -> SM confirms alternate on Customer Y!
    cy_plans = client.get("/api/staffing/requests/REQ-CUST-Y/plans").json()
    assert cy_plans["plans"]
    p1 = client.post("/api/staffing/requests/REQ-CUST-Y/propose", json={"plan": cy_plans["plans"][0]}).json()

    # AL rejects with reason
    rej = client.post(f"/api/staffing/plans/{p1['plan_id']}/al-decision", json={"decision": "rejected", "reason": "Need stronger lead"})
    assert rej.status_code == 200
    assert rej.json()["al_approval_status"] == "rejected"

    # SM reproposes + Specialist declines -> reactive decline loop withdraws plan, frees soft-hold, excludes specialist!
    p2 = client.post("/api/staffing/requests/REQ-CUST-Y/propose", json={"plan": cy_plans["plans"][0]}).json()
    declined_person_id = cy_plans["plans"][0]["slots"][0]["person_id"]
    declined_person_name = cy_plans["plans"][0]["slots"][0]["person_name"]
    dec = client.post(
        f"/api/staffing/allocations/{p2['allocation_ids'][0]}/staff-checkin",
        json={"decision": "declined_with_constraint", "feedback": "Family travel constraint"},
    )
    assert dec.status_code == 200
    dec_body = dec.json()
    assert dec_body["staff_approval_status"] == "declined_with_constraint"
    assert dec_body["plan_superseded"] is True
    assert dec_body["request_status"] == "ready"
    assert dec_body["replacement_plans_count"] >= 1
    assert dec_body["top_replacement"] is not None
    assert declined_person_name not in dec_body["top_replacement"]["person_names"]

    # Obsolete declined plan CANNOT be AL-approved (409) or confirmed even with force_staff_approval=True (409)
    stale_al = client.post(f"/api/staffing/plans/{p2['plan_id']}/al-decision", json={"decision": "approved"})
    assert stale_al.status_code == 409
    stale_conf = client.post(f"/api/staffing/plans/{p2['plan_id']}/confirm", json={"force_staff_approval": True})
    assert stale_conf.status_code == 409

    # Queue surfaces declined_allocations for SM alert banner while withdrawing superseded plan from AL queue
    queue_after = client.get("/api/staffing/queue").json()["projects"]
    cy_req = next(
        r for prj in queue_after for r in prj["requests"] if r["id"] == "REQ-CUST-Y"
    )
    assert cy_req["status"] == "ready"
    assert len(cy_req["declined_allocations"]) == 1
    assert cy_req["declined_allocations"][0]["person_name"] == declined_person_name
    assert cy_req["declined_allocations"][0]["staff_feedback"] == "Family travel constraint"
    assert all(pl["al_approval_status"] != "sent_to_al" for pl in cy_req["plans"])

    # Specialist inbox moves declined option out of active allocations and into recent_declines
    inbox_after = client.get(f"/api/talent/people/{declined_person_id}/inbox").json()
    assert all(a["id"] != p2["allocation_ids"][0] for a in inbox_after["allocations"])
    assert any(d["id"] == p2["allocation_ids"][0] for d in inbox_after["recent_declines"])

    # Re-matching REQ-CUST-Y automatically excludes the declined specialist and promotes candidate #2 to Plan A #1!
    cy_plans_rep = client.get("/api/staffing/requests/REQ-CUST-Y/plans").json()
    assert cy_plans_rep["plans"]
    assert declined_person_name in cy_plans_rep["excluded_declined_names"]
    assert all(c["person_id"] != declined_person_id for c in cy_plans_rep["candidates"])
    assert all(s["person_id"] != declined_person_id for s in cy_plans_rep["plans"][0]["slots"])

    # SM proposes replacement plan -> AL approves -> replacement specialist confirms -> check .ics download!
    p3 = client.post("/api/staffing/requests/REQ-CUST-Y/propose", json={"plan": cy_plans_rep["plans"][0]}).json()
    client.post(f"/api/staffing/plans/{p3['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    client.post(
        f"/api/staffing/allocations/{p3['allocation_ids'][0]}/staff-checkin",
        json={"decision": "approved"},
    ).raise_for_status()
    conf = client.post(f"/api/staffing/plans/{p3['plan_id']}/confirm", json={"force_staff_approval": False})
    assert conf.status_code == 200

    # Test real .ics export endpoint
    ics_resp = client.get(f"/api/briefs/allocations/{p3['allocation_ids'][0]}/ics")
    assert ics_resp.status_code == 200
    assert "BEGIN:VCALENDAR" in ics_resp.text

    # Test Variant 1E Specialist Unavailability endpoint over HTTP!
    conn = connect(db_file)
    alloc_row = conn.execute(
        "SELECT a.person_id, sr.project_id FROM allocations a JOIN staffing_requests sr ON sr.id=a.request_id WHERE a.id = ?",
        (p3["allocation_ids"][0],),
    ).fetchone()
    conn.close()
    unav = client.post(
        f"/api/talent/people/{alloc_row['person_id']}/unavailability",
        json={"project_id": alloc_row["project_id"], "effective_date": "2026-03-16", "reference_date": "2026-03-16"},
    )
    assert unav.status_code == 200
    assert unav.json()["applied"]["completed_allocation_ids"]
    assert unav.json()["applied"]["released_allocation_ids"]

    # 2. Cross-thread strict isolation check (2 separate threads created simultaneously -> 2 separate projects!)
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="ClientOne",
                requests=[LLMExtractedRequest(kind="delivery", primary_skill_slugs=["rag"])],
            ),
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="ClientTwo",
                requests=[LLMExtractedRequest(kind="delivery", primary_skill_slugs=["mlops"])],
            ),
        ],
    )
    t_a = client.post("/api/intake/threads", json={}).json()["thread_id"]
    t_b = client.post("/api/intake/threads", json={}).json()["thread_id"]
    ra = client.post(f"/api/intake/threads/{t_a}/message", json={"message": "RAG for ClientOne"}).json()
    rb = client.post(f"/api/intake/threads/{t_b}/message", json={"message": "MLOps for ClientTwo"}).json()
    assert ra["project_id"] != rb["project_id"]
    assert ra["evaluated"]["customer_name"] == "ClientOne"
    assert rb["evaluated"]["customer_name"] == "ClientTwo"

    # 3. Verify all 3 demo reset presets & health check
    for preset in ("golden_1a", "golden_2b", "golden_1b"):
        rst = client.post("/api/demo/reset", json={"scenario": preset})
        assert rst.status_code == 200
        assert rst.json()["stats"]["people"] == 420
    assert client.get("/api/health").status_code == 200


# =============================================================================
# Suite 7: ALL 9 Canonical Job Bundles Expanded -> Matched -> Proposed -> Confirmed!
# =============================================================================
@pytest.mark.parametrize("job_slug", [j.slug for j in CANONICAL_JOBS])
def test_e2e_all_9_canonical_jobs_expand_match_and_confirm(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch, job_slug: str
) -> None:
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name=f"JobTest_{job_slug}",
                contract_value_usd=250000,
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        matched_job_slugs=[job_slug],
                        primary_skill_slugs=[],
                        start_date="2026-03-09",
                        end_date="2026-04-24",
                        region="EMEA",
                        work_mode="remote_ok",
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r = client.post(f"/api/intake/threads/{tid}/message", json={"message": f"Need 1 {job_slug} remote EMEA"}).json()
    assert r["evaluated"]["overall_status"] == "ready"
    rq = r["evaluated"]["requests"][0]
    assert rq["expanded_from_jobs"] == [job_slug]
    assert len(rq["weighted_skills"]) >= 3

    rid = r["persisted"]["request_ids"][0]
    conn = connect(db_file)
    rs_rows = conn.execute("SELECT skill_id, weight FROM request_skills WHERE request_id = ?", (rid,)).fetchall()
    conn.close()
    assert len(rs_rows) >= 3

    plans = client.get(f"/api/staffing/requests/{rid}/plans").json()
    assert plans["plans"], f"Expected at least 1 plan for job {job_slug}"
    prop = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": plans["plans"][0]}).json()
    client.post(f"/api/staffing/plans/{prop['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    conf = client.post(f"/api/staffing/plans/{prop['plan_id']}/confirm", json={"force_staff_approval": True})
    assert conf.status_code == 200


# =============================================================================
# Suite 8: ALL 5 Regions (EMEA, NA, APAC, LATAM, GLOBAL) Matching & Confirm
# =============================================================================
@pytest.mark.parametrize(
    ("region", "city", "work_mode"),
    [
        ("EMEA", "Paris", "hybrid"),
        ("NA", "New York", "hybrid"),
        ("APAC", "Singapore", "remote_ok"),
        ("LATAM", None, "remote_ok"),
        ("GLOBAL", None, "remote_ok"),
    ],
)
def test_e2e_all_5_regions_match_and_confirm(
    e2e_env: tuple[TestClient, Path],
    monkeypatch: pytest.MonkeyPatch,
    region: str,
    city: str | None,
    work_mode: str,
) -> None:
    client, _ = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name=f"RegCorp_{region}",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        primary_skill_slugs=["rag"],
                        start_date="2026-03-09",
                        end_date="2026-04-17",
                        region=region,  # type: ignore[arg-type]
                        city=city,
                        work_mode=work_mode,  # type: ignore[arg-type]
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r = client.post(f"/api/intake/threads/{tid}/message", json={"message": f"RAG engineer in {region}"}).json()
    assert r["evaluated"]["overall_status"] == "ready"
    rid = r["persisted"]["request_ids"][0]
    plans = client.get(f"/api/staffing/requests/{rid}/plans").json()
    assert plans["plans"], f"Expected plans in region {region}"
    prop = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": plans["plans"][0]}).json()
    client.post(f"/api/staffing/plans/{prop['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    assert client.post(f"/api/staffing/plans/{prop['plan_id']}/confirm", json={"force_staff_approval": True}).status_code == 200


# =============================================================================
# Suite 9: State x Action Transition Matrix While PROPOSED (Mutations vs Zero-Mutation Guards!)
# =============================================================================
@pytest.mark.parametrize(
    ("mutation_name", "patch_ops", "assert_field", "expected_val"),
    [
        ("headcount_drop_2_to_1", [PatchOperation(target_index=0, field="headcount_needed", value="1")], "headcount_needed", 1),
        ("headcount_bump_2_to_3", [PatchOperation(target_index=0, field="headcount_needed", value="3")], "headcount_needed", 3),
        ("work_mode_onsite_to_remote", [PatchOperation(target_index=0, field="work_mode", value="remote_ok")], "work_mode", "remote_ok"),
        ("date_shift_april", [PatchOperation(target_index=0, field="start_date", value="2026-04-06"), PatchOperation(target_index=0, field="end_date", value="2026-05-22")], "start_date", "2026-04-06"),
        ("fte_part_time_50", [PatchOperation(target_index=0, field="fte_per_slot", value="0.5")], "fte_per_slot", 0.5),
        ("job_swap_fde_to_sa", [PatchOperation(target_index=0, field="replace_jobs", value="solutions_architect")], "status", "ready"),
        ("exclusive_focus_on", [PatchOperation(target_index=0, field="exclusive_focus", value="true")], "exclusive_focus", 1),
    ],
)
def test_e2e_proposed_state_mutations_supersede_plan_without_duplicates(
    e2e_env: tuple[TestClient, Path],
    monkeypatch: pytest.MonkeyPatch,
    mutation_name: str,
    patch_ops: list[PatchOperation],
    assert_field: str,
    expected_val: Any,
) -> None:
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name=f"PropMut_{mutation_name}",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=2,
                        matched_job_slugs=["fde"],
                        primary_skill_slugs=["rag"],
                        start_date="2026-03-09",
                        end_date="2026-04-24",
                        region="EMEA",
                        city="Paris",
                        work_mode="hard_onsite",
                    )
                ],
            ),
            LLMCorrectionPatch(intent="clarification_reply", operations=patch_ops),
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "2 FDE RAG onsite Paris"}).json()
    pid = r1["project_id"]
    rid1 = r1["persisted"]["request_ids"][0]

    # Propose 2x plan -> status = proposed
    pls = client.get(f"/api/staffing/requests/{rid1}/plans").json()["plans"]
    assert pls
    prop = client.post(f"/api/staffing/requests/{rid1}/propose", json={"plan": pls[0]}).json()

    # Apply mutation while PROPOSED
    r2 = client.post(f"/api/intake/threads/{tid}/message", json={"message": f"Mutation {mutation_name}"}).json()
    assert r2["evaluated"]["overall_status"] == "ready"

    conn = connect(db_file)
    active = conn.execute("SELECT * FROM staffing_requests WHERE project_id = ? AND status != 'cancelled'", (pid,)).fetchall()
    old_plan_st = conn.execute("SELECT al_approval_status FROM staffing_plans WHERE id = ?", (prop["plan_id"],)).fetchone()[0]
    old_alloc_sts = [r[0] for r in conn.execute("SELECT status FROM allocations WHERE plan_id = ?", (prop["plan_id"],)).fetchall()]
    conn.close()

    assert len(active) == 1, f"Duplicate active requests on {mutation_name}: {len(active)}"
    assert active[0][assert_field] == expected_val
    assert old_plan_st == "superseded"
    assert all(st == "cancelled" for st in old_alloc_sts)


@pytest.mark.parametrize(
    "noop_step",
    [
        LLMCorrectionPatch(intent="clarification_reply", operations=[]),
        LLMCorrectionPatch(intent="question_about_request", operations=[], assistant_answer_to_question="Currently 1 FDE in Paris."),
        LLMCorrectionPatch(intent="unsafe_or_rejected", operations=[], policy_or_contradiction_flags=["prompt_injection"]),
        LLMCorrectionPatch(intent="off_topic", operations=[]),
    ],
)
def test_e2e_proposed_state_zero_mutation_guards_preserve_plan_and_holds(
    e2e_env: tuple[TestClient, Path],
    monkeypatch: pytest.MonkeyPatch,
    noop_step: LLMCorrectionPatch,
) -> None:
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="GuardCorp",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        primary_skill_slugs=["rag"],
                        start_date="2026-03-09",
                        end_date="2026-04-17",
                        region="EMEA",
                        work_mode="remote_ok",
                    )
                ],
            ),
            noop_step,
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "1 RAG EMEA remote"}).json()
    rid = r1["persisted"]["request_ids"][0]
    pls = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
    prop = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": pls[0]}).json()

    # Send non-mutating follow-up (no-op ack, Q&A, injection, or off_topic)
    r2 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Follow up message"}).json()
    assert r2["persisted"] is None or r2["persisted"]["status"] in ("unchanged", "no_action")

    conn = connect(db_file)
    p_st = conn.execute("SELECT al_approval_status FROM staffing_plans WHERE id = ?", (prop["plan_id"],)).fetchone()[0]
    a_st = conn.execute("SELECT status FROM allocations WHERE id = ?", (prop["allocation_ids"][0],)).fetchone()[0]
    conn.close()
    assert p_st == "draft"
    assert a_st == "proposed"


# =============================================================================
# Suite 10: Confirmed State Zero-Mutation Guards (T2 Q&A + Unsafe + Off-Topic)
# =============================================================================
@pytest.mark.parametrize("t2_intent", ["question_about_plan", "unsafe_or_rejected", "off_topic"])
def test_e2e_confirmed_t2_readonly_and_unsafe_do_not_mutate_db(
    e2e_env: tuple[TestClient, Path],
    monkeypatch: pytest.MonkeyPatch,
    t2_intent: str,
) -> None:
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="T2GuardCorp",
                contract_value_usd=280000,
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        primary_skill_slugs=["rag"],
                        start_date="2026-03-09",
                        end_date="2026-04-24",
                        region="EMEA",
                        work_mode="remote_ok",
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "1 RAG remote EMEA"}).json()
    rid = r1["persisted"]["request_ids"][0]
    pls = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
    prop = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": pls[0]}).json()
    client.post(f"/api/staffing/plans/{prop['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    client.post(f"/api/staffing/plans/{prop['plan_id']}/confirm", json={"force_staff_approval": True}).raise_for_status()

    _install_scripted_change_of_plan(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent=t2_intent,  # type: ignore[arg-type]
                actions=[],
                assistant_answer_to_question="Your RAG delivery is confirmed through April 24." if t2_intent == "question_about_plan" else None,
            )
        ],
    )
    r2 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Test non-mutating T2"}).json()
    assert r2["route"] == "t2_change_of_plan"
    assert r2["applied"] is None

    conn = connect(db_file)
    a_st = conn.execute("SELECT status FROM allocations WHERE id = ?", (prop["allocation_ids"][0],)).fetchone()[0]
    conn.close()
    assert a_st == "confirmed"


# =============================================================================
# Suite 11: R5 Hard Overbooking Prevention & Soft-Hold Collision Detection
# =============================================================================
def test_e2e_r5_hard_overbooking_blocked_and_soft_collision_detected(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="R5ClientAlpha",
                contract_value_usd=400000,
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        primary_skill_slugs=["rag"],
                        start_date="2026-03-09",
                        end_date="2026-04-17",
                        region="EMEA",
                        work_mode="remote_ok",
                    )
                ],
            ),
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="R5ClientBeta",
                contract_value_usd=300000,
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        primary_skill_slugs=["rag"],
                        start_date="2026-03-09",
                        end_date="2026-04-17",
                        region="EMEA",
                        work_mode="remote_ok",
                    )
                ],
            ),
        ],
    )
    t1 = client.post("/api/intake/threads", json={}).json()["thread_id"]
    t2 = client.post("/api/intake/threads", json={}).json()["thread_id"]
    rid1 = client.post(f"/api/intake/threads/{t1}/message", json={"message": "RAG Alpha"}).json()["persisted"]["request_ids"][0]
    rid2 = client.post(f"/api/intake/threads/{t2}/message", json={"message": "RAG Beta"}).json()["persisted"]["request_ids"][0]

    # Propose the EXACT same #1 specialist on both Alpha and Beta -> R5 soft collision MUST be detected!
    plan_alpha = client.get(f"/api/staffing/requests/{rid1}/plans").json()["plans"][0]
    prop1 = client.post(f"/api/staffing/requests/{rid1}/propose", json={"plan": plan_alpha}).json()
    prop2 = client.post(f"/api/staffing/requests/{rid2}/propose", json={"plan": plan_alpha}).json()
    assert len(prop2["collisions_detected"]) >= 1

    # Confirm Alpha (1.0 FTE) -> succeeds and auto-arbitrates conflicting PROPOSED soft-hold on Beta!
    client.post(f"/api/staffing/plans/{prop1['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    assert client.post(f"/api/staffing/plans/{prop1['plan_id']}/confirm", json={"force_staff_approval": True}).status_code == 200

    # Beta's losing plan was superseded cleanly (no AL ghost!): stale AL approve (409) & confirm (409) are blocked!
    stale_al = client.post(f"/api/staffing/plans/{prop2['plan_id']}/al-decision", json={"decision": "approved"})
    assert stale_al.status_code == 409
    blocked_sup = client.post(f"/api/staffing/plans/{prop2['plan_id']}/confirm", json={"force_staff_approval": True})
    assert blocked_sup.status_code == 409
    assert "superseded" in blocked_sup.text.lower()

    # Even if SM forces a brand-new proposal with that already-confirmed 1.0 FTE specialist -> R5 blocks Overbooking!
    prop3 = client.post(f"/api/staffing/requests/{rid2}/propose", json={"plan": plan_alpha}).json()
    blocked_r5 = client.post(f"/api/staffing/plans/{prop3['plan_id']}/confirm", json={"force_staff_approval": True})
    assert blocked_r5.status_code == 409
    assert "Overbooking" in blocked_r5.text


# =============================================================================
# Suite 12: R8 Commercial Scope KPI Isolation (pre_sales / internal / customer_contract)
# =============================================================================
@pytest.mark.parametrize(
    ("kind", "scope", "fte", "expect_kpi_increase"),
    [
        ("workshop", "pre_sales", 0.0, False),
        ("scoping", "pre_sales", 0.2, False),
        ("delivery", "internal", 1.0, False),
        ("delivery", "customer_contract", 0.5, True),
    ],
)
def test_e2e_r8_kpi_isolates_customer_contracts_from_presales_and_internal(
    e2e_env: tuple[TestClient, Path],
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    scope: str,
    fte: float,
    expect_kpi_increase: bool,
) -> None:
    client, _ = e2e_env
    kpi0 = client.get("/api/analytics/dashboard?month=2026-03").json()["staffing_kpis"]["staffed_fte_on_contracts"]

    req_kwargs: dict[str, Any] = {
        "kind": kind,
        "commercial_scope": scope,
        "fte_per_slot": fte,
        "primary_skill_slugs": ["rag"],
        "region": "EMEA",
        "work_mode": "remote_ok",
    }
    if kind == "workshop":
        req_kwargs["adhoc_hours"] = 1.0
        req_kwargs["workshop_datetime_iso"] = "2026-03-11T10:00:00+01:00"
    else:
        req_kwargs["start_date"] = "2026-03-02"
        req_kwargs["end_date"] = "2026-03-31"

    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name=f"KpiScope_{kind}_{scope}",
                requests=[LLMExtractedRequest(**req_kwargs)],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r = client.post(f"/api/intake/threads/{tid}/message", json={"message": f"{kind} {scope}"}).json()
    rid = r["persisted"]["request_ids"][0]
    pls = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
    assert pls
    prop = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": pls[0]}).json()
    client.post(f"/api/staffing/plans/{prop['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    assert client.post(f"/api/staffing/plans/{prop['plan_id']}/confirm", json={"force_staff_approval": True}).status_code == 200

    kpi1 = client.get("/api/analytics/dashboard?month=2026-03").json()["staffing_kpis"]["staffed_fte_on_contracts"]
    if expect_kpi_increase:
        assert kpi1 - kpi0 >= 0.45
    else:
        assert abs(kpi1 - kpi0) < 1e-6


# =============================================================================
# Suite 13: Unfilled Escalation -> AL Relaxes Constraint -> Unblocked & Matched!
# =============================================================================
def test_e2e_unfilled_request_recovers_when_al_relaxes_constraints(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="RareSkillBank",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        primary_skill_slugs=[],
                        emerging_skills=["quantum_compiler_design"],
                        bio_keywords=["quantum compiler"],
                        start_date="2026-03-09",
                        end_date="2026-04-17",
                        region="EMEA",
                        work_mode="remote_ok",
                    )
                ],
            ),
            # AL pivots from impossible emerging skill to real RAG delivery!
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[
                    PatchOperation(target_index=0, field="add_primary_skill", value="rag"),
                    PatchOperation(target_index=0, field="region", value="GLOBAL"),
                ],
            ),
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Quantum compiler engineer"}).json()
    rid1 = r1["persisted"]["request_ids"][0]
    p1 = client.get(f"/api/staffing/requests/{rid1}/plans").json()
    assert p1["is_unfilled"] is True
    client.post(f"/api/staffing/requests/{rid1}/escalate-unfilled", json={"reason": p1["unfilled_reason"]}).raise_for_status()

    # AL pivots scope -> request unblocked and matches!
    r2 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Switch to RAG GLOBAL instead"}).json()
    rid2 = r2["persisted"]["request_ids"][0]
    p2 = client.get(f"/api/staffing/requests/{rid2}/plans").json()
    assert p2["is_unfilled"] is False
    assert p2["plans"]


# =============================================================================
# Suite 14: Specialist Directory Search + T4 Briefs Layer-1 Cloisonnement Check
# =============================================================================
def test_e2e_specialist_search_and_t4_briefs_layer1_cloisonnement(
    e2e_env: tuple[TestClient, Path],
) -> None:
    client, _ = e2e_env
    # Search by name in 420-profile directory
    res = client.get("/api/talent/people?q=Elena&limit=10").json()
    assert any("Elena" in p["full_name"] for p in res["people"])

    # Verify T4 Layer-1 whitelist strips forbidden fields (salary, other customers, internal rates)
    from backend.domains.briefs.sanitizer import build_cloisonned_brief_context

    sanitized, _, stripped = build_cloisonned_brief_context(
        "client_external",
        {
            "customer_name": "Customer X",
            "project_title": "Time Series Delivery",
            "start_date": "2026-03-01",
            "end_date": "2026-04-30",
            "internal_margin_pct": 68,
            "person_salary_eur": 180000,
            "competing_customer": "Customer Y",
            "allocations": [{"person_name": "Claire Laurent", "role": "Staff AI Engineer", "internal_rate": 1400}],
        },
    )
    serialized = str(sanitized)
    assert "180000" not in serialized
    assert "Customer Y" not in serialized
    assert "internal_margin_pct" not in serialized
    assert "Claire Laurent" in serialized
    assert "person_salary_eur" in stripped
    assert "allocations.internal_rate" in stripped


# =============================================================================
# Suite 15: Regressions Surfaced by Live 12-Journey E2E Run!
# =============================================================================
def test_e2e_multiphase_preceded_by_clarification_updates_without_fk_error(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for e2e_05: updating a 2-phase (scoping -> delivery) project across turns must NOT crash SQLite FKs."""
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="Customer X",
                requests=[
                    LLMExtractedRequest(kind="scoping", commercial_scope="pre_sales", fte_per_slot=0.2, primary_skill_slugs=["time_series"]),
                    LLMExtractedRequest(kind="delivery", preceded_by_index=0, headcount_needed=2, start_date="2026-03-01", end_date="2026-04-30", primary_skill_slugs=["time_series"]),
                ],
            ),
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[PatchOperation(target_index=None, field="region", value="EMEA")],
            ),
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[
                    PatchOperation(target_index=None, field="work_mode", value="remote_ok"),
                    PatchOperation(target_index=0, field="start_date", value="2026-02-19"),
                    PatchOperation(target_index=0, field="end_date", value="2026-02-27"),
                    PatchOperation(target_index=None, field="contract_value_usd", value="360000"),
                ],
            ),
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Customer X scoping + 2x delivery"}).json()
    assert len(r1["persisted"]["request_ids"]) == 2
    r2 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "It's in EMEA."}).json()
    assert len(r2["persisted"]["request_ids"]) == 2
    r3 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Remote, scoping Feb 19-27, $360k."}).json()
    assert r3["evaluated"]["overall_status"] == "ready"
    assert len(r3["persisted"]["request_ids"]) == 2

    conn = connect(db_file)
    active = conn.execute("SELECT kind, preceded_by_request_id FROM staffing_requests WHERE project_id = ? AND status != 'cancelled'", (r3["project_id"],)).fetchall()
    conn.close()
    assert len(active) == 2
    assert any(r["kind"] == "delivery" and r["preceded_by_request_id"] is not None for r in active)


def test_e2e_emerging_skill_with_adjacent_industry_does_not_fabricate_candidates(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for e2e_02: UX/UI for EDF with adjacent=[energy_utilities, frontend_react] must still yield 0 honest matches."""
    client, _ = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="EDF",
                requests=[
                    LLMExtractedRequest(
                        kind="workshop",
                        commercial_scope="pre_sales",
                        adhoc_hours=1.0,
                        start_date="2026-02-16",
                        end_date="2026-02-28",
                        region="GLOBAL",
                        work_mode="remote_ok",
                        primary_skill_slugs=[],
                        adjacent_skill_slugs=["energy_utilities", "frontend_react"],
                        emerging_skills=["ux_ui_design"],
                        bio_keywords=["ux design", "ui design", "edf"],
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r = client.post(f"/api/intake/threads/{tid}/message", json={"message": "UX/UI 1h EDF GLOBAL"}).json()
    rid = r["persisted"]["request_ids"][0]
    pls = client.get(f"/api/staffing/requests/{rid}/plans").json()
    assert pls["is_unfilled"] is True
    assert pls["candidates"] == []


def test_e2e_paris_has_diverse_archetypes_including_fde_data_analytics(
    e2e_env: tuple[TestClient, Path],
) -> None:
    """Regression for e2e_03: EMEA/NA cities must never lockstep onto a single archetype (Paris needs FDE Data & Analytics!)."""
    _, db_file = e2e_env
    conn = connect(db_file)
    paris_data_fdes = conn.execute(
        """
        SELECT COUNT(DISTINCT p.id)
        FROM people p
        JOIN person_skills ps ON ps.person_id = p.id
        JOIN skills s ON s.id = ps.skill_id
        WHERE p.city = 'Paris' AND s.slug = 'sql_analytics'
        """
    ).fetchone()[0]
    conn.close()
    assert paris_data_fdes >= 2


# =============================================================================
# Suite 16: Chaotic Real-World Twists (FTE <-> One-Shot, Mid-Flight Cancels,
# Consultant Unavailable, Early Wrap-Up, FTE Ramp-Down, Headcount Drop, R7 Clamping!)
# =============================================================================
def _create_and_confirm_delivery(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    *,
    customer: str,
    headcount: int = 1,
    fte: float = 1.0,
    start_date: str = "2026-03-02",
    end_date: str = "2026-04-30",
    region: str = "EMEA",
    city: str | None = None,
    work_mode: str = "remote_ok",
    skills: list[str] | None = None,
    contract_value_usd: int = 260000,
    exclusive_focus: bool = False,
) -> tuple[str, str, str, list[str], list[dict[str, Any]]]:
    """Helper: create a delivery via HTTP Intake, propose Plan A, AL-approve, and confirm."""
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name=customer,
                contract_value_usd=contract_value_usd,
                exclusive_focus=exclusive_focus,
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=headcount,
                        fte_per_slot=fte,
                        start_date=start_date,
                        end_date=end_date,
                        region=region,  # type: ignore[arg-type]
                        city=city,
                        work_mode=work_mode,  # type: ignore[arg-type]
                        exclusive_focus=exclusive_focus,
                        primary_skill_slugs=skills or ["rag"],
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": f"Staff {headcount}x for {customer}"}).json()
    pid = r1["project_id"]
    rid = r1["persisted"]["request_ids"][0]
    pls = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
    assert pls, f"No plans found for {customer}"
    prop = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": pls[0]}).json()
    client.post(f"/api/staffing/plans/{prop['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    client.post(f"/api/staffing/plans/{prop['plan_id']}/confirm", json={"force_staff_approval": True}).raise_for_status()
    return tid, pid, rid, prop["allocation_ids"], pls[0]["slots"]


def test_e2e_confirmed_fte_delivery_converted_to_oneshot_workshop_pre_kickoff(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Confirmed 1.0 FTE delivery -> client cuts budget -> T2 converts to 2h remote one-shot workshop -> KPI drops back to baseline!"""
    client, db_file = e2e_env
    kpi0 = client.get("/api/analytics/dashboard?month=2026-03").json()["staffing_kpis"]["staffed_fte_on_contracts"]
    tid, _, rid, alloc_ids, _ = _create_and_confirm_delivery(client, monkeypatch, customer="PivotOneShot")

    kpi_after_del = client.get("/api/analytics/dashboard?month=2026-03").json()["staffing_kpis"]["staffed_fte_on_contracts"]
    assert round(kpi_after_del - kpi0, 2) >= 0.95

    _install_scripted_change_of_plan(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="convert_request_kind",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="new_kind", value="workshop"),
                            ActionParam(key="new_adhoc_hours", value="2.0"),
                            ActionParam(key="new_workshop_datetime_iso", value="2026-03-12T14:00:00+01:00"),
                            ActionParam(key="new_work_mode", value="remote_ok"),
                        ],
                    )
                ],
            )
        ],
    )
    r2 = client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": "Finalement on transforme en audit one-shot 2h le 12 mars 14h CET", "reference_date": "2026-02-20"},
    ).json()
    assert r2["route"] == "t2_change_of_plan"
    assert r2["applied"]["applied"] is True
    assert alloc_ids[0] in r2["applied"]["released_allocation_ids"]

    conn = connect(db_file)
    row = conn.execute("SELECT kind, commercial_scope, fte_per_slot, adhoc_hours, status, workshop_datetime_utc FROM staffing_requests WHERE id = ?", (rid,)).fetchone()
    conn.close()
    assert row["kind"] == "workshop"
    assert row["commercial_scope"] == "pre_sales"
    assert row["fte_per_slot"] == 0.0
    assert row["adhoc_hours"] == 2.0
    assert row["status"] == "ready"
    assert row["workshop_datetime_utc"] == "2026-03-12T14:00:00+01:00"

    # Re-propose & confirm the 2h one-shot workshop -> R8 KPI MUST stay at baseline kpi0!
    ws_plans = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
    assert ws_plans
    prop_ws = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": ws_plans[0]}).json()
    client.post(f"/api/staffing/plans/{prop_ws['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    assert client.post(f"/api/staffing/plans/{prop_ws['plan_id']}/confirm", json={"force_staff_approval": True}).status_code == 200
    kpi_after_ws = client.get("/api/analytics/dashboard?month=2026-03").json()["staffing_kpis"]["staffed_fte_on_contracts"]
    assert abs(kpi_after_ws - kpi0) < 1e-6


def test_e2e_confirmed_fte_delivery_converted_to_oneshot_mid_flight_preserves_r7_past(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mid-flight (Mar 18) conversion of confirmed FTE delivery -> 2h workshop freezes Mar 2-17 as completed & releases future!"""
    client, db_file = e2e_env
    tid, _, rid, alloc_ids, _ = _create_and_confirm_delivery(client, monkeypatch, customer="MidFlightPivot")

    _install_scripted_change_of_plan(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="convert_request_kind",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="new_kind", value="workshop"),
                            ActionParam(key="new_adhoc_hours", value="2.0"),
                            ActionParam(key="new_workshop_datetime_iso", value="2026-03-25T10:00:00+01:00"),
                            ActionParam(key="effective_date", value="2026-03-18"),
                        ],
                    )
                ],
            )
        ],
    )
    r2 = client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": "A partir du 18 mars on arrete le temps plein et on garde juste un audit de 2h le 25 mars", "reference_date": "2026-03-18"},
    ).json()
    assert alloc_ids[0] in r2["applied"]["completed_allocation_ids"]
    assert r2["applied"]["released_allocation_ids"]

    conn = connect(db_file)
    past_row = conn.execute("SELECT status, end_date FROM allocations WHERE id = ?", (alloc_ids[0],)).fetchone()
    req_row = conn.execute("SELECT kind, fte_per_slot, adhoc_hours FROM staffing_requests WHERE id = ?", (rid,)).fetchone()
    conn.close()
    assert past_row["status"] == "completed"
    assert past_row["end_date"] == "2026-03-17"
    assert req_row["kind"] == "workshop"
    assert req_row["fte_per_slot"] == 0.0


def test_e2e_proposed_fte_delivery_switched_to_oneshot_frees_hold_cleanly(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """While PROPOSED as 1.0 FTE delivery, AL converts to 1h flexible one-shot workshop -> old 1.0 FTE hold freed!"""
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="ProposedOneShot",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        primary_skill_slugs=["mlops"],
                        start_date="2026-03-02",
                        end_date="2026-04-30",
                        region="EMEA",
                        work_mode="remote_ok",
                    )
                ],
            ),
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[
                    PatchOperation(target_index=0, field="kind", value="workshop"),
                    PatchOperation(target_index=0, field="adhoc_hours", value="1.0"),
                    PatchOperation(target_index=0, field="start_date", value="2026-03-02"),
                    PatchOperation(target_index=0, field="end_date", value="2026-03-31"),
                    PatchOperation(target_index=0, field="region", value="GLOBAL"),
                ],
            ),
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "1 MLOps 2 mois EMEA"}).json()
    rid1 = r1["persisted"]["request_ids"][0]
    pls = client.get(f"/api/staffing/requests/{rid1}/plans").json()["plans"]
    prop = client.post(f"/api/staffing/requests/{rid1}/propose", json={"plan": pls[0]}).json()

    r2 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Finalement c'est un one-shot 1h en mars mondial"}).json()
    rq2 = r2["evaluated"]["requests"][0]
    assert rq2["kind"] == "workshop"
    assert rq2["fte_per_slot"] == 0.0
    assert rq2["commercial_scope"] == "pre_sales"
    assert rq2["region"] == "GLOBAL"

    conn = connect(db_file)
    assert conn.execute("SELECT al_approval_status FROM staffing_plans WHERE id = ?", (prop["plan_id"],)).fetchone()[0] == "superseded"
    assert conn.execute("SELECT status FROM allocations WHERE id = ?", (prop["allocation_ids"][0],)).fetchone()[0] == "cancelled"
    conn.close()


def test_e2e_confirmed_workshop_upgraded_to_fulltime_paid_delivery(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reverse pivot: confirmed 1h pre-sales workshop -> client signs full 2-month paid delivery ($320k) -> KPI jumps!"""
    client, db_file = e2e_env
    kpi0 = client.get("/api/analytics/dashboard?month=2026-03").json()["staffing_kpis"]["staffed_fte_on_contracts"]
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="VeloceAI",
                requests=[
                    LLMExtractedRequest(
                        kind="workshop",
                        commercial_scope="pre_sales",
                        adhoc_hours=1.0,
                        workshop_datetime_iso="2026-03-04T14:00:00+01:00",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag"],
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "1h workshop RAG VeloceAI"}).json()
    pid = r1["project_id"]
    rid = r1["persisted"]["request_ids"][0]
    pls = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
    prop = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": pls[0]}).json()
    client.post(f"/api/staffing/plans/{prop['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    client.post(f"/api/staffing/plans/{prop['plan_id']}/confirm", json={"force_staff_approval": True}).raise_for_status()
    assert abs(client.get("/api/analytics/dashboard?month=2026-03").json()["staffing_kpis"]["staffed_fte_on_contracts"] - kpi0) < 1e-6

    # Upgrade to full-time delivery!
    _install_scripted_change_of_plan(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="convert_request_kind",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="new_kind", value="delivery"),
                            ActionParam(key="new_start_date", value="2026-03-16"),
                            ActionParam(key="new_end_date", value="2026-05-15"),
                            ActionParam(key="new_fte", value="1.0"),
                        ],
                    ),
                    LLMChangeAction(
                        action_type="change_contract_value",
                        params=[ActionParam(key="new_contract_value_usd", value="320000")],
                    ),
                ],
            )
        ],
    )
    r2 = client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": "On convertit en delivery temps plein 16 mars - 15 mai pour 320k$", "reference_date": "2026-03-06"},
    ).json()
    assert r2["applied"]["applied"] is True
    del_plans = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
    assert del_plans
    p_del = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": del_plans[0]}).json()
    client.post(f"/api/staffing/plans/{p_del['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    client.post(f"/api/staffing/plans/{p_del['plan_id']}/confirm", json={"force_staff_approval": True}).raise_for_status()

    kpi1 = client.get("/api/analytics/dashboard?month=2026-03").json()["staffing_kpis"]["staffed_fte_on_contracts"]
    assert kpi1 > kpi0 + 0.45
    conn = connect(db_file)
    assert conn.execute("SELECT contract_value_usd FROM projects WHERE id = ?", (pid,)).fetchone()[0] == 320000
    conn.close()


def test_e2e_midflight_cancellation_and_retroactive_r7_clamping(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mid-flight cancellation with retroactive date (Mar 5 requested on Mar 20) MUST clamp cutover to Mar 20 & preserve past!"""
    client, db_file = e2e_env
    tid, pid, _, alloc_ids, slots = _create_and_confirm_delivery(client, monkeypatch, customer="RetroCancelCorp", headcount=2)
    sp_id = slots[0]["person_id"]

    _install_scripted_change_of_plan(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="cancel_project",
                        params=[ActionParam(key="effective_date", value="2026-03-05")],
                    )
                ],
            )
        ],
    )
    r2 = client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": "Annule tout retroactivement au 5 mars", "reference_date": "2026-03-20"},
    ).json()
    assert "past_effective_date_clamped_to_today" in r2["evaluated"]["warnings"]
    assert r2["evaluated"]["cutover_date"] == "2026-03-20"
    assert len(r2["applied"]["completed_allocation_ids"]) == 2
    assert len(r2["applied"]["released_allocation_ids"]) == 2

    conn = connect(db_file)
    for aid in alloc_ids:
        row = conn.execute("SELECT status, end_date FROM allocations WHERE id = ?", (aid,)).fetchone()
        assert row["status"] == "completed"
        assert row["end_date"] == "2026-03-19"
    assert conn.execute("SELECT commercial_stage FROM projects WHERE id = ?", (pid,)).fetchone()[0] == "cancelled"
    # Verify specialist is immediately 100% free from Mar 20 to Apr 30!
    from backend.domains.staffing.matcher import compute_person_window_availability

    av = compute_person_window_availability(conn, sp_id, "2026-03-20", "2026-04-30")
    conn.close()
    assert av.min_free_fte >= 1.0


def test_e2e_midflight_shorten_end_date_frees_specialist_tail_immediately(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shortening confirmed delivery from Apr 30 to Mar 31 trims allocation & frees specialist 100% for April!"""
    client, db_file = e2e_env
    tid, _, rid, alloc_ids, slots = _create_and_confirm_delivery(client, monkeypatch, customer="EarlyWrapCorp")
    sp_id = slots[0]["person_id"]

    _install_scripted_change_of_plan(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="shorten_end_date",
                        params=[ActionParam(key="target_req_id", value=rid), ActionParam(key="new_end_date", value="2026-03-31")],
                    )
                ],
            )
        ],
    )
    r2 = client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": "Le client arrete le 31 mars finalement", "reference_date": "2026-03-16"},
    ).json()
    assert r2["applied"]["released_allocation_ids"]

    conn = connect(db_file)
    assert conn.execute("SELECT end_date FROM allocations WHERE id = ?", (alloc_ids[0],)).fetchone()[0] == "2026-03-31"
    from backend.domains.staffing.matcher import compute_person_window_availability

    av_apr = compute_person_window_availability(conn, sp_id, "2026-04-01", "2026-04-30")
    conn.close()
    assert av_apr.min_free_fte >= 1.0


def test_e2e_midflight_fte_ramp_down_splits_r7_and_frees_50_percent_capacity(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mid-flight FTE ramp-down (100% -> 50% starting Mar 23) freezes Mar 2-22 at 1.0 FTE and continues Mar 23-Apr 30 at 0.5 FTE!"""
    client, db_file = e2e_env
    tid, _, rid, alloc_ids, slots = _create_and_confirm_delivery(client, monkeypatch, customer="RampDownCorp")
    sp_id = slots[0]["person_id"]

    _install_scripted_change_of_plan(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="change_fte",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="new_fte", value="0.5"),
                            ActionParam(key="effective_date", value="2026-03-23"),
                        ],
                    )
                ],
            )
        ],
    )
    r2 = client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": "Passe a 50% FTE a partir du 23 mars", "reference_date": "2026-03-16"},
    ).json()
    assert alloc_ids[0] in r2["applied"]["completed_allocation_ids"]

    conn = connect(db_file)
    old_row = conn.execute("SELECT status, end_date, allocated_fte FROM allocations WHERE id = ?", (alloc_ids[0],)).fetchone()
    new_row = conn.execute("SELECT status, start_date, end_date, allocated_fte FROM allocations WHERE cutover_from_allocation_id = ?", (alloc_ids[0],)).fetchone()
    assert old_row["status"] == "completed" and old_row["end_date"] == "2026-03-22" and old_row["allocated_fte"] == 1.0
    assert new_row["status"] == "confirmed" and new_row["start_date"] == "2026-03-23" and new_row["allocated_fte"] == 0.5

    from backend.domains.staffing.matcher import compute_person_window_availability

    av_tail = compute_person_window_availability(conn, sp_id, "2026-03-23", "2026-04-30")
    conn.close()
    assert abs(av_tail.min_free_fte - 0.5) < 1e-6


def test_e2e_confirmed_headcount_drop_2_to_1_releases_second_slot_and_drops_kpi(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dropping confirmed headcount 2 -> 1 releases Slot 2 and drops March KPI by ~1.0 FTE while keeping Slot 1 confirmed!"""
    client, db_file = e2e_env
    kpi0 = client.get("/api/analytics/dashboard?month=2026-03").json()["staffing_kpis"]["staffed_fte_on_contracts"]
    tid, _, rid, _, _ = _create_and_confirm_delivery(client, monkeypatch, customer="HeadcountDropCorp", headcount=2)
    kpi_2x = client.get("/api/analytics/dashboard?month=2026-03").json()["staffing_kpis"]["staffed_fte_on_contracts"]
    assert round(kpi_2x - kpi0, 2) >= 1.9

    _install_scripted_change_of_plan(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="change_headcount",
                        params=[ActionParam(key="target_req_id", value=rid), ActionParam(key="new_headcount", value="1")],
                    )
                ],
            )
        ],
    )
    r2 = client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": "On descend a 1 personne au lieu de 2", "reference_date": "2026-02-20"},
    ).json()
    assert len(r2["applied"]["released_allocation_ids"]) == 1

    conn = connect(db_file)
    confirmed_cnt = conn.execute("SELECT COUNT(*) FROM allocations WHERE request_id = ? AND status = 'confirmed'", (rid,)).fetchone()[0]
    conn.close()
    assert confirmed_cnt == 1
    kpi_1x = client.get("/api/analytics/dashboard?month=2026-03").json()["staffing_kpis"]["staffed_fte_on_contracts"]
    assert round(kpi_2x - kpi_1x, 2) >= 0.95


def test_e2e_midflight_consultant_unavailable_preserves_teammate_and_assigns_replacement(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-person team: Person 2 suddenly unavailable mid-flight -> Person 1 untouched, Person 2 R7-split + time_off, replacement assigned!"""
    client, db_file = e2e_env
    tid, _, rid, alloc_ids, slots = _create_and_confirm_delivery(client, monkeypatch, customer="TeamSwapCorp", headcount=2)
    keep_name, drop_name = slots[0]["person_name"], slots[1]["person_name"]
    keep_alloc, drop_alloc = alloc_ids[0], alloc_ids[1]

    _install_scripted_change_of_plan(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="replace_specialist",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="target_person_name", value=drop_name),
                            ActionParam(key="effective_date", value="2026-03-20"),
                        ],
                    )
                ],
            )
        ],
    )
    r2 = client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": f"{drop_name} ne peut plus continuer a partir du 20 mars, garde {keep_name}", "reference_date": "2026-03-16"},
    ).json()
    assert drop_alloc in r2["applied"]["completed_allocation_ids"]
    assert "replan_options" not in r2["applied"]
    repls = client.get(f"/api/staffing/requests/{rid}/replacement-candidates").json()["candidates"]
    assert repls and all(c["person_id"] != slots[1]["person_id"] for c in repls)

    conn = connect(db_file)
    assert conn.execute("SELECT status FROM allocations WHERE id = ?", (keep_alloc,)).fetchone()[0] == "confirmed"
    conn.close()

    # Assign replacement on Slot 2 cleanly
    ass = client.post(
        "/api/staffing/assign-replacement",
        json={
            "request_id": rid,
            "slot_index": 2,
            "person_id": repls[0]["person_id"],
            "start_date": "2026-03-20",
            "end_date": "2026-04-30",
            "allocated_fte": 1.0,
        },
    )
    assert ass.status_code == 200


def test_e2e_t2_change_skills_and_validation_traps_zero_mutation(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify T2 unknown person ('Marcus Chen'), contradictory dates, >100% FTE reject cleanly with 0 mutations, and change_skills persists!"""
    client, db_file = e2e_env
    tid, _, rid, alloc_ids, _ = _create_and_confirm_delivery(client, monkeypatch, customer="TrapAndSkillCorp")

    _install_scripted_change_of_plan(
        monkeypatch,
        [
            # Trap 1: unknown consultant Marcus Chen
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="replace_specialist",
                        params=[ActionParam(key="target_person_name", value="Marcus Chen"), ActionParam(key="effective_date", value="2026-03-20")],
                    )
                ],
            ),
            # Trap 2: inverted dates June 30 -> April 15
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="shift_dates",
                        params=[ActionParam(key="target_req_id", value=rid), ActionParam(key="new_start_date", value="2026-06-30"), ActionParam(key="new_end_date", value="2026-04-15")],
                    )
                ],
            ),
            # Trap 3: 140% FTE
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="change_fte",
                        params=[ActionParam(key="target_req_id", value=rid), ActionParam(key="new_fte", value="1.4")],
                    )
                ],
            ),
            # Valid change_skills: add vllm_serving!
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="change_skills",
                        params=[ActionParam(key="target_req_id", value=rid), ActionParam(key="added_skill", value="vllm_serving")],
                    )
                ],
            ),
        ],
    )
    r_unk = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Replace Marcus Chen Mar 20", "reference_date": "2026-03-10"}).json()
    assert "unknown_target_person" in r_unk["evaluated"]["policy_or_contradiction_flags"]
    assert not (r_unk.get("applied") or {}).get("applied")

    r_inv = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Shift June 30 to April 15", "reference_date": "2026-03-10"}).json()
    assert "contradictory_dates" in r_inv["evaluated"]["policy_or_contradiction_flags"]
    assert not (r_inv.get("applied") or {}).get("applied")

    r_fte = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Bump to 140% FTE", "reference_date": "2026-03-10"}).json()
    assert "invalid_fte_over_100" in r_fte["evaluated"]["policy_or_contradiction_flags"]
    assert not (r_fte.get("applied") or {}).get("applied")

    r_sk = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Add vLLM serving skill", "reference_date": "2026-03-10"}).json()
    assert r_sk["applied"]["applied"] is True
    conn = connect(db_file)
    skills = [r[0] for r in conn.execute("SELECT s.slug FROM request_skills rs JOIN skills s ON s.id=rs.skill_id WHERE rs.request_id = ?", (rid,)).fetchall()]
    assert conn.execute("SELECT status FROM allocations WHERE id = ?", (alloc_ids[0],)).fetchone()[0] == "confirmed"
    conn.close()
    assert "vllm_serving" in skills


# =============================================================================
# Suite 17: Exhaustive R7 Cutover Date Matrix, War-Room Workshop Block & 3-Phase Selective Cancels
# =============================================================================
@pytest.mark.parametrize(
    ("ref_date", "eff_date", "expect_completed", "expect_released", "expect_clamped"),
    [
        ("2026-02-20", "2026-02-25", False, True, False),   # Pre-kickoff: pure release, 0 completed
        ("2026-03-02", "2026-03-02", False, True, False),   # Exact kickoff day: pure release
        ("2026-03-03", "2026-03-03", True, True, False),    # Day 2 of mission: Day 1 completed, rest released!
        ("2026-03-20", "2026-03-10", True, True, True),     # Retroactive mid-flight: clamped to Mar 20!
        ("2026-04-30", "2026-04-30", True, True, False),    # Final day of mission: Mar 2-Apr 29 completed, Apr 30 released!
        ("2026-05-05", "2026-05-05", True, False, False),   # Post-end date: entire allocation marked completed!
    ],
)
def test_e2e_r7_cutover_date_boundary_matrix(
    e2e_env: tuple[TestClient, Path],
    monkeypatch: pytest.MonkeyPatch,
    ref_date: str,
    eff_date: str,
    expect_completed: bool,
    expect_released: bool,
    expect_clamped: bool,
) -> None:
    """Verify R7 immutability across ALL 6 temporal boundary regimes (pre-kickoff, Day 1, Day 2, retroactive, final day, post-end)."""
    client, _ = e2e_env
    tid, _, _, _, _ = _create_and_confirm_delivery(client, monkeypatch, customer=f"R7Bound_{ref_date}")
    _install_scripted_change_of_plan(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[LLMChangeAction(action_type="cancel_project", params=[ActionParam(key="effective_date", value=eff_date)])],
            )
        ],
    )
    r = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Cancel project", "reference_date": ref_date}).json()
    assert bool(r["applied"]["completed_allocation_ids"]) is expect_completed
    assert bool(r["applied"]["released_allocation_ids"]) is expect_released
    assert ("past_effective_date_clamped_to_today" in r["evaluated"]["warnings"]) is expect_clamped


@pytest.mark.parametrize("cancel_phase", ["workshop", "scoping", "delivery"])
def test_e2e_3phase_selective_cancel_keeps_other_two_phases_confirmed(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch, cancel_phase: str
) -> None:
    """On a 3-phase confirmed deal (workshop + scoping + delivery), cancelling ANY 1 phase leaves the other 2 untouched!"""
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name=f"ThreePhase_{cancel_phase}",
                contract_value_usd=500000,
                requests=[
                    LLMExtractedRequest(kind="workshop", commercial_scope="pre_sales", adhoc_hours=1.0, workshop_datetime_iso="2026-02-24T10:00:00+01:00", region="EMEA", work_mode="remote_ok", primary_skill_slugs=["rag"]),
                    LLMExtractedRequest(kind="scoping", commercial_scope="pre_sales", fte_per_slot=0.2, start_date="2026-02-25", end_date="2026-03-06", region="EMEA", work_mode="remote_ok", primary_skill_slugs=["rag"]),
                    LLMExtractedRequest(kind="delivery", preceded_by_index=1, commercial_scope="customer_contract", fte_per_slot=1.0, start_date="2026-03-09", end_date="2026-04-30", region="EMEA", work_mode="remote_ok", primary_skill_slugs=["rag"]),
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "3-phase deal"}).json()
    pid = r1["project_id"]
    rids = r1["persisted"]["request_ids"]
    assert len(rids) == 3
    for rid in rids:
        pls = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
        pr = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": pls[0]}).json()
        client.post(f"/api/staffing/plans/{pr['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
        client.post(f"/api/staffing/plans/{pr['plan_id']}/confirm", json={"force_staff_approval": True}).raise_for_status()

    idx_map = {"workshop": 0, "scoping": 1, "delivery": 2}
    target_rid = rids[idx_map[cancel_phase]]
    _install_scripted_change_of_plan(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[LLMChangeAction(action_type="cancel_request", params=[ActionParam(key="target_req_id", value=target_rid)])],
            )
        ],
    )
    client.post(f"/api/intake/threads/{tid}/message", json={"message": f"Cancel only {cancel_phase}", "reference_date": "2026-02-20"}).raise_for_status()

    conn = connect(db_file)
    rows = {str(r["kind"]): str(r["status"]) for r in conn.execute("SELECT kind, status FROM staffing_requests WHERE project_id = ?", (pid,)).fetchall()}
    conn.close()
    assert rows[cancel_phase] == "cancelled"
    for other in ("workshop", "scoping", "delivery"):
        if other != cancel_phase:
            assert rows[other] == "confirmed"


def test_e2e_warroom_exclusive_focus_hard_blocks_remote_workshop_on_same_specialist(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2 governance: a specialist confirmed on an `exclusive_focus=True` war-room delivery is HARD-BLOCKED from 1h remote workshops!"""
    client, _ = e2e_env
    _, _, _, _, slots = _create_and_confirm_delivery(
        client, monkeypatch, customer="WarRoomBank", exclusive_focus=True, start_date="2026-03-02", end_date="2026-03-31", skills=["rag"]
    )
    warroom_pid = slots[0]["person_id"]

    # Create a 1h remote RAG workshop during March -> warroom_pid MUST NOT appear in eligible candidates!
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="SideWorkshopCorp",
                requests=[
                    LLMExtractedRequest(
                        kind="workshop",
                        commercial_scope="pre_sales",
                        adhoc_hours=1.0,
                        workshop_datetime_iso="2026-03-11T14:00:00+01:00",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag"],
                    )
                ],
            )
        ],
    )
    t_ws = client.post("/api/intake/threads", json={}).json()["thread_id"]
    ws_rid = client.post(f"/api/intake/threads/{t_ws}/message", json={"message": "1h RAG workshop Mar 11"}).json()["persisted"]["request_ids"][0]
    ws_cands = client.get(f"/api/staffing/requests/{ws_rid}/plans").json()["candidates"]
    assert all(c["person_id"] != warroom_pid for c in ws_cands)


def test_e2e_consecutive_chained_r7_cutovers_same_request(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real-world chaos: confirm 1x -> mid-flight FTE 100%->50% on Mar 16 -> early wrap-up Apr 10 -> mid-flight cancel Apr 1!"""
    client, db_file = e2e_env
    tid, pid, rid, alloc_ids, _ = _create_and_confirm_delivery(client, monkeypatch, customer="ChaosChainCorp")

    _install_scripted_change_of_plan(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[LLMChangeAction(action_type="change_fte", params=[ActionParam(key="target_req_id", value=rid), ActionParam(key="new_fte", value="0.5"), ActionParam(key="effective_date", value="2026-03-16")])],
            ),
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[LLMChangeAction(action_type="shorten_end_date", params=[ActionParam(key="target_req_id", value=rid), ActionParam(key="new_end_date", value="2026-04-10")])],
            ),
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[LLMChangeAction(action_type="cancel_project", params=[ActionParam(key="effective_date", value="2026-04-01")])],
            ),
        ],
    )
    client.post(f"/api/intake/threads/{tid}/message", json={"message": "50% from Mar 16", "reference_date": "2026-03-16"}).raise_for_status()
    client.post(f"/api/intake/threads/{tid}/message", json={"message": "Shorten to Apr 10", "reference_date": "2026-03-25"}).raise_for_status()
    client.post(f"/api/intake/threads/{tid}/message", json={"message": "Cancel Apr 1", "reference_date": "2026-04-01"}).raise_for_status()

    conn = connect(db_file)
    all_allocs = conn.execute("SELECT status, start_date, end_date, allocated_fte FROM allocations WHERE request_id = ? ORDER BY start_date ASC", (rid,)).fetchall()
    proj_st = conn.execute("SELECT commercial_stage FROM projects WHERE id = ?", (pid,)).fetchone()[0]
    conn.close()
    assert proj_st == "cancelled"
    # Mar 2-15 @ 1.0 completed + Mar 16-31 @ 0.5 completed + released lineage rows!
    completed = [a for a in all_allocs if a["status"] == "completed"]
    assert len(completed) == 2
    assert completed[0]["allocated_fte"] == 1.0 and completed[0]["end_date"] == "2026-03-15"
    assert completed[1]["allocated_fte"] == 0.5 and completed[1]["start_date"] == "2026-03-16" and completed[1]["end_date"] == "2026-03-31"
    assert alloc_ids[0] is not None


# =============================================================================
# Suite 18: INSANE Stress Matrix (VIP Arbitration, Multilingual Drop, 4-Phase Add,
# Weekly Ad-Hoc Cap, 3-Region Parallel KPIs, T4 All-Brief-Types Leakage Sweep,
# Hard-Onsite Workshop 0.5 FTE, 150% FTE & Inverted Date Recovery!)
# =============================================================================
def test_e2e_r5_vip_vs_small_arbitration_and_pivot_to_second_specialist(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """VIP $550k vs Small $140k collide on #1 specialist -> confirm VIP -> Small blocked -> Small pivots to #2 & confirms!"""
    client, _ = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="BioGenixVIP",
                contract_value_usd=550000,
                requests=[LLMExtractedRequest(kind="delivery", primary_skill_slugs=["rag"], start_date="2026-03-09", end_date="2026-04-24", region="EMEA", work_mode="remote_ok")],
            ),
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="SmallRetailSprint",
                contract_value_usd=140000,
                requests=[LLMExtractedRequest(kind="delivery", primary_skill_slugs=["rag"], start_date="2026-03-09", end_date="2026-04-24", region="EMEA", work_mode="remote_ok")],
            ),
        ],
    )
    t_vip = client.post("/api/intake/threads", json={}).json()["thread_id"]
    t_sml = client.post("/api/intake/threads", json={}).json()["thread_id"]
    rid_vip = client.post(f"/api/intake/threads/{t_vip}/message", json={"message": "VIP RAG"}).json()["persisted"]["request_ids"][0]
    rid_sml = client.post(f"/api/intake/threads/{t_sml}/message", json={"message": "Small RAG"}).json()["persisted"]["request_ids"][0]

    vip_plan = client.get(f"/api/staffing/requests/{rid_vip}/plans").json()["plans"][0]
    p_vip = client.post(f"/api/staffing/requests/{rid_vip}/propose", json={"plan": vip_plan}).json()
    p_sml = client.post(f"/api/staffing/requests/{rid_sml}/propose", json={"plan": vip_plan}).json()
    assert len(p_sml["collisions_detected"]) >= 1

    # Confirm VIP -> automatically blocks Small on that same specialist!
    client.post(f"/api/staffing/plans/{p_vip['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    assert client.post(f"/api/staffing/plans/{p_vip['plan_id']}/confirm", json={"force_staff_approval": True}).status_code == 200
    assert client.post(f"/api/staffing/plans/{p_sml['plan_id']}/confirm", json={"force_staff_approval": True}).status_code in (400, 409)

    # Small re-scans /plans -> #1 specialist is now gone, #2 is top candidate -> confirms cleanly!
    sml_fresh = client.get(f"/api/staffing/requests/{rid_sml}/plans").json()["plans"]
    assert sml_fresh and sml_fresh[0]["slots"][0]["person_id"] != vip_plan["slots"][0]["person_id"]
    p_sml2 = client.post(f"/api/staffing/requests/{rid_sml}/propose", json={"plan": sml_fresh[0]}).json()
    client.post(f"/api/staffing/plans/{p_sml2['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    assert client.post(f"/api/staffing/plans/{p_sml2['plan_id']}/confirm", json={"force_staff_approval": True}).status_code == 200


def test_e2e_multilingual_german_munich_hard_filter_and_relaxation_expands_pool(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hard-onsite Munich + fluent German filters strictly to German-speaking Munich profiles; relaxing to remote EMEA expands pool!"""
    client, _ = e2e_env
    from backend.domains.intake.schemas import LanguageRequirement

    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="SiemensDE",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        primary_skill_slugs=["rag"],
                        start_date="2026-03-09",
                        end_date="2026-04-24",
                        region="EMEA",
                        city="Munich",
                        work_mode="hard_onsite",
                        required_languages=[LanguageRequirement(language_code="de", min_level="fluent")],
                    )
                ],
            ),
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[
                    PatchOperation(target_index=0, field="clear_languages", value="true"),
                    PatchOperation(target_index=0, field="work_mode", value="remote_ok"),
                ],
            ),
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Munich German RAG"}).json()
    rid1 = r1["persisted"]["request_ids"][0]
    cands_munich = client.get(f"/api/staffing/requests/{rid1}/plans").json()["candidates"]
    assert all(c["city"] == "Munich" for c in cands_munich)

    r2 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Drop German, switch to remote EMEA"}).json()
    rid2 = r2["persisted"]["request_ids"][0]
    cands_emea = client.get(f"/api/staffing/requests/{rid2}/plans").json()["candidates"]
    assert len(cands_emea) > len(cands_munich)
    assert any(c["city"] != "Munich" for c in cands_emea)


def test_e2e_3phase_add_4th_role_mid_thread_preserves_all_phases(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """3-phase deal (workshop + scoping + delivery) + T1b `add_requests` adds 4th MLOps role cleanly without losing links!"""
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="Sanofi4Phase",
                contract_value_usd=450000,
                requests=[
                    LLMExtractedRequest(kind="workshop", commercial_scope="pre_sales", adhoc_hours=1.0, workshop_datetime_iso="2026-02-24T10:00:00+01:00", region="EMEA", work_mode="remote_ok", primary_skill_slugs=["rag"]),
                    LLMExtractedRequest(kind="scoping", commercial_scope="pre_sales", fte_per_slot=0.2, start_date="2026-02-25", end_date="2026-03-06", region="EMEA", work_mode="remote_ok", primary_skill_slugs=["rag"]),
                    LLMExtractedRequest(kind="delivery", preceded_by_index=1, commercial_scope="customer_contract", fte_per_slot=1.0, start_date="2026-03-09", end_date="2026-05-29", region="EMEA", work_mode="remote_ok", primary_skill_slugs=["rag"]),
                ],
            ),
            LLMCorrectionPatch(
                intent="clarification_reply",
                add_requests=[
                    LLMExtractedRequest(kind="delivery", commercial_scope="customer_contract", fte_per_slot=0.5, start_date="2026-03-16", end_date="2026-05-29", region="EMEA", work_mode="remote_ok", matched_job_slugs=["mlops_engineer"], primary_skill_slugs=["vllm_serving"])
                ],
            ),
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "3 phases Sanofi"}).json()
    assert len(r1["persisted"]["request_ids"]) == 3
    r2 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Add 4th MLOps vLLM 50% role"}).json()
    assert len(r2["persisted"]["request_ids"]) == 4

    conn = connect(db_file)
    active = conn.execute("SELECT kind, fte_per_slot FROM staffing_requests WHERE project_id = ? AND status != 'cancelled'", (r2["project_id"],)).fetchall()
    conn.close()
    assert len(active) == 4
    assert any(r["kind"] == "delivery" and r["fte_per_slot"] == 0.5 for r in active)


def test_e2e_parallel_3region_confirmations_update_exact_regional_kpis(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Confirm 3 simultaneous customer deliveries across NA, EMEA, and APAC -> each regional KPI increases by +1.0 FTE!"""
    client, _ = e2e_env
    dash0 = client.get("/api/analytics/dashboard?month=2026-03").json()["staffing_kpis"]
    reg0 = {r["region"]: r["staffed_fte"] for r in dash0["by_region"]}

    for reg, cust in (("NA", "NA_Grid"), ("EMEA", "EMEA_Energy"), ("APAC", "APAC_Fin")):
        _create_and_confirm_delivery(client, monkeypatch, customer=cust, region=reg, start_date="2026-03-02", end_date="2026-04-30")

    dash1 = client.get("/api/analytics/dashboard?month=2026-03").json()["staffing_kpis"]
    reg1 = {r["region"]: r["staffed_fte"] for r in dash1["by_region"]}
    assert round(dash1["staffed_fte_on_contracts"] - dash0["staffed_fte_on_contracts"], 2) >= 2.95
    for reg in ("NA", "EMEA", "APAC"):
        assert round(reg1[reg] - reg0[reg], 2) >= 0.95


def test_e2e_weekly_adhoc_hours_cap_blocks_overloaded_workshop_specialist(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2 governance: booking 4h of remote workshops in one week fills a specialist's weekly ad-hoc cap and excludes them from a 5th hour!"""
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="WorkshopLoadA",
                requests=[LLMExtractedRequest(kind="workshop", commercial_scope="pre_sales", adhoc_hours=4.0, workshop_datetime_iso="2026-03-10T10:00:00+01:00", region="EMEA", work_mode="remote_ok", primary_skill_slugs=["rag"])],
            ),
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="WorkshopLoadB",
                requests=[LLMExtractedRequest(kind="workshop", commercial_scope="pre_sales", adhoc_hours=1.0, workshop_datetime_iso="2026-03-11T14:00:00+01:00", region="EMEA", work_mode="remote_ok", primary_skill_slugs=["rag"])],
            ),
        ],
    )
    t1 = client.post("/api/intake/threads", json={}).json()["thread_id"]
    rid1 = client.post(f"/api/intake/threads/{t1}/message", json={"message": "4h RAG workshop Mar 10"}).json()["persisted"]["request_ids"][0]
    p1 = client.get(f"/api/staffing/requests/{rid1}/plans").json()["plans"][0]
    sp_id = p1["slots"][0]["person_id"]
    prop1 = client.post(f"/api/staffing/requests/{rid1}/propose", json={"plan": p1}).json()
    client.post(f"/api/staffing/plans/{prop1['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    client.post(f"/api/staffing/plans/{prop1['plan_id']}/confirm", json={"force_staff_approval": True}).raise_for_status()

    # Check specialist's cap in DB (default 4.0h/week) -> MUST NOT be eligible for another 1h workshop same week!
    conn = connect(db_file)
    cap = float(conn.execute("SELECT max_adhoc_hours_per_week FROM people WHERE id = ?", (sp_id,)).fetchone()[0])
    conn.close()
    if cap <= 4.0:
        t2 = client.post("/api/intake/threads", json={}).json()["thread_id"]
        rid2 = client.post(f"/api/intake/threads/{t2}/message", json={"message": "1h RAG workshop Mar 11"}).json()["persisted"]["request_ids"][0]
        cands2 = client.get(f"/api/staffing/requests/{rid2}/plans").json()["candidates"]
        assert all(c["person_id"] != sp_id for c in cands2)


def test_e2e_hard_onsite_workshop_requires_half_fte_and_exact_city(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Variant 2C: a hard on-site workshop in Paris requires local Paris specialists and 0.5 FTE (not 0.0 FTE)!"""
    client, _ = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="ParisBoardWorkshop",
                requests=[
                    LLMExtractedRequest(
                        kind="workshop",
                        commercial_scope="pre_sales",
                        adhoc_hours=2.0,
                        workshop_datetime_iso="2026-03-11T10:00:00+01:00",
                        region="EMEA",
                        city="Paris",
                        work_mode="hard_onsite",
                        primary_skill_slugs=["rag"],
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r = client.post(f"/api/intake/threads/{tid}/message", json={"message": "2h onsite Paris workshop"}).json()
    assert r["evaluated"]["requests"][0]["fte_per_slot"] >= 0.5
    rid = r["persisted"]["request_ids"][0]
    cands = client.get(f"/api/staffing/requests/{rid}/plans").json()["candidates"]
    assert cands and all(c["city"] == "Paris" for c in cands)


def test_e2e_150_fte_and_inverted_dates_recovery_loop(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """User enters 150% FTE + inverted dates -> blocked cleanly -> user corrects -> ready & matched!"""
    client, _ = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="DecathlonFix",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        fte_per_slot=1.5,
                        start_date="2026-05-15",
                        end_date="2026-03-16",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["mlops"],
                    )
                ],
            ),
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[
                    PatchOperation(target_index=0, field="fte_per_slot", value="1.0"),
                    PatchOperation(target_index=0, field="start_date", value="2026-03-16"),
                    PatchOperation(target_index=0, field="end_date", value="2026-05-15"),
                ],
            ),
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "150% FTE May 15 to Mar 16"}).json()
    assert r1["evaluated"]["overall_status"] == "needs_info"
    assert "invalid_fte_over_100" in r1["evaluated"]["policy_or_contradiction_flags"]
    assert "contradictory_dates" in r1["evaluated"]["policy_or_contradiction_flags"]

    r2 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "100% FTE Mar 16 to May 15"}).json()
    assert r2["evaluated"]["overall_status"] == "ready"
    rid = r2["persisted"]["request_ids"][0]
    assert client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]


@pytest.mark.parametrize("brief_type", ["client_external", "staff_mission", "staff_handover"])
@pytest.mark.parametrize(
    ("secret_key", "secret_val"),
    [
        ("internal_margin_pct", 72),
        ("person_salary_eur", 195000),
        ("daily_cost_rate_eur", 1350),
        ("competing_customer", "Customer Y"),
        ("hr_medical_reason", "burnout leave"),
        ("rejected_plan_b_notes", "Client rejected relay"),
    ],
)
def test_e2e_t4_layer1_whitelist_strips_all_6_secret_vectors_across_all_3_brief_types(
    brief_type: str, secret_key: str, secret_val: Any
) -> None:
    """Exhaustive 18-cell matrix: Layer-1 cloisonnement strips EVERY secret vector before Mistral sees 1 token!"""
    from backend.domains.briefs.sanitizer import build_cloisonned_brief_context

    raw = {
        "customer_name": "Customer X",
        "project_title": "Forecasting Delivery",
        "recipient_name": "Alice Martin",
        "outgoing_person": "Bruno Rossi",
        "incoming_person": "Alice Martin",
        "start_date": "2026-03-01",
        "end_date": "2026-04-30",
        "internal_only_metadata": {secret_key: secret_val},
        secret_key: secret_val,
    }
    safe, _, stripped = build_cloisonned_brief_context(brief_type, raw)  # type: ignore[arg-type]
    assert str(secret_val) not in str(safe)
    assert secret_key in stripped or f"internal_only_metadata.{secret_key}" in stripped


def test_e2e_localized_city_aliases_munchen_londres_singapour_match_hard_onsite(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for e2e_26: localized city names ('München', 'Londres', 'Singapour') normalize cleanly & match local hubs!"""
    client, _ = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="SiemensAlias",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        primary_skill_slugs=["mlops", "vllm_serving"],
                        start_date="2026-03-09",
                        end_date="2026-04-24",
                        region="EMEA",
                        city="München",
                        work_mode="hard_onsite",
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r = client.post(f"/api/intake/threads/{tid}/message", json={"message": "RAG vor Ort München"}).json()
    assert r["evaluated"]["requests"][0]["city"] == "Munich"
    rid = r["persisted"]["request_ids"][0]
    cands = client.get(f"/api/staffing/requests/{rid}/plans").json()["candidates"]
    assert len(cands) >= 1 and all(c["city"] == "Munich" for c in cands)


def test_e2e_plan_b3_never_fabricates_low_skill_shift_on_tokyo_scarcity(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for e2e_27: Tokyo hard-onsite Time Series with 0 local TS profiles must stay honestly unfilled (no 13/100 CV Plan B3!)."""
    client, _ = e2e_env
    from backend.domains.intake.schemas import LanguageRequirement

    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="RakutenScarcity",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=2,
                        primary_skill_slugs=["time_series", "demand_forecasting"],
                        adjacent_skill_slugs=["python", "data_pipelines"],
                        start_date="2026-03-02",
                        end_date="2026-04-30",
                        region="APAC",
                        city="Tokyo",
                        work_mode="hard_onsite",
                        required_languages=[LanguageRequirement(language_code="ja", min_level="native")],
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r = client.post(f"/api/intake/threads/{tid}/message", json={"message": "2x Time Series Tokyo native ja"}).json()
    rid = r["persisted"]["request_ids"][0]
    out = client.get(f"/api/staffing/requests/{rid}/plans").json()
    assert out["is_unfilled"] is True
    assert out["plans"] == []


def test_e2e_replace_primary_skills_clears_stale_job_and_unfilled_duplicate(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for e2e_27: full skill pivot (`replace_primary_skills`) clears stale prior job bundle and cancels prior `unfilled` request."""
    client, db_file = e2e_env
    from backend.domains.intake.schemas import LanguageRequirement

    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="RakutenPivot",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=2,
                        matched_job_slugs=["data_scientist"],
                        primary_skill_slugs=["time_series"],
                        start_date="2026-03-02",
                        end_date="2026-04-30",
                        region="APAC",
                        city="Tokyo",
                        work_mode="hard_onsite",
                        required_languages=[LanguageRequirement(language_code="ja", min_level="native")],
                    )
                ],
            ),
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[
                    PatchOperation(target_index=0, field="work_mode", value="remote_ok"),
                    PatchOperation(target_index=0, field="remove_language", value="Japanese"),
                    PatchOperation(target_index=0, field="replace_primary_skills", value="rag,agentic_workflows"),
                ],
            ),
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "2x Tokyo TS native Japanese"}).json()
    pid = r1["project_id"]
    rid1 = r1["persisted"]["request_ids"][0]
    p1 = client.get(f"/api/staffing/requests/{rid1}/plans").json()
    assert p1["is_unfilled"] is True
    client.post(f"/api/staffing/requests/{rid1}/escalate-unfilled", json={"reason": p1["unfilled_reason"]}).raise_for_status()

    r2 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Switch to remote APAC RAG+Agents, drop Japanese"}).json()
    rid2 = r2["persisted"]["request_ids"][0]
    assert r2["evaluated"]["requests"][0]["expanded_from_jobs"] == []
    assert r2["evaluated"]["requests"][0]["required_languages"] == []
    p2 = client.get(f"/api/staffing/requests/{rid2}/plans").json()
    assert p2["is_unfilled"] is False and len(p2["plans"]) >= 1

    conn = connect(db_file)
    active = conn.execute("SELECT id, status FROM staffing_requests WHERE project_id = ? AND status != 'cancelled'", (pid,)).fetchall()
    conn.close()
    assert len(active) == 1 and active[0]["id"] == rid2


def test_e2e_pure_sales_role_does_not_false_match_solutions_architect(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pure commercial 'sales' / 'Account Executive' must NOT match `solutions_architect` and must yield honest 0 matches!"""
    from backend.domains.intake.skill_search import get_job_index

    assert get_job_index().search_batch(["sales", "commercial", "account executive"])["unique_job_profiles"] == []
    sa_hits = get_job_index().search_batch(["solutions architect", "presales"])["unique_job_profiles"]
    assert any(j["slug"] == "solutions_architect" for j in sa_hits)

    client, _ = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="EDF",
                requests=[
                    LLMExtractedRequest(
                        kind="workshop",
                        commercial_scope="pre_sales",
                        adhoc_hours=1.0,
                        start_date="2026-12-16",
                        end_date="2026-12-18",
                        region="GLOBAL",
                        work_mode="remote_ok",
                        primary_skill_slugs=[],
                        adjacent_skill_slugs=["energy_utilities"],
                        emerging_skills=["sales_account_executive"],
                        bio_keywords=["sales", "account executive", "commercial"],
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    rid = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Un sales en urgence pour EDF"}).json()["persisted"]["request_ids"][0]
    out = client.get(f"/api/staffing/requests/{rid}/plans").json()
    assert out["is_unfilled"] is True
    assert out["candidates"] == []


def test_e2e_seed_anchored_to_today_aligns_live_kpis_with_current_month() -> None:
    """Live seed anchored to `dt.date.today()` aligns 420-profile utilization & KPIs with today's real month (0 FK errors)."""
    from backend.domains.analytics.kpis import get_contract_staffing_kpis

    today = dt.date.today()
    conn = connect(":memory:")
    stats = seed_database(conn, scenario="golden_1b", include_showcase_queue=True, anchor_date=today)
    fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    kpis = get_contract_staffing_kpis(conn, month=today.strftime("%Y-%m"))
    conn.close()
    assert stats["people"] == 420
    assert len(fk_errors) == 0
    assert kpis["staffed_fte_on_contracts"] > 200.0


def test_e2e_hybrid_local_city_bonus_ranks_london_strictly_above_remote_emea_cities(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """On `hybrid` in London, local London specialists earn +5 pts and strictly outrank equal-skill Zurich/Madrid profiles."""
    client, _ = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="LondonHybridCo",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        primary_skill_slugs=["sql_analytics", "data_pipelines", "python"],
                        start_date="2026-03-09",
                        end_date="2026-03-30",
                        region="EMEA",
                        city="London",
                        work_mode="hybrid",
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    rid = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Hybrid London data analyst"}).json()["persisted"]["request_ids"][0]
    cands = client.get(f"/api/staffing/requests/{rid}/plans").json()["candidates"]
    london = [c for c in cands if c["city"] == "London"]
    non_london = [c for c in cands if c["city"] != "London"]
    assert london and non_london
    assert cands[0]["city"] == "London"
    assert london[0]["fit_score"] > non_london[0]["fit_score"]
    assert any("travel/commute" in w for w in non_london[0]["warnings"])


def test_e2e_mixed_project_confirmed_scoping_plus_incomplete_delivery_stays_in_t1b(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """If scoping is confirmed while delivery is still `needs_info`, thread MUST stay in T1b to finish delivery intake!"""
    client, _ = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="MixedPhaseCo",
                requests=[
                    LLMExtractedRequest(kind="scoping", commercial_scope="pre_sales", fte_per_slot=0.2, start_date="2026-02-19", end_date="2026-02-27", region="EMEA", work_mode="remote_ok", primary_skill_slugs=["rag"]),
                    LLMExtractedRequest(kind="delivery", preceded_by_index=0, commercial_scope="customer_contract", primary_skill_slugs=["rag"]),
                ],
            ),
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[
                    PatchOperation(target_index=1, field="start_date", value="2026-03-09"),
                    PatchOperation(target_index=1, field="end_date", value="2026-04-24"),
                    PatchOperation(target_index=1, field="region", value="EMEA"),
                    PatchOperation(target_index=1, field="work_mode", value="remote_ok"),
                ],
            ),
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Scoping ready + delivery needs_info"}).json()
    scoping_rid = r1["persisted"]["request_ids"][0]
    pls = client.get(f"/api/staffing/requests/{scoping_rid}/plans").json()["plans"]
    pr = client.post(f"/api/staffing/requests/{scoping_rid}/propose", json={"plan": pls[0]}).json()
    client.post(f"/api/staffing/plans/{pr['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    client.post(f"/api/staffing/plans/{pr['plan_id']}/confirm", json={"force_staff_approval": True}).raise_for_status()

    # Now finish delivery intake -> MUST route to `t1b_intake_patch` (NOT trapped in T2)!
    r2 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Delivery is Mar 9 - Apr 24 remote EMEA"}).json()
    assert r2["route"] == "t1b_intake_patch"
    assert r2["evaluated"]["overall_status"] == "ready"


def test_reactive_decline_multi_slot_releases_siblings_even_after_al_approval_and_scopes_exclusion_per_request(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """When Slot 1 declines on a 2-slot plan (even after AL already approved it), ALL sibling soft-holds are released,
    the plan is superseded & unconfirmable, and exclusion is strictly scoped to THAT request (not global!)."""
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="DualSlotBank",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=2,
                        fte_per_slot=1.0,
                        start_date="2026-04-06",
                        end_date="2026-05-01",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag", "python"],
                    )
                ],
            ),
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="OtherClientCo",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=1,
                        fte_per_slot=1.0,
                        start_date="2026-04-06",
                        end_date="2026-05-01",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag", "python"],
                    )
                ],
            ),
        ],
    )
    t1 = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{t1}/message", json={"message": "Need 2 RAG engineers for DualSlotBank"}).json()
    req1_id = r1["persisted"]["request_ids"][0]

    t2 = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r2 = client.post(f"/api/intake/threads/{t2}/message", json={"message": "Need 1 RAG engineer for OtherClientCo"}).json()
    req2_id = r2["persisted"]["request_ids"][0]

    plans1 = client.get(f"/api/staffing/requests/{req1_id}/plans").json()
    assert plans1["plans"] and len(plans1["plans"][0]["slots"]) >= 2
    proposed = client.post(f"/api/staffing/requests/{req1_id}/propose", json={"plan": plans1["plans"][0]}).json()
    assert len(proposed["allocation_ids"]) >= 2

    # Account Lead approves FIRST — then Specialist on Slot 1 declines!
    client.post(f"/api/staffing/plans/{proposed['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    declined_pid = plans1["plans"][0]["slots"][0]["person_id"]
    dec = client.post(
        f"/api/staffing/allocations/{proposed['allocation_ids'][0]}/staff-checkin",
        json={"decision": "declined_with_constraint", "feedback": "Prior medical appointment"},
    )
    assert dec.status_code == 200
    assert dec.json()["plan_superseded"] is True

    # Sibling soft-hold on Slot 2 must ALSO be cancelled (no zombie soft-holds!)
    conn = connect(db_file)
    alloc_rows = conn.execute(
        "SELECT id, status, staff_approval_status FROM allocations WHERE plan_id = ?",
        (proposed["plan_id"],),
    ).fetchall()
    plan_row = conn.execute("SELECT al_approval_status FROM staffing_plans WHERE id = ?", (proposed["plan_id"],)).fetchone()
    conn.close()
    assert all(r["status"] == "cancelled" for r in alloc_rows)
    assert plan_row["al_approval_status"] == "superseded"

    # Confirming superseded plan MUST fail (409)
    assert client.post(f"/api/staffing/plans/{proposed['plan_id']}/confirm", json={"force_staff_approval": True}).status_code == 409

    # Declined specialist is excluded from DualSlotBank (req1_id), yet STILL available for OtherClientCo (req2_id)!
    rep1 = client.get(f"/api/staffing/requests/{req1_id}/plans").json()
    assert all(c["person_id"] != declined_pid for c in rep1["candidates"])
    rep2 = client.get(f"/api/staffing/requests/{req2_id}/plans").json()
    assert any(c["person_id"] == declined_pid for c in rep2["candidates"])


def test_r5_collision_supersedes_losing_plan_and_alerts_sm_without_al_ghost(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Confirming Winner on a soft-hold collision MUST supersede Loser's staffing_plan (no AL ghost!),
    cancel any sibling slots on Loser, expose `collision_superseded_notice` in SM queue, and let SM re-match Loser."""
    client, _db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="WinnerBank",
                contract_value_usd=480000,
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=1,
                        fte_per_slot=1.0,
                        start_date="2026-04-06",
                        end_date="2026-05-01",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag", "python"],
                    )
                ],
            ),
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="LoserRetail",
                contract_value_usd=180000,
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=2,
                        fte_per_slot=1.0,
                        start_date="2026-04-06",
                        end_date="2026-05-01",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag", "python"],
                    )
                ],
            ),
        ],
    )
    t_win = client.post("/api/intake/threads", json={}).json()["thread_id"]
    win_req_id = client.post(f"/api/intake/threads/{t_win}/message", json={"message": "WinnerBank RAG"}).json()["persisted"]["request_ids"][0]
    t_los = client.post("/api/intake/threads", json={}).json()["thread_id"]
    los_req_id = client.post(f"/api/intake/threads/{t_los}/message", json={"message": "LoserRetail 2x RAG"}).json()["persisted"]["request_ids"][0]

    win_plans = client.get(f"/api/staffing/requests/{win_req_id}/plans").json()["plans"]
    los_plans = client.get(f"/api/staffing/requests/{los_req_id}/plans").json()["plans"]
    assert win_plans and los_plans
    contested_pid = win_plans[0]["slots"][0]["person_id"]
    contested_name = win_plans[0]["slots"][0]["person_name"]
    assert any(s["person_id"] == contested_pid for s in los_plans[0]["slots"])

    # Both propose plans containing the same specialist -> R5 collision detected!
    p_win = client.post(f"/api/staffing/requests/{win_req_id}/propose", json={"plan": win_plans[0]}).json()
    p_los = client.post(f"/api/staffing/requests/{los_req_id}/propose", json={"plan": los_plans[0]}).json()
    assert p_los["collisions_detected"], "Expected R5 PROPOSED collision detection"

    # Confirm Winner -> Loser's plan MUST become superseded (no AL ghost!), ALL sibling allocations cancelled!
    conf_win = client.post(f"/api/staffing/plans/{p_win['plan_id']}/confirm", json={"force_staff_approval": True})
    assert conf_win.status_code == 200
    assert conf_win.json()["superseded_collisions"]

    # Stale AL approve (409) and stale SM confirm (409) on Loser's superseded plan are BLOCKED!
    assert client.post(f"/api/staffing/plans/{p_los['plan_id']}/al-decision", json={"decision": "approved"}).status_code == 409
    assert client.post(f"/api/staffing/plans/{p_los['plan_id']}/confirm", json={"force_staff_approval": True}).status_code == 409

    # SM queue shows Loser back in 'ready', 0 sent_to_al ghost plans, and crisp collision_superseded_notice!
    queue = client.get("/api/staffing/queue").json()["projects"]
    los_req = next(r for prj in queue for r in prj["requests"] if r["id"] == los_req_id)
    assert los_req["status"] == "ready"
    assert los_req["allocations"] == []
    assert all(pl["al_approval_status"] != "sent_to_al" for pl in los_req["plans"])
    assert los_req["collision_superseded_notice"] is not None
    assert los_req["collision_superseded_notice"]["person_name"] == contested_name
    assert los_req["collision_superseded_notice"]["winner_customer"] == "WinnerBank"

    # SM re-matches Loser -> contested specialist is now booked on WinnerBank -> fresh team proposed & confirmed!
    los_rematch = client.get(f"/api/staffing/requests/{los_req_id}/plans").json()["plans"]
    assert los_rematch
    assert all(s["person_id"] != contested_pid for s in los_rematch[0]["slots"])
    p_los2 = client.post(f"/api/staffing/requests/{los_req_id}/propose", json={"plan": los_rematch[0]}).json()
    assert client.post(f"/api/staffing/plans/{p_los2['plan_id']}/confirm", json={"force_staff_approval": True}).status_code == 200


def test_sm_withdraws_proposed_plan_and_re_matches_without_excluding_specialist(
    e2e_env: tuple[TestClient, Path],
) -> None:
    """When SM changes mind and withdraws a PROPOSED plan, soft-holds & AL queue clear cleanly,
    request returns to `ready`, and the specialist is NOT excluded (unlike specialist decline)."""
    client, _db_file = e2e_env
    cy_plans = client.get("/api/staffing/requests/REQ-CUST-Y/plans").json()["plans"]
    assert cy_plans
    first_pid = cy_plans[0]["slots"][0]["person_id"]
    p1 = client.post("/api/staffing/requests/REQ-CUST-Y/propose", json={"plan": cy_plans[0]}).json()

    # Specialist currently sees the proposed option in their inbox
    inbox_before = client.get(f"/api/talent/people/{first_pid}/inbox").json()
    assert any(a["id"] == p1["allocation_ids"][0] for a in inbox_before["allocations"])

    # SM withdraws proposal
    wd = client.post(f"/api/staffing/plans/{p1['plan_id']}/withdraw", json={"reason": "Want to check Plan B first"})
    assert wd.status_code == 200
    assert wd.json()["al_approval_status"] == "superseded"
    assert wd.json()["request_status"] == "ready"

    # Withdrawn plan cannot be confirmed (409) or withdrawn twice (409)
    assert client.post(f"/api/staffing/plans/{p1['plan_id']}/confirm", json={"force_staff_approval": True}).status_code == 409
    assert client.post(f"/api/staffing/plans/{p1['plan_id']}/withdraw", json={}).status_code == 409

    # Specialist inbox cleared AND AL queue cleared AND specialist still matchable!
    inbox_after = client.get(f"/api/talent/people/{first_pid}/inbox").json()
    assert all(a["id"] != p1["allocation_ids"][0] for a in inbox_after["allocations"])
    cy_plans_after = client.get("/api/staffing/requests/REQ-CUST-Y/plans").json()
    assert cy_plans_after["excluded_declined_names"] == []
    assert any(c["person_id"] == first_pid for c in cy_plans_after["candidates"])


def test_al_rejection_surfaces_reason_in_queue_and_clears_after_plan_b_pivot(
    e2e_env: tuple[TestClient, Path],
) -> None:
    """When Account Lead rejects a proposed plan with a reason, SM queue immediately surfaces `latest_rejected_plan`,
    confirming the rejected plan is blocked (409), and pivoting to an alternate plan clears the alert."""
    client, _db_file = e2e_env
    cy_plans = client.get("/api/staffing/requests/REQ-CUST-Y/plans").json()["plans"]
    assert cy_plans
    p1 = client.post("/api/staffing/requests/REQ-CUST-Y/propose", json={"plan": cy_plans[0]}).json()

    rej = client.post(
        f"/api/staffing/plans/{p1['plan_id']}/al-decision",
        json={"decision": "rejected", "reason": "Firm client deadline April 30 — no shift allowed"},
    )
    assert rej.status_code == 200

    # Rejected plan cannot be confirmed
    assert client.post(f"/api/staffing/plans/{p1['plan_id']}/confirm", json={"force_staff_approval": True}).status_code == 409

    # Queue surfaces latest_rejected_plan with exact AL feedback
    queue = client.get("/api/staffing/queue").json()["projects"]
    cy_req = next(r for prj in queue for r in prj["requests"] if r["id"] == "REQ-CUST-Y")
    assert cy_req["status"] == "ready"
    assert cy_req["latest_rejected_plan"] is not None
    assert "April 30" in str(cy_req["latest_rejected_plan"]["al_rejection_reason"])

    # SM pivots to an alternative plan -> rejection alert clears cleanly!
    alt_plan = cy_plans[1] if len(cy_plans) > 1 else cy_plans[0]
    p2 = client.post("/api/staffing/requests/REQ-CUST-Y/propose", json={"plan": alt_plan}).json()
    queue_after = client.get("/api/staffing/queue").json()["projects"]
    cy_req_after = next(r for prj in queue_after for r in prj["requests"] if r["id"] == "REQ-CUST-Y")
    assert cy_req_after["status"] == "proposed"
    assert cy_req_after["latest_rejected_plan"] is None
    assert client.post(f"/api/staffing/plans/{p2['plan_id']}/confirm", json={"force_staff_approval": True}).status_code == 200


def test_variant_1e_specialist_inbox_unavailability_surfaces_partial_cutover_and_1click_replacement(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """When a confirmed specialist reports mid-flight unavailability from Specialist Inbox, SM queue surfaces
    `partial_cutover`, `/replacement-candidates` returns valid non-continuing replacements, R5 blocks overbooking,
    and 1-click `/assign-replacement` restores the request to `confirmed` while keeping past work `completed`."""
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="RelayAir",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=2,
                        fte_per_slot=1.0,
                        start_date="2026-04-06",
                        end_date="2026-05-15",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag", "python"],
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    res = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Need 2 RAG engineers for RelayAir"}).json()
    pid_proj = res["persisted"]["project_id"]
    rid = res["persisted"]["request_ids"][0]

    plans = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
    assert plans and len(plans[0]["slots"]) >= 2
    p1 = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": plans[0]}).json()
    client.post(f"/api/staffing/plans/{p1['plan_id']}/confirm", json={"force_staff_approval": True}).raise_for_status()

    slot1_pid = plans[0]["slots"][0]["person_id"]
    slot2_pid = plans[0]["slots"][1]["person_id"]
    slot2_name = plans[0]["slots"][1]["person_name"]

    # Slot 2 specialist triggers Variant 1E unavailability mid-flight from Specialist Inbox!
    unav = client.post(
        f"/api/talent/people/{slot2_pid}/unavailability",
        json={"project_id": pid_proj, "effective_date": "2026-04-20", "reference_date": "2026-04-20"},
    )
    assert unav.status_code == 200
    assert unav.json()["applied"]["completed_allocation_ids"]
    assert unav.json()["applied"]["released_allocation_ids"]

    # SM queue immediately shows `partial` + `partial_cutover` metadata!
    queue = client.get("/api/staffing/queue").json()["projects"]
    req_q = next(r for prj in queue for r in prj["requests"] if r["id"] == rid)
    assert req_q["status"] == "partial"
    assert req_q["partial_cutover"] is not None
    assert req_q["partial_cutover"]["slot_index"] == 2
    assert req_q["partial_cutover"]["cutover_date"] == "2026-04-20"
    assert req_q["partial_cutover"]["outgoing_person_name"] == slot2_name

    # SM fetches 1-click replacement candidates (must exclude outgoing specialist AND continuing Slot 1 teammate!)
    rep = client.get(f"/api/staffing/requests/{rid}/replacement-candidates")
    assert rep.status_code == 200
    rep_body = rep.json()
    assert rep_body["candidates"]
    cand_ids = {c["person_id"] for c in rep_body["candidates"]}
    assert slot1_pid not in cand_ids
    assert slot2_pid not in cand_ids

    # R5 overbooking guard: trying to assign outgoing specialist (now on time_off) MUST fail (409)!
    bad_assign = client.post(
        "/api/staffing/assign-replacement",
        json={
            "request_id": rid,
            "slot_index": 2,
            "person_id": slot2_pid,
            "start_date": "2026-04-20",
            "end_date": "2026-05-15",
            "allocated_fte": 1.0,
        },
    )
    assert bad_assign.status_code == 409

    # 1-click confirm valid replacement -> request returns to `confirmed`, Slot 1 untouched, past frozen as `completed`!
    chosen = rep_body["candidates"][0]
    ok_assign = client.post(
        "/api/staffing/assign-replacement",
        json={
            "request_id": rid,
            "slot_index": rep_body["slot_index"],
            "person_id": chosen["person_id"],
            "start_date": rep_body["cutover_date"],
            "end_date": rep_body["end_date"],
            "allocated_fte": rep_body["allocated_fte"],
        },
    )
    assert ok_assign.status_code == 200
    assert ok_assign.json()["request_status"] == "confirmed"

    conn = connect(db_file)
    slot2_completed = conn.execute(
        "SELECT end_date FROM allocations WHERE request_id = ? AND person_id = ? AND status = 'completed'",
        (rid, slot2_pid),
    ).fetchone()
    slot1_still_confirmed = conn.execute(
        "SELECT start_date, end_date FROM allocations WHERE request_id = ? AND person_id = ? AND status = 'confirmed'",
        (rid, slot1_pid),
    ).fetchone()
    conn.close()
    assert slot2_completed is not None and slot2_completed["end_date"] == "2026-04-19"
    assert slot1_still_confirmed is not None and slot1_still_confirmed["start_date"] == "2026-04-06"


def test_t2_date_shift_flags_dates_out_of_sync_and_reconfirm_releases_old_allocations(
    e2e_env: tuple[TestClient, Path],
) -> None:
    """When T2 shifts dates on a confirmed request, SM queue flags `dates_out_of_sync`, and confirming a new plan
    atomically releases the old confirmed allocations so zero ghost allocations remain."""
    client, db_file = e2e_env
    cy_plans = client.get("/api/staffing/requests/REQ-CUST-Y/plans").json()["plans"]
    p1 = client.post("/api/staffing/requests/REQ-CUST-Y/propose", json={"plan": cy_plans[0]}).json()
    client.post(f"/api/staffing/plans/{p1['plan_id']}/confirm", json={"force_staff_approval": True}).raise_for_status()

    # Apply a deterministic pre-kickoff T2 date shift on REQ-CUST-Y (Mar 2-Apr 30 -> Mar 16-May 15)
    from backend.domains.staffing.cutover.rules import evaluate_change_of_plan
    from backend.domains.staffing.cutover.schemas import (
        ActionParam,
        LLMChangeAction,
        LLMChangeOfPlanExtraction,
    )
    from backend.domains.staffing.cutover.service import apply_cutover_change
    from backend.domains.staffing.read_models import build_active_plan_dict

    conn = connect(db_file)
    proj_id = str(conn.execute("SELECT project_id FROM staffing_requests WHERE id = 'REQ-CUST-Y'").fetchone()["project_id"])
    active = build_active_plan_dict(conn, proj_id)
    raw = LLMChangeOfPlanExtraction(
        intent="change_of_plan",
        actions=[
            LLMChangeAction(
                action_type="shift_dates",
                target_req_id="REQ-CUST-Y",
                params=[
                    ActionParam(key="new_start_date", value="2026-03-16"),
                    ActionParam(key="new_end_date", value="2026-05-15"),
                ],
                reason_summary="Client shifted kickoff by 2 weeks",
            )
        ],
    )
    ev = evaluate_change_of_plan(raw, active_plan=active, reference_date=dt.date(2026, 2, 24))
    apply_cutover_change(conn, project_id=proj_id, evaluated=ev, reference_date=dt.date(2026, 2, 24))
    conn.commit()
    conn.close()

    # SM queue MUST flag dates_out_of_sync = True
    queue = client.get("/api/staffing/queue").json()["projects"]
    cy_req = next(r for prj in queue for r in prj["requests"] if r["id"] == "REQ-CUST-Y")
    assert cy_req["dates_out_of_sync"] is True

    # SM re-matches on the new window, proposes & confirms -> old confirmed allocs released & dates_out_of_sync clears!
    new_plans = client.get("/api/staffing/requests/REQ-CUST-Y/plans?upgrade=true").json()["plans"]
    assert new_plans
    p2 = client.post("/api/staffing/requests/REQ-CUST-Y/propose", json={"plan": new_plans[0]}).json()
    conf2 = client.post(f"/api/staffing/plans/{p2['plan_id']}/confirm", json={"force_staff_approval": True})
    assert conf2.status_code == 200
    assert conf2.json()["released_old_ids"], "Prior confirmed allocation on old window must be released!"

    queue_after = client.get("/api/staffing/queue").json()["projects"]
    cy_req_after = next(r for prj in queue_after for r in prj["requests"] if r["id"] == "REQ-CUST-Y")
    assert cy_req_after["dates_out_of_sync"] is False


def test_double_specialist_decline_chain_excludes_both_and_promotes_third(
    e2e_env: tuple[TestClient, Path],
) -> None:
    """When specialist #1 declines AND then replacement #2 ALSO declines, the matcher auto-excludes BOTH
    and promotes #3 to Plan A #1 cleanly."""
    client, _db_file = e2e_env
    p_init = client.get("/api/staffing/requests/REQ-CUST-Y/plans").json()["plans"]
    assert p_init
    pid1 = p_init[0]["slots"][0]["person_id"]
    name1 = p_init[0]["slots"][0]["person_name"]
    prop1 = client.post("/api/staffing/requests/REQ-CUST-Y/propose", json={"plan": p_init[0]}).json()
    client.post(
        f"/api/staffing/allocations/{prop1['allocation_ids'][0]}/staff-checkin",
        json={"decision": "declined_with_constraint", "feedback": "Conflict #1"},
    ).raise_for_status()

    # Rematch #1 -> #1 excluded, #2 promoted -> propose #2 -> #2 ALSO declines!
    rematch1 = client.get("/api/staffing/requests/REQ-CUST-Y/plans").json()
    assert rematch1["plans"] and name1 in rematch1["excluded_declined_names"]
    pid2 = rematch1["plans"][0]["slots"][0]["person_id"]
    name2 = rematch1["plans"][0]["slots"][0]["person_name"]
    assert pid2 != pid1
    prop2 = client.post("/api/staffing/requests/REQ-CUST-Y/propose", json={"plan": rematch1["plans"][0]}).json()
    client.post(
        f"/api/staffing/allocations/{prop2['allocation_ids'][0]}/staff-checkin",
        json={"decision": "declined_with_constraint", "feedback": "Conflict #2"},
    ).raise_for_status()

    # Rematch #2 -> BOTH #1 and #2 excluded -> #3 promoted and confirmed cleanly!
    rematch2 = client.get("/api/staffing/requests/REQ-CUST-Y/plans").json()
    assert name1 in rematch2["excluded_declined_names"]
    assert name2 in rematch2["excluded_declined_names"]
    assert all(c["person_id"] not in (pid1, pid2) for c in rematch2["candidates"])
    assert rematch2["plans"]
    pid3 = rematch2["plans"][0]["slots"][0]["person_id"]
    assert pid3 not in (pid1, pid2)
    prop3 = client.post("/api/staffing/requests/REQ-CUST-Y/propose", json={"plan": rematch2["plans"][0]}).json()
    client.post(f"/api/staffing/plans/{prop3['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    client.post(
        f"/api/staffing/allocations/{prop3['allocation_ids'][0]}/staff-checkin",
        json={"decision": "approved"},
    ).raise_for_status()
    assert client.post(f"/api/staffing/plans/{prop3['plan_id']}/confirm", json={"force_staff_approval": False}).status_code == 200


def test_t1b_remove_first_role_preserves_second_role_proposed_plan_and_decline_history(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """When AL drops role 0 ('Oublie le premier poste') via T1b on a 2-role project:
    1) If role 1 has an active PROPOSED plan in AL queue, role 1 keeps its request_id & sent_to_al plan untouched!
    2) If role 1 had a specialist decline, role 1 keeps its request_id, declined_allocations alert, & matcher exclusion!"""
    client, _db_file = e2e_env

    # Scenario A: Role 1 has an active PROPOSED plan waiting in AL approval queue
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="EngieKeepProposed",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=1,
                        fte_per_slot=1.0,
                        start_date="2026-04-06",
                        end_date="2026-05-15",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag", "python"],
                    ),
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=1,
                        fte_per_slot=1.0,
                        start_date="2026-04-06",
                        end_date="2026-05-15",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["frontend_react", "backend_api"],
                    ),
                ],
            ),
            LLMCorrectionPatch(
                intent="clarification_reply",
                remove_request_indices=[0],
            ),
        ],
    )
    t1 = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{t1}/message", json={"message": "2 roles for EngieKeepProposed"}).json()
    rid0, rid1 = r1["persisted"]["request_ids"]

    pl0 = client.get(f"/api/staffing/requests/{rid0}/plans").json()["plans"][0]
    pl1 = client.get(f"/api/staffing/requests/{rid1}/plans").json()["plans"][0]
    p0 = client.post(f"/api/staffing/requests/{rid0}/propose", json={"plan": pl0, "send_to_al": True}).json()
    p1 = client.post(f"/api/staffing/requests/{rid1}/propose", json={"plan": pl1, "send_to_al": True}).json()

    # AL removes role 0 -> role 0 cancelled & superseded, role 1 PRESERVED with same request_id + active sent_to_al plan!
    r2 = client.post(f"/api/intake/threads/{t1}/message", json={"message": "Oublie le premier poste finalement"}).json()
    assert r2["persisted"]["request_ids"] == [rid1]

    queue = client.get("/api/staffing/queue").json()["projects"]
    engie = next(p for p in queue if p["customer_name"] == "EngieKeepProposed")
    req0_after = next(r for r in engie["requests"] if r["id"] == rid0)
    req1_after = next(r for r in engie["requests"] if r["id"] == rid1)
    assert req0_after["status"] == "cancelled"
    assert all(pl["al_approval_status"] == "superseded" for pl in req0_after["plans"] if pl["id"] == p0["plan_id"])
    assert req1_after["status"] == "proposed"
    assert any(pl["id"] == p1["plan_id"] and pl["al_approval_status"] == "sent_to_al" for pl in req1_after["plans"])
    assert len(req1_after["allocations"]) >= 1

    # Scenario B: Role 1 had a specialist decline -> AL removes role 0 -> decline history & matcher exclusion MUST survive!
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="EngieKeepDecline",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=1,
                        fte_per_slot=1.0,
                        start_date="2026-04-06",
                        end_date="2026-05-15",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag", "python"],
                    ),
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=1,
                        fte_per_slot=1.0,
                        start_date="2026-04-06",
                        end_date="2026-05-15",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["frontend_react", "backend_api"],
                    ),
                ],
            ),
            LLMCorrectionPatch(
                intent="clarification_reply",
                remove_request_indices=[0],
            ),
        ],
    )
    t2 = client.post("/api/intake/threads", json={}).json()["thread_id"]
    rb1 = client.post(f"/api/intake/threads/{t2}/message", json={"message": "2 roles for EngieKeepDecline"}).json()
    _b0, b1 = rb1["persisted"]["request_ids"]
    pl_b1 = client.get(f"/api/staffing/requests/{b1}/plans").json()["plans"][0]
    declined_pid = pl_b1["slots"][0]["person_id"]
    declined_name = pl_b1["slots"][0]["person_name"]
    pb1 = client.post(f"/api/staffing/requests/{b1}/propose", json={"plan": pl_b1}).json()
    client.post(
        f"/api/staffing/allocations/{pb1['allocation_ids'][0]}/staff-checkin",
        json={"decision": "declined_with_constraint", "feedback": "Schedule conflict"},
    ).raise_for_status()

    # AL drops role 0 -> role 1 MUST keep its exact request_id `b1`, its decline alert, AND exclude declined specialist!
    rb2 = client.post(f"/api/intake/threads/{t2}/message", json={"message": "Oublie le premier poste finalement"}).json()
    assert rb2["persisted"]["request_ids"] == [b1]

    queue2 = client.get("/api/staffing/queue").json()["projects"]
    engie2 = next(p for p in queue2 if p["customer_name"] == "EngieKeepDecline")
    req_b1 = next(r for r in engie2["requests"] if r["id"] == b1)
    assert req_b1["status"] == "ready"
    assert len(req_b1["declined_allocations"]) == 1
    assert req_b1["declined_allocations"][0]["person_name"] == declined_name

    rematch = client.get(f"/api/staffing/requests/{b1}/plans").json()
    assert declined_name in rematch["excluded_declined_names"]
    assert all(c["person_id"] != declined_pid for c in rematch["candidates"])


def test_t1b_prior_state_exposes_al_safe_live_staffing_status_without_r9_leak(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """_build_prior_state_from_db exposes AL-safe `live_staffing_status` (awaiting SM final confirm,
    proposed specialist names) while strictly hiding private specialist decline feedback (R9)."""
    from backend.domains.intake.persistence import build_prior_state_from_db

    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="BNPStatusCheck",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=1,
                        fte_per_slot=1.0,
                        start_date="2026-04-06",
                        end_date="2026-05-15",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag", "python"],
                    ),
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=1,
                        fte_per_slot=0.5,
                        start_date="2026-04-06",
                        end_date="2026-05-15",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["sql_analytics", "data_pipelines"],
                    ),
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "1 AI full time + 1 Data part time"}).json()
    proj_id = r1["persisted"]["project_id"]
    rid0, rid1 = r1["persisted"]["request_ids"]

    # Role 0: propose + AL approve + Staff accept -> auto-confirms cleanly into confirmed_staffed!
    pl0 = client.get(f"/api/staffing/requests/{rid0}/plans").json()["plans"][0]
    p0 = client.post(f"/api/staffing/requests/{rid0}/propose", json={"plan": pl0, "send_to_al": True}).json()
    client.post(f"/api/staffing/plans/{p0['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()
    checkin0 = client.post(
        f"/api/staffing/allocations/{p0['allocation_ids'][0]}/staff-checkin",
        json={"decision": "approved"},
    )
    checkin0.raise_for_status()
    assert checkin0.json()["auto_confirmed"] is True

    # Role 1: propose + Specialist declines with private HR/medical reason -> MUST NOT leak into prior_state (R9)!
    pl1 = client.get(f"/api/staffing/requests/{rid1}/plans").json()["plans"][0]
    p1 = client.post(f"/api/staffing/requests/{rid1}/propose", json={"plan": pl1}).json()
    client.post(
        f"/api/staffing/allocations/{p1['allocation_ids'][0]}/staff-checkin",
        json={"decision": "declined_with_constraint", "feedback": "Private medical surgery"},
    ).raise_for_status()

    conn = connect(db_file)
    prior = build_prior_state_from_db(conn, proj_id)
    conn.close()
    assert prior is not None and len(prior["requests"]) == 2
    st0 = prior["requests"][0]["live_staffing_status"]
    st1 = prior["requests"][1]["live_staffing_status"]

    assert st0["request_status"] == "confirmed"
    assert st0["awaiting_next_step"] == "confirmed_staffed"
    assert st0["assigned_people"][0]["full_name"] == pl0["slots"][0]["person_name"]
    assert st0["assigned_people"][0]["specialist_accepted"] is True

    assert st1["request_status"] == "ready"
    assert st1["awaiting_next_step"] == "staffing_manager_matching_and_proposal"
    assert st1["assigned_people"] == []
    assert "medical" not in str(prior).lower()
    assert "surgery" not in str(prior).lower()


def test_e2e_sequential_staff_first_then_al_auto_confirm_workflow(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify sequential Staff-First -> AL Auto-Confirm lifecycle:
    1. SM proposes (default send_to_al=False) -> al_approval_status='draft' (AL is NOT bothered yet!).
    2. First specialist declines -> plan superseded cleanly behind the scenes.
    3. SM proposes replacement -> Specialist accepts -> auto-promoted to 'sent_to_al' + AL thread update.
    4. AL approves -> auto-confirmed immediately (no 2nd SM click!) + confirmation message in AL thread.
    """
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="SeqFlowCorp",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=1,
                        fte_per_slot=1.0,
                        start_date="2026-04-06",
                        end_date="2026-05-15",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag", "python"],
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "1 Applied AI for SeqFlowCorp"}).json()
    rid = r1["persisted"]["request_ids"][0]

    # Step 1: SM proposes with default send_to_al=False -> draft (NOT sent_to_al!)
    pl1 = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"][0]
    p1 = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": pl1}).json()
    assert p1["al_approval_status"] == "draft"

    # Step 2: Specialist declines -> superseded silently without ever bothering AL
    dec = client.post(
        f"/api/staffing/allocations/{p1['allocation_ids'][0]}/staff-checkin",
        json={"decision": "declined_with_constraint", "feedback": "Family trip"},
    )
    dec.raise_for_status()
    assert dec.json()["plan_superseded"] is True

    # Step 3: SM proposes replacement -> Specialist accepts -> auto-promotes to AL + thread update!
    pl2 = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"][0]
    p2 = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": pl2}).json()
    assert p2["al_approval_status"] == "draft"

    acc = client.post(
        f"/api/staffing/allocations/{p2['allocation_ids'][0]}/staff-checkin",
        json={"decision": "approved", "feedback": "Count me in"},
    )
    acc.raise_for_status()
    assert acc.json()["promoted_to_al"] is True
    assert acc.json()["auto_confirmed"] is False

    conn = connect(db_file)
    assert conn.execute("SELECT al_approval_status FROM staffing_plans WHERE id = ?", (p2["plan_id"],)).fetchone()[0] == "sent_to_al"
    conn.close()

    # Step 4: AL approves -> AUTO-CONFIRMS immediately without a 2nd SM click!
    al_ok = client.post(f"/api/staffing/plans/{p2['plan_id']}/al-decision", json={"decision": "approved"})
    al_ok.raise_for_status()
    body = al_ok.json()
    assert body["auto_confirmed"] is True
    assert body["confirmation"]["status"] == "confirmed"

    conn = connect(db_file)
    assert conn.execute("SELECT status FROM staffing_requests WHERE id = ?", (rid,)).fetchone()[0] == "confirmed"
    assert conn.execute("SELECT status FROM allocations WHERE id = ?", (p2["allocation_ids"][0],)).fetchone()[0] == "confirmed"
    conn.close()

    # Verify automatic lifecycle updates were posted to the AL intake thread
    th = client.get(f"/api/intake/threads/{tid}").json()
    contents = [m["content"] for m in th["messages"]]
    assert any("confirmé sa disponibilité" in c for c in contents)
    assert any("Staffing confirmé pour SeqFlowCorp" in c for c in contents)


# =============================================================================
# Suite 23: Backend Hardening & Normalized API Contract Tests (Pack 1 + Pack 2)
# =============================================================================
def test_api_contract_taxonomy_threads_patch_and_typed_errors(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify normalized frontend-ready API endpoints, typed 404/409/400 status codes,
    server-side seed filtering, JSON body support, and read-only /api/health."""
    client, db_file = e2e_env

    # 1. Read-only /api/health returns database stats without errors
    h = client.get("/api/health")
    assert h.status_code == 200
    assert h.json()["database"]["people"] == 420

    # 2. Taxonomy endpoints for new UI selectors
    sk = client.get("/api/taxonomy/skills?category=LLM%20%26%20Agents")
    assert sk.status_code == 200
    sk_body = sk.json()
    assert sk_body["count"] >= 5
    assert any(s["slug"] == "rag" for s in sk_body["skills"])

    jobs = client.get("/api/taxonomy/jobs")
    assert jobs.status_code == 200
    jobs_body = jobs.json()
    assert jobs_body["count"] >= 5
    assert any(j["slug"] == "fde" for j in jobs_body["jobs"])
    assert any(lg["code"] == "fr" for lg in jobs_body["languages"])

    # 3. Single-thread fetch endpoint (200 + 404)
    tid = client.post("/api/intake/threads", json={"account_lead_name": "Gabriel"}).json()["thread_id"]
    th = client.get(f"/api/intake/threads/{tid}")
    assert th.status_code == 200
    assert th.json()["id"] == tid
    assert client.get("/api/intake/threads/THR-DOES-NOT-EXIST").status_code == 404

    # 4. Typed 404 status codes on unknown resources & 400 on invalid analytics month
    assert client.get("/api/staffing/requests/REQ-MISSING/plans").status_code == 404
    assert (
        client.post(
            "/api/staffing/requests/REQ-MISSING/propose",
            json={"plan": {"slots": [{"person_id": "P-ALICE", "start_date": "2026-03-01", "end_date": "2026-03-15"}]}},
        ).status_code
        == 404
    )
    assert client.post("/api/staffing/plans/PLN-MISSING/al-decision", json={"decision": "approved"}).status_code == 404
    assert client.post("/api/staffing/plans/PLN-MISSING/confirm", json={}).status_code == 404
    assert client.post("/api/staffing/plans/PLN-MISSING/withdraw", json={}).status_code == 404
    assert client.post("/api/staffing/allocations/ALLOC-MISSING/staff-checkin", json={"decision": "approved"}).status_code == 404
    assert client.get("/api/staffing/requests/REQ-MISSING/replacement-candidates").status_code == 404
    assert client.get("/api/briefs/allocations/ALLOC-MISSING/ics").status_code == 404
    assert client.get("/api/analytics/dashboard?month=2026-99").status_code == 400
    assert client.get("/api/analytics/dashboard?month=not-a-month").status_code == 400

    # 5. Server-side include_seed filtering & cleaned queue schema (no raw *_json duplicates)
    q_default = client.get("/api/staffing/queue").json()["projects"]
    assert all(p["id"] not in ("PRJ-ALPHA", "PRJ-BETA", "PRJ-GAMMA") for p in q_default)
    q_with_seed = client.get("/api/staffing/queue?include_seed=true").json()["projects"]
    assert any(p["id"] == "PRJ-ALPHA" for p in q_with_seed)
    sample_req = next(r for p in q_default for r in p["requests"])
    assert "missing_blocking_fields_json" not in sample_req
    assert "assumed_defaults_json" not in sample_req
    assert "workshop_datetime_iso" in sample_req
    assert isinstance(sample_req["exclusive_focus"], bool)

    # 6. Talent directory returns filtered total_matching + inbox returns availability_month & current_month_availability
    ppl = client.get("/api/talent/people?region=APAC&limit=5").json()
    assert ppl["total_active"] == 420
    assert 0 < ppl["total_matching"] < 420
    assert len(ppl["people"]) == 5
    inbox = client.get("/api/talent/people/P-ALICE/inbox").json()
    assert inbox["availability_month"] == dt.date.today().strftime("%Y-%m")
    assert inbox["current_month_availability"] == inbox["march_availability"]

    # 7. Manual PATCH /api/staffing/requests/{id}: completes needs_info -> ready, supersedes stale proposal, validates dates
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="PatchableCorp",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        primary_skill_slugs=["rag"],
                        region="EMEA",
                    )
                ],
            )
        ],
    )
    r_init = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Need RAG in EMEA"}).json()
    rid = r_init["persisted"]["request_ids"][0]

    # Inverted dates rejected with 400
    bad_dates = client.patch(
        f"/api/staffing/requests/{rid}",
        json={"start_date": "2026-04-30", "end_date": "2026-03-01"},
    )
    assert bad_dates.status_code == 400

    # Completing dates + work_mode transitions needs_info -> ready
    patched = client.patch(
        f"/api/staffing/requests/{rid}",
        json={
            "start_date": "2026-03-09",
            "end_date": "2026-04-17",
            "work_mode": "remote_ok",
            "contract_value_usd": 250000,
        },
    )
    assert patched.status_code == 200
    assert patched.json()["status"] == "ready"
    assert patched.json()["missing_blocking_fields"] == []

    # Propose a plan, then PATCH request specs -> stale proposal is cleanly superseded!
    plans = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
    prop = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": plans[0]}).json()
    patched2 = client.patch(
        f"/api/staffing/requests/{rid}",
        json={"headcount_needed": 2},
    )
    assert patched2.status_code == 200
    assert patched2.json()["status"] == "ready"
    conn = connect(db_file)
    pl_st = conn.execute("SELECT al_approval_status FROM staffing_plans WHERE id = ?", (prop["plan_id"],)).fetchone()[0]
    conn.close()
    assert pl_st == "superseded"

    # 8. Escalate unfilled via JSON body AND verify unified intake cancel closes that alert!
    esc = client.post(
        f"/api/staffing/requests/{rid}/escalate-unfilled",
        json={"reason": "Client budget freeze test"},
    )
    assert esc.status_code == 200
    alert_id = esc.json()["alert_id"]

    _install_scripted_intake(
        monkeypatch,
        [LLMCorrectionPatch(intent="clarification_reply", remove_request_indices=[0])],
    )
    canc = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Cancel everything"}).json()
    assert canc["persisted"]["status"] == "cancelled"
    conn = connect(db_file)
    alert_st = conn.execute("SELECT status FROM leadership_alerts WHERE id = ?", (alert_id,)).fetchone()[0]
    conn.close()
    assert alert_st == "actioned"

    # Editing a cancelled request returns 409 Conflict
    assert client.patch(f"/api/staffing/requests/{rid}", json={"headcount_needed": 3}).status_code == 409

    # 9. /api/demo/reset accepts clean JSON body
    rst = client.post("/api/demo/reset", json={"scenario": "golden_1a"})
    assert rst.status_code == 200
    assert rst.json()["scenario"] == "golden_1a"


def test_headcount_expansion_slot_gets_primary_role_and_unavailability_persists_reason(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify two subtle Pack 1 bug fixes:
    1. Filling a new `headcount_expansion` slot marks `role_in_slot='primary'` & `is_handover_overlap=0`.
    2. `ReportUnavailabilityRequest.reason` is persisted onto `time_off.reason`.
    """
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="ExpandTech",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=1,
                        fte_per_slot=1.0,
                        primary_skill_slugs=["rag"],
                        start_date="2026-03-09",
                        end_date="2026-04-24",
                        region="EMEA",
                        work_mode="remote_ok",
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "1 RAG EMEA"}).json()
    proj_id = r1["project_id"]
    rid = r1["persisted"]["request_ids"][0]
    p0 = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"][0]
    prop = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": p0}).json()
    client.post(f"/api/staffing/plans/{prop['plan_id']}/confirm", json={"force_staff_approval": True}).raise_for_status()

    # Expand headcount 1 -> 2 via T2 cutover -> status becomes 'partial' with reason='headcount_expansion'
    from backend.domains.staffing.cutover.service import apply_cutover_change
    from backend.domains.staffing.read_models import build_active_plan_dict

    conn = connect(db_file)
    active = build_active_plan_dict(conn, proj_id)
    raw = LLMChangeOfPlanExtraction(
        intent="change_of_plan",
        actions=[
            LLMChangeAction(
                action_type="change_headcount",
                target_req_id=rid,
                params=[ActionParam(key="new_headcount", value="2")],
                reason_summary="Expand team to 2",
            )
        ],
    )
    ev = evaluate_change_of_plan(raw, active_plan=active, reference_date=dt.date(2026, 3, 20))
    apply_cutover_change(conn, project_id=proj_id, evaluated=ev, reference_date=dt.date(2026, 3, 20))
    conn.commit()
    conn.close()

    rep_cands = client.get(f"/api/staffing/requests/{rid}/replacement-candidates").json()
    assert rep_cands["reason"] == "headcount_expansion"
    assert rep_cands["slot_index"] == 2
    cand2 = rep_cands["candidates"][0]

    assigned = client.post(
        "/api/staffing/assign-replacement",
        json={
            "request_id": rid,
            "slot_index": 2,
            "person_id": cand2["person_id"],
            "start_date": rep_cands["cutover_date"],
            "end_date": rep_cands["end_date"],
            "allocated_fte": 1.0,
        },
    )
    assert assigned.status_code == 200
    assert assigned.json()["role_in_slot"] == "primary"
    conn = connect(db_file)
    row = conn.execute(
        "SELECT role_in_slot, is_handover_overlap FROM allocations WHERE id = ?",
        (assigned.json()["allocation_id"],),
    ).fetchone()
    conn.close()
    assert row["role_in_slot"] == "primary"
    assert int(row["is_handover_overlap"]) == 0

    # Now trigger unavailability on Slot 2 with explicit enum reason -> verify persisted in time_off.reason!
    unavail = client.post(
        f"/api/talent/people/{cand2['person_id']}/unavailability",
        json={
            "project_id": proj_id,
            "effective_date": "2026-04-06",
            "reason": "pto",
            "reference_date": "2026-04-01",
        },
    )
    assert unavail.status_code == 200
    conn = connect(db_file)
    to_row = conn.execute(
        "SELECT reason FROM time_off WHERE person_id = ? AND start_date = '2026-04-06'",
        (cand2["person_id"],),
    ).fetchone()
    conn.close()
    assert to_row is not None
    assert to_row["reason"] == "pto"


def test_transactional_sse_suppresses_events_on_rollback_and_flushes_on_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Events published inside `db_session()` MUST NOT fire on rollback and MUST fire after commit."""
    from backend.core.db import db_session
    from backend.core.events import event_bus

    fired: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(event_bus, "publish_immediate", lambda ev_type, payload=None: fired.append((ev_type, payload or {})))

    db_file = tmp_path / "sse_tx.db"

    # 1. Rolled-back transaction -> 0 SSE events emitted
    with pytest.raises(RuntimeError, match="boom"), db_session(db_file) as conn:
        conn.execute("CREATE TABLE t (x INT)")
        event_bus.publish("ghost_event", {"should_not_fire": True})
        raise RuntimeError("boom")
    assert fired == []

    # 2. Committed transaction -> buffered SSE event flushed strictly after commit
    with db_session(db_file) as conn:
        conn.execute("CREATE TABLE t2 (x INT)")
        event_bus.publish("committed_event", {"ok": True})
        assert fired == []  # Not fired yet before commit!
    assert fired == [("committed_event", {"ok": True})]















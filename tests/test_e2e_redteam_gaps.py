"""Comprehensive E2E Red-Team Regression Suite (15 Cross-Lifecycle Journeys).

Directly guards every P0/P1 blind spot surfaced by Gabriel's live SNCF testing and our dual
red-team audits across T1/T1b, manual PATCH, sequential Staff-First -> AL Auto-Confirm,
T2 Change-of-Plan & R7 Cutovers, T4 Briefs, and R8/R9 Analytics KPIs.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.core.config import get_settings
from backend.core.db import connect
from backend.core.exceptions import DomainValidationError
from backend.core.seed import seed_database
from backend.domains.analytics.kpis import get_unfilled_demand
from backend.domains.briefs.agent import BriefAgent, BriefRunTrace
from backend.domains.briefs.schemas import EvaluatedBriefResult
from backend.domains.briefs.service import generate_and_persist_project_briefs
from backend.domains.intake.agent import IntakeAgent, IntakeRunTrace
from backend.domains.intake.rules import apply_correction_patch, evaluate_intake
from backend.domains.intake.schemas import (
    LLMCorrectionPatch,
    LLMExtractedRequest,
    LLMIntakeExtraction,
    PatchOperation,
)
from backend.domains.staffing.coverage import evaluate_request_coverage
from backend.domains.staffing.cutover.agent import ChangeOfPlanAgent, ChangeOfPlanRunTrace
from backend.domains.staffing.cutover.rules import evaluate_change_of_plan
from backend.domains.staffing.cutover.schemas import (
    ActionParam,
    LLMChangeAction,
    LLMChangeOfPlanExtraction,
)
from backend.domains.staffing.cutover.service import (
    assign_slot_replacement,
    describe_partial_cutover,
)
from backend.domains.talent.capacity import compute_person_window_availability
from backend.main import app


@pytest.fixture()
def e2e_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[tuple[TestClient, Path], None, None]:
    db_file = tmp_path / "e2e_redteam.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    get_settings.cache_clear()
    conn = connect(db_file)
    seed_database(conn, scenario="golden_1b", include_showcase_queue=False)
    conn.close()

    monkeypatch.setattr(
        "backend.domains.intake.router.compose_natural_thread_reply",
        lambda **kwargs: (kwargs["fallback_text"], 1.0),
    )
    with TestClient(app) as client:
        yield client, db_file
    get_settings.cache_clear()


def _install_scripted_intake(monkeypatch: pytest.MonkeyPatch, steps: list[Any]) -> None:
    queue = list(steps)

    def _fake_init(self: Any, **kwargs: Any) -> None:
        self.default_model = "mistral-large-latest"

    def _fake_run(
        self: Any,
        user_message: str,
        *,
        reference_date: dt.date | None = None,
        prior_state: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> IntakeRunTrace:
        assert queue, f"No scripted intake step left for: {user_message}"
        raw = queue.pop(0)
        if isinstance(raw, LLMCorrectionPatch):
            assert prior_state is not None
            merged = apply_correction_patch(prior_state, raw)
            ev = evaluate_intake(merged, prior_state=None)
        else:
            ev = evaluate_intake(raw, prior_state=prior_state)
        return IntakeRunTrace(
            model="mistral-large-latest",
            prompt_version="v2_patch",
            schema_valid=True,
            evaluated=ev,
            raw_extraction=raw if isinstance(raw, LLMIntakeExtraction) else None,
            input_prompt=user_message,
            raw_llm_json=raw.model_dump_json(),
            latency_ms=4.0,
            prompt_tokens=100,
            completion_tokens=40,
            cost_usd=0.0001,
        )

    monkeypatch.setattr(IntakeAgent, "__init__", _fake_init)
    monkeypatch.setattr(IntakeAgent, "run", _fake_run)


def _install_scripted_t2(monkeypatch: pytest.MonkeyPatch, steps: list[LLMChangeOfPlanExtraction]) -> None:
    queue = list(steps)

    def _fake_init(self: Any, **kwargs: Any) -> None:
        self.default_model = "mistral-large-latest"

    def _fake_run(
        self: Any,
        user_message: str,
        *,
        active_plan: dict[str, Any],
        reference_date: dt.date | None = None,
        **kwargs: Any,
    ) -> ChangeOfPlanRunTrace:
        assert queue, f"No scripted T2 step left for: {user_message}"
        raw = queue.pop(0)
        ref = reference_date or dt.date(2026, 3, 20)
        ev = evaluate_change_of_plan(raw, active_plan=active_plan, reference_date=ref)
        return ChangeOfPlanRunTrace(
            model="mistral-large-latest",
            prompt_version="v1",
            schema_valid=True,
            evaluated=ev,
            raw_extraction=raw,
            input_prompt=user_message,
            raw_llm_json=raw.model_dump_json(),
            latency_ms=5.0,
            prompt_tokens=120,
            completion_tokens=50,
            cost_usd=0.0001,
        )

    monkeypatch.setattr(ChangeOfPlanAgent, "__init__", _fake_init)
    monkeypatch.setattr(ChangeOfPlanAgent, "run", _fake_run)


def _create_and_confirm_delivery(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    *,
    customer: str,
    start_date: str = "2026-03-02",
    end_date: str = "2026-04-30",
    headcount: int = 1,
    fte: float = 1.0,
    skills: list[str] | None = None,
    jobs: list[str] | None = None,
    region: str = "EMEA",
    work_mode: str = "remote_ok",
    city: str | None = None,
    contract_value: float | None = 240000.0,
    ref_date: str = "2026-02-20",
) -> tuple[str, str, str, list[str]]:
    """Helper: T1 -> SM propose (sequential) -> Staff accept -> AL auto-confirm."""
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name=customer,
                contract_value_usd=contract_value,
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=headcount,
                        fte_per_slot=fte,
                        start_date=start_date,
                        end_date=end_date,
                        region=region,  # type: ignore[arg-type]
                        work_mode=work_mode,  # type: ignore[arg-type]
                        city=city,
                        primary_skill_slugs=skills or ["rag", "python"],
                        matched_job_slugs=jobs or [],
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": f"Staffing for {customer}", "reference_date": ref_date},
    ).json()
    pid = r1["persisted"]["project_id"]
    rid = r1["persisted"]["request_ids"][0]
    plans = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
    assert plans, f"No plans found for {customer}"
    prop = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": plans[0]}).json()
    for aid in prop["allocation_ids"]:
        client.post(f"/api/staffing/allocations/{aid}/staff-checkin", json={"decision": "approved"}).raise_for_status()
    al_res = client.post(f"/api/staffing/plans/{prop['plan_id']}/al-decision", json={"decision": "approved"})
    al_res.raise_for_status()
    assert al_res.json()["auto_confirmed"] is True
    return tid, pid, rid, prop["allocation_ids"]


# -----------------------------------------------------------------------------
# 1. Gabriel's exact live SNCF pivot: Data Analyst delivery -> FDE 3h Workshop
# -----------------------------------------------------------------------------
def test_e2e_sncf_pivot_data_analyst_delivery_to_fde_3h_workshop_replaces_skills(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env
    tid, pid, rid, _ = _create_and_confirm_delivery(
        client,
        monkeypatch,
        customer="SNCFPivot",
        start_date="2026-12-18",
        end_date="2027-01-15",
        fte=0.5,
        skills=["sql_analytics", "data_pipelines", "econometrics", "time_series"],
        ref_date="2026-12-16",
    )

    # T2 total pivot: Data Analyst delivery -> FDE AI 3h workshop on Dec 18
    _install_scripted_t2(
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
                            ActionParam(key="new_adhoc_hours", value="3.0"),
                            ActionParam(key="new_start_date", value="2026-12-18"),
                            ActionParam(key="replaced_job_slug", value="fde"),
                        ],
                    )
                ],
            )
        ],
    )
    resp = client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": "Changement total de plan, FDE pour un workshop AI de 3H vendredi 18", "reference_date": "2026-12-16"},
    )
    resp.raise_for_status()

    conn = connect(db_file)
    req_row = conn.execute("SELECT * FROM staffing_requests WHERE id = ?", (rid,)).fetchone()
    skill_slugs = {
        str(r[0])
        for r in conn.execute(
            "SELECT s.slug FROM request_skills rs JOIN skills s ON s.id = rs.skill_id WHERE rs.request_id = ?",
            (rid,),
        ).fetchall()
    }
    proj_row = conn.execute("SELECT contract_end_date FROM projects WHERE id = ?", (pid,)).fetchone()
    conn.close()

    assert req_row["kind"] == "workshop"
    assert req_row["commercial_scope"] == "pre_sales"
    assert float(req_row["adhoc_hours"]) == 3.0
    assert req_row["status"] == "ready"
    assert req_row["end_date"] == "2026-12-18"
    # P0.1: pre-sales workshop must NOT contaminate projects.contract_end_date once delivery is gone!
    assert proj_row["contract_end_date"] is None
    # Old Data Analyst skills MUST be gone, FDE skills MUST be present!
    assert "econometrics" not in skill_slugs
    assert "time_series" not in skill_slugs
    assert "rag" in skill_slugs and "python" in skill_slugs

    # Rematch -> sequential confirm -> verify thread, .ics, and Google Calendar say "Workshop 3h" (NEVER "0% FTE"!)
    ws_plans = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
    assert ws_plans
    prop = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": ws_plans[0]}).json()
    aid = prop["allocation_ids"][0]
    sp_id = ws_plans[0]["slots"][0]["person_id"]
    client.post(f"/api/staffing/allocations/{aid}/staff-checkin", json={"decision": "approved"}).raise_for_status()
    client.post(f"/api/staffing/plans/{prop['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()

    th = client.get(f"/api/intake/threads/{tid}").json()
    conf_msg = [m["content"] for m in th["messages"] if "Staffing confirmé" in m["content"]][-1]
    assert "Workshop 3h" in conf_msg
    assert "0% FTE" not in conf_msg

    ics = client.get(f"/api/briefs/allocations/{aid}/ics").text
    assert "Workshop 3h" in ics
    assert "0% FTE" not in ics

    inbox = client.get(f"/api/talent/people/{sp_id}/inbox").json()
    my_alloc = next(a for a in inbox["allocations"] if a["id"] == aid)
    assert "Workshop" in my_alloc["google_calendar_url"]
    assert "0%25+FTE" not in my_alloc["google_calendar_url"]


# -----------------------------------------------------------------------------
# 2. Compound replace_specialist + extend_end_date (t2_15) — ZERO deadlock!
# -----------------------------------------------------------------------------
def test_e2e_t2_15_compound_replace_specialist_plus_extend_end_date_no_deadlock(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env
    tid, pid, rid, _alloc_ids = _create_and_confirm_delivery(
        client,
        monkeypatch,
        customer="CompoundExt",
        start_date="2026-03-02",
        end_date="2026-04-30",
        headcount=2,
        skills=["rag", "python"],
        contract_value=360000.0,
    )
    conn = connect(db_file)
    allocs = conn.execute(
        "SELECT a.slot_index, p.full_name FROM allocations a JOIN people p ON p.id=a.person_id WHERE a.request_id=? AND a.status='confirmed' ORDER BY a.slot_index",
        (rid,),
    ).fetchall()
    conn.close()
    p1_name, p2_name = str(allocs[0]["full_name"]), str(allocs[1]["full_name"])

    _install_scripted_t2(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    # Deliberately emit replace_specialist BEFORE extend_end_date to test canonical ordering!
                    LLMChangeAction(
                        action_type="replace_specialist",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="target_person_name", value=p2_name),
                            ActionParam(key="effective_date", value="2026-04-01"),
                        ],
                        reason_summary="pto",
                    ),
                    LLMChangeAction(
                        action_type="extend_end_date",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="new_end_date", value="2026-05-15"),
                        ],
                    ),
                    LLMChangeAction(
                        action_type="change_contract_value",
                        params=[ActionParam(key="new_contract_value_usd", value="440000")],
                    ),
                ],
            )
        ],
    )
    r = client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": f"Replace {p2_name} Apr 1, extend to May 15, budget $440k", "reference_date": "2026-03-20"},
    )
    r.raise_for_status()

    rc = client.get(f"/api/staffing/requests/{rid}/replacement-candidates").json()
    assert rc["cutover_date"] == "2026-04-01"
    assert rc["end_date"] == "2026-05-15"
    assert rc["candidates"]

    cand = rc["candidates"][0]
    assigned = client.post(
        "/api/staffing/assign-replacement",
        json={
            "request_id": rid,
            "slot_index": rc["slot_index"],
            "person_id": cand["person_id"],
            "start_date": rc["cutover_date"],
            "end_date": rc["end_date"],
            "allocated_fte": rc["allocated_fte"],
        },
    )
    assigned.raise_for_status()
    assert assigned.json()["request_status"] == "confirmed"

    conn = connect(db_file)
    p1_row = conn.execute(
        "SELECT a.end_date, a.status FROM allocations a JOIN people p ON p.id=a.person_id WHERE a.request_id=? AND p.full_name=?",
        (rid, p1_name),
    ).fetchone()
    proj = conn.execute("SELECT contract_value_usd, contract_end_date FROM projects WHERE id=?", (pid,)).fetchone()
    conn.close()
    assert p1_row["status"] == "confirmed" and p1_row["end_date"] == "2026-05-15"
    assert float(proj["contract_value_usd"]) == 440000.0
    assert proj["contract_end_date"] == "2026-05-15"


# -----------------------------------------------------------------------------
# 3. Client-fit swap (t2_08) MUST NOT blacklist specialist in global `time_off`
# -----------------------------------------------------------------------------
def test_e2e_t2_08_client_fit_swap_does_not_blacklist_specialist_in_time_off(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env
    tid, _, rid, _ = _create_and_confirm_delivery(
        client, monkeypatch, customer="EuroBankFit", start_date="2026-03-02", end_date="2026-04-30", headcount=2
    )
    conn = connect(db_file)
    p1 = conn.execute(
        "SELECT a.person_id, p.full_name FROM allocations a JOIN people p ON p.id=a.person_id WHERE a.request_id=? AND a.slot_index=1",
        (rid,),
    ).fetchone()
    conn.close()

    _install_scripted_t2(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="replace_specialist",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="target_person_name", value=str(p1["full_name"])),
                            ActionParam(key="effective_date", value="2026-03-16"),
                            ActionParam(key="mark_specialist_unavailable", value="false"),
                        ],
                        reason_summary="Client chemistry fit mismatch",
                    )
                ],
            )
        ],
    )
    client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": f"Swap {p1['full_name']} starting March 16 due to client fit", "reference_date": "2026-03-11"},
    ).raise_for_status()

    conn = connect(db_file)
    to_cnt = conn.execute("SELECT COUNT(*) FROM time_off WHERE person_id = ?", (p1["person_id"],)).fetchone()[0]
    av = compute_person_window_availability(conn, str(p1["person_id"]), "2026-03-16", "2026-04-30")
    conn.close()
    assert to_cnt == 0
    assert av.min_free_fte >= 0.99


# -----------------------------------------------------------------------------
# 4. Compound actions with TWO distinct effective_dates respect each date
# -----------------------------------------------------------------------------
def test_e2e_compound_distinct_effective_dates_respected_per_action(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env
    tid, _, rid, _ = _create_and_confirm_delivery(
        client, monkeypatch, customer="DualDates", start_date="2026-03-02", end_date="2026-04-30", headcount=2
    )
    conn = connect(db_file)
    rows = conn.execute(
        "SELECT a.id, p.full_name FROM allocations a JOIN people p ON p.id=a.person_id WHERE a.request_id=? ORDER BY a.slot_index",
        (rid,),
    ).fetchall()
    conn.close()

    _install_scripted_t2(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="replace_specialist",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="target_person_name", value=str(rows[0]["full_name"])),
                            ActionParam(key="effective_date", value="2026-03-25"),
                        ],
                    ),
                    LLMChangeAction(
                        action_type="replace_specialist",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="target_person_name", value=str(rows[1]["full_name"])),
                            ActionParam(key="effective_date", value="2026-04-10"),
                        ],
                    ),
                ],
            )
        ],
    )
    client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": "Replace person 1 Mar 25 and person 2 Apr 10", "reference_date": "2026-03-18"},
    ).raise_for_status()

    conn = connect(db_file)
    c1 = conn.execute("SELECT end_date, status FROM allocations WHERE id=?", (rows[0]["id"],)).fetchone()
    c2 = conn.execute("SELECT end_date, status FROM allocations WHERE id=?", (rows[1]["id"],)).fetchone()
    conn.close()
    assert c1["status"] == "completed" and c1["end_date"] == "2026-03-24"
    assert c2["status"] == "completed" and c2["end_date"] == "2026-04-09"


# -----------------------------------------------------------------------------
# 5. Chained cutover (shorten -> headcount_expansion) — zero stale released hijack!
# -----------------------------------------------------------------------------
def test_e2e_chained_cutover_shorten_then_headcount_expansion_no_stale_hijack(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = e2e_env
    tid, _, rid, _ = _create_and_confirm_delivery(
        client, monkeypatch, customer="ChainCut", start_date="2026-03-02", end_date="2026-04-30", headcount=1
    )

    _install_scripted_t2(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="shorten_end_date",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="new_end_date", value="2026-03-31"),
                        ],
                    )
                ],
            ),
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="change_headcount",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="new_headcount", value="2"),
                            ActionParam(key="effective_date", value="2026-03-16"),
                        ],
                    )
                ],
            ),
        ],
    )
    client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": "Shorten to March 31", "reference_date": "2026-03-10"},
    ).raise_for_status()
    client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": "Add 2nd engineer starting March 16", "reference_date": "2026-03-10"},
    ).raise_for_status()

    rc = client.get(f"/api/staffing/requests/{rid}/replacement-candidates").json()
    assert rc["slot_index"] == 2
    assert rc["reason"] == "headcount_expansion"
    assert rc["cutover_date"] == "2026-03-16"
    assert rc["end_date"] == "2026-03-31"


# -----------------------------------------------------------------------------
# 6. T2 change_fte R5 block keeps fte_per_slot clean + valid raise supersedes soft-holds
# -----------------------------------------------------------------------------
def test_e2e_t2_change_fte_r5_block_keeps_request_fte_and_valid_raise_supersedes_holds(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env
    tid_a, _, rid_a, alloc_a = _create_and_confirm_delivery(
        client, monkeypatch, customer="FteProjA", start_date="2026-03-09", end_date="2026-04-17", fte=0.5
    )
    conn = connect(db_file)
    sp_a = conn.execute("SELECT person_id FROM allocations WHERE id=?", (alloc_a[0],)).fetchone()["person_id"]
    # Book same specialist at 0.5 FTE on another confirmed project so raising ProjA to 1.0 FTE is R5-blocked!
    conn.execute(
        "INSERT INTO projects (id, customer_name, title, account_lead_name, commercial_stage) VALUES ('PRJ-BLK', 'BlockerCo', 'Block', 'Gabriel Moreau', 'active')"
    )
    conn.execute(
        "INSERT INTO staffing_requests (id, project_id, kind, commercial_scope, status, headcount_needed, fte_per_slot, start_date, end_date, region, work_mode) VALUES ('REQ-BLK', 'PRJ-BLK', 'delivery', 'customer_contract', 'confirmed', 1, 0.5, '2026-03-09', '2026-04-17', 'EMEA', 'remote_ok')"
    )
    conn.execute(
        "INSERT INTO allocations (id, request_id, slot_index, person_id, start_date, end_date, allocated_fte, status, staff_approval_status) VALUES ('ALLOC-BLK', 'REQ-BLK', 1, ?, '2026-03-09', '2026-04-17', 0.5, 'confirmed', 'approved')",
        (sp_a,),
    )
    conn.commit()
    conn.close()

    _install_scripted_t2(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="change_fte",
                        params=[
                            ActionParam(key="target_req_id", value=rid_a),
                            ActionParam(key="new_fte", value="1.0"),
                            ActionParam(key="effective_date", value="2026-03-16"),
                        ],
                    )
                ],
            )
        ],
    )
    res_blk = client.post(
        f"/api/intake/threads/{tid_a}/message",
        json={"message": "Raise to 100% FTE starting March 16", "reference_date": "2026-03-10"},
    ).json()
    assert "replan_options" not in res_blk["applied"]
    assert res_blk["applied"]["applied"] is False
    assert res_blk["applied"]["status"] == "blocked"
    assert res_blk["applied"]["action_results"] == [
        {"action_type": "change_fte", "status": "blocked", "reason": "capacity"}
    ]
    assert "applied" not in res_blk["bot_message"]["content"].lower()
    assert "BlockerCo" not in json.dumps(res_blk)
    assert "R5" in res_blk["bot_message"]["content"] or "capacity" in res_blk["bot_message"]["content"].lower()

    conn = connect(db_file)
    # Request fte_per_slot MUST stay 0.5 (NOT corrupted to 1.0!)
    assert float(conn.execute("SELECT fte_per_slot FROM staffing_requests WHERE id=?", (rid_a,)).fetchone()[0]) == 0.5
    # Now convert blocker to a competing PROPOSED soft-hold and retry raise -> MUST succeed & supersede soft-hold!
    conn.execute("UPDATE allocations SET status='proposed' WHERE id='ALLOC-BLK'")
    conn.execute("UPDATE staffing_requests SET status='proposed' WHERE id='REQ-BLK'")
    conn.commit()
    conn.close()

    _install_scripted_t2(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="change_fte",
                        params=[
                            ActionParam(key="target_req_id", value=rid_a),
                            ActionParam(key="new_fte", value="1.0"),
                            ActionParam(key="effective_date", value="2026-03-16"),
                        ],
                    )
                ],
            )
        ],
    )
    client.post(
        f"/api/intake/threads/{tid_a}/message",
        json={"message": "Raise to 100% FTE starting March 16", "reference_date": "2026-03-10"},
    ).raise_for_status()

    conn = connect(db_file)
    assert float(conn.execute("SELECT fte_per_slot FROM staffing_requests WHERE id=?", (rid_a,)).fetchone()[0]) == 1.0
    assert conn.execute("SELECT status FROM allocations WHERE id='ALLOC-BLK'").fetchone()[0] == "cancelled"
    conn.close()


# -----------------------------------------------------------------------------
# 7. Headcount drop naming Slot 1 specialist releases Slot 1 (not Slot 2!)
# -----------------------------------------------------------------------------
def test_e2e_t2_headcount_drop_respects_named_specialist(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env
    tid, _, rid, _ = _create_and_confirm_delivery(
        client, monkeypatch, customer="NamedDrop", start_date="2026-03-02", end_date="2026-04-30", headcount=2
    )
    conn = connect(db_file)
    s1, s2 = conn.execute(
        "SELECT a.id, a.person_id, p.full_name FROM allocations a JOIN people p ON p.id=a.person_id WHERE a.request_id=? ORDER BY a.slot_index",
        (rid,),
    ).fetchall()
    conn.close()

    _install_scripted_t2(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="change_headcount",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="new_headcount", value="1"),
                            ActionParam(key="target_person_name", value=str(s1["full_name"])),
                            ActionParam(key="effective_date", value="2026-03-20"),
                        ],
                    )
                ],
            )
        ],
    )
    response = client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": f"Drop {s1['full_name']} starting March 20, keep {s2['full_name']}", "reference_date": "2026-03-10"},
    )
    response.raise_for_status()
    assert response.json()["applied"]["preserved_allocation_ids"] == [s2["id"]]

    conn = connect(db_file)
    st1 = conn.execute("SELECT status, end_date FROM allocations WHERE id=?", (s1["id"],)).fetchone()
    st2 = conn.execute(
        "SELECT status, slot_index, start_date, end_date FROM allocations WHERE id=?", (s2["id"],)
    ).fetchone()
    req = conn.execute("SELECT status, headcount_needed FROM staffing_requests WHERE id=?", (rid,)).fetchone()
    cov = evaluate_request_coverage(conn, rid)
    april = get_unfilled_demand(conn, month="2026-04")
    conn.close()
    assert st1["status"] == "completed" and st1["end_date"] == "2026-03-19"
    assert st2["status"] == "confirmed" and st2["end_date"] == "2026-04-30"
    assert st2["slot_index"] == 2 and st2["start_date"] == "2026-03-02"
    assert req["headcount_needed"] == 1 and req["status"] == "confirmed"
    assert cov.fully_covered_slots == 1 and not cov.gaps and cov.prorated_open_fte == 0
    assert rid not in {row["request_id"] for row in april["open_requests"]}

    # A later expansion must open a new position, without reviving #1 or displacing #2.
    _install_scripted_t2(monkeypatch, [
        LLMChangeOfPlanExtraction(
            intent="change_of_plan",
            actions=[
                LLMChangeAction(
                    action_type="change_headcount",
                    params=[
                        ActionParam(key="target_req_id", value=rid),
                        ActionParam(key="new_headcount", value="2"),
                        ActionParam(key="effective_date", value="2026-04-01"),
                    ],
                )
            ],
        )
    ])
    client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": "Add a second engineer from April 1", "reference_date": "2026-03-25"},
    ).raise_for_status()
    conn = connect(db_file)
    try:
        gap = describe_partial_cutover(conn, rid)
        assert gap and gap["slot_index"] == 3 and gap["cutover_date"] == "2026-04-01"
        assert gap["reason"] == "headcount_expansion" and gap["remaining_gaps_count"] == 1
        assignment = {
            "request_id": rid,
            "person_id": s1["person_id"],
            "start_date": "2026-04-01",
            "end_date": "2026-04-30",
        }
        with pytest.raises(DomainValidationError, match="slot_index"):
            assign_slot_replacement(conn, slot_index=1, **assignment)
        result = assign_slot_replacement(conn, slot_index=3, **assignment)
        assert result["request_status"] == "confirmed"
        assert evaluate_request_coverage(conn, rid).fully_covered_slots == 2
    finally:
        conn.close()


# -----------------------------------------------------------------------------
# 8. Hard on-site city switch releases non-compliant confirmed specialist
# -----------------------------------------------------------------------------
def test_e2e_t2_hard_onsite_city_switch_releases_non_compliant_confirmed_specialist(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env
    tid, _, rid, allocs = _create_and_confirm_delivery(
        client, monkeypatch, customer="OnsiteFlip", start_date="2026-04-06", end_date="2026-05-15", region="EMEA", work_mode="remote_ok"
    )
    conn = connect(db_file)
    sp_city = conn.execute(
        "SELECT p.city FROM allocations a JOIN people p ON p.id=a.person_id WHERE a.id=?", (allocs[0],)
    ).fetchone()["city"]
    target_city = "Tokyo" if str(sp_city).lower() != "tokyo" else "Paris"
    target_reg = "APAC" if target_city == "Tokyo" else "EMEA"
    conn.close()

    _install_scripted_t2(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="change_work_mode_or_location",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="new_work_mode", value="hard_onsite"),
                            ActionParam(key="new_city", value=target_city),
                            ActionParam(key="new_region", value=target_reg),
                        ],
                    )
                ],
            )
        ],
    )
    client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": f"Must be hard on-site in {target_city}", "reference_date": "2026-03-10"},
    ).raise_for_status()

    conn = connect(db_file)
    req_st = conn.execute("SELECT status, work_mode, city FROM staffing_requests WHERE id=?", (rid,)).fetchone()
    alloc_st = conn.execute("SELECT status FROM allocations WHERE id=?", (allocs[0],)).fetchone()[0]
    conn.close()
    assert req_st["status"] == "ready"
    assert req_st["work_mode"] == "hard_onsite" and req_st["city"] == target_city
    assert alloc_st == "released"


# -----------------------------------------------------------------------------
# 9. toggle_exclusive_focus supersedes proposed workshops & flags confirmed ones
# -----------------------------------------------------------------------------
def test_e2e_t2_toggle_exclusive_focus_supersedes_proposed_workshops_and_flags_confirmed(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env
    tid, pid, rid, allocs = _create_and_confirm_delivery(
        client, monkeypatch, customer="WarRoomCo", start_date="2026-03-02", end_date="2026-04-30"
    )
    conn = connect(db_file)
    sp_id = conn.execute("SELECT person_id FROM allocations WHERE id=?", (allocs[0],)).fetchone()["person_id"]
    conn.execute("INSERT INTO projects (id, customer_name, title, account_lead_name, commercial_stage) VALUES ('PRJ-WS1', 'SideWS1', 'WS1', 'Gabriel Moreau', 'pipeline')")
    conn.execute("INSERT INTO staffing_requests (id, project_id, kind, commercial_scope, status, headcount_needed, fte_per_slot, adhoc_hours, start_date, end_date, region, work_mode) VALUES ('REQ-WS1', 'PRJ-WS1', 'workshop', 'pre_sales', 'proposed', 1, 0.0, 1.0, '2026-03-18', '2026-03-18', 'EMEA', 'remote_ok')")
    conn.execute("INSERT INTO allocations (id, request_id, slot_index, person_id, start_date, end_date, allocated_fte, adhoc_hours, status, staff_approval_status) VALUES ('ALLOC-WS1', 'REQ-WS1', 1, ?, '2026-03-18', '2026-03-18', 0.0, 1.0, 'proposed', 'pending')", (sp_id,))
    conn.execute("INSERT INTO projects (id, customer_name, title, account_lead_name, commercial_stage) VALUES ('PRJ-WS2', 'SideWS2', 'WS2', 'Gabriel Moreau', 'active')")
    conn.execute("INSERT INTO staffing_requests (id, project_id, kind, commercial_scope, status, headcount_needed, fte_per_slot, adhoc_hours, start_date, end_date, region, work_mode) VALUES ('REQ-WS2', 'PRJ-WS2', 'workshop', 'pre_sales', 'confirmed', 1, 0.0, 1.0, '2026-03-20', '2026-03-20', 'EMEA', 'remote_ok')")
    conn.execute("INSERT INTO allocations (id, request_id, slot_index, person_id, start_date, end_date, allocated_fte, adhoc_hours, status, staff_approval_status) VALUES ('ALLOC-WS2', 'REQ-WS2', 1, ?, '2026-03-20', '2026-03-20', 0.0, 1.0, 'confirmed', 'approved')", (sp_id,))
    conn.commit()
    conn.close()

    _install_scripted_t2(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="toggle_exclusive_focus",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="new_exclusive_focus", value="true"),
                            ActionParam(key="effective_date", value="2026-03-16"),
                        ],
                    )
                ],
            )
        ] * 2,
    )
    res = client.post(
        f"/api/staffing/projects/{pid}/apply-change",
        json={"message": "Enter war room exclusive focus March 16", "reference_date": "2026-03-10"},
    ).json()
    conflicts = res["applied"]["replan_options"][rid]["exclusive_focus_conflicts"]
    assert any(c["conflicting_allocation_id"] == "ALLOC-WS2" for c in conflicts)

    # Same confirmed conflict, seen through the Account Lead's channel. Check
    # both the immediate reply and the structured payload read on a later visit.
    al_response = client.post(
        f"/api/intake/threads/{tid}/message",
        json={"message": "Enter war room exclusive focus March 16", "reference_date": "2026-03-10"},
    )
    al_response.raise_for_status()
    body = al_response.json()
    assert body["applied"]["applied"] is True
    conn = connect(db_file)
    persisted = conn.execute(
        "SELECT content, structured_payload FROM thread_messages WHERE thread_id=? AND sender_role='assistant' ORDER BY rowid DESC LIMIT 1",
        (tid,),
    ).fetchone()
    assert json.loads(persisted["structured_payload"])["applied"] == body["applied"]
    for private_value in ("replan_options", "SideWS2", "REQ-WS2", "ALLOC-WS2"):
        assert private_value not in json.dumps(body)
        assert private_value not in persisted["content"] + persisted["structured_payload"]
    assert conn.execute("SELECT status FROM allocations WHERE id='ALLOC-WS1'").fetchone()[0] == "cancelled"
    assert conn.execute("SELECT exclusive_focus FROM projects WHERE id=?", (pid,)).fetchone()[0] == 1
    conn.close()


# -----------------------------------------------------------------------------
# 10. reschedule_workshop updates adhoc_hours + resets proposed approval
# -----------------------------------------------------------------------------
def test_e2e_t2_reschedule_workshop_updates_adhoc_hours_and_resets_proposed_approval(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="WsResched",
                requests=[
                    LLMExtractedRequest(
                        kind="workshop",
                        adhoc_hours=1.0,
                        workshop_datetime_iso="2026-03-10T10:00:00+01:00",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag"],
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "1h workshop", "reference_date": "2026-03-02"}).json()
    pid = r1["persisted"]["project_id"]
    rid = r1["persisted"]["request_ids"][0]
    plans = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
    prop = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": plans[0]}).json()
    aid = prop["allocation_ids"][0]
    client.post(f"/api/staffing/allocations/{aid}/staff-checkin", json={"decision": "approved"}).raise_for_status()

    _install_scripted_t2(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="reschedule_workshop",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="new_workshop_datetime_iso", value="2026-03-13T11:00:00+01:00"),
                            ActionParam(key="new_adhoc_hours", value="3.0"),
                        ],
                    )
                ],
            )
        ],
    )
    client.post(
        f"/api/staffing/projects/{pid}/apply-change",
        json={"message": "Move to Friday 13 at 11h and extend to 3h", "reference_date": "2026-03-04"},
    ).raise_for_status()

    conn = connect(db_file)
    req_r = conn.execute("SELECT start_date, adhoc_hours FROM staffing_requests WHERE id=?", (rid,)).fetchone()
    alloc_r = conn.execute("SELECT start_date, adhoc_hours, staff_approval_status FROM allocations WHERE id=?", (aid,)).fetchone()
    conn.close()
    assert req_r["start_date"] == "2026-03-13" and float(req_r["adhoc_hours"]) == 3.0
    assert alloc_r["start_date"] == "2026-03-13" and float(alloc_r["adhoc_hours"]) == 3.0
    assert alloc_r["staff_approval_status"] == "pending"


# -----------------------------------------------------------------------------
# 11. Retroactive shorten_end_date clamps BOTH request & alloc + rejects empty T2 actions
# -----------------------------------------------------------------------------
def test_e2e_retroactive_shorten_clamps_request_and_validates_empty_t2_actions(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env
    tid, _, rid, allocs = _create_and_confirm_delivery(
        client, monkeypatch, customer="RetroClamp", start_date="2026-03-02", end_date="2026-04-30"
    )
    _install_scripted_t2(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[LLMChangeAction(action_type="change_skills", params=[ActionParam(key="target_req_id", value=rid)])],
            ),
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[LLMChangeAction(action_type="change_contract_value", params=[ActionParam(key="new_contract_value_usd", value="-5000")])],
            ),
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="shorten_end_date",
                        params=[ActionParam(key="target_req_id", value=rid), ActionParam(key="new_end_date", value="2026-03-05")],
                    )
                ],
            ),
        ],
    )
    r_sk = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Update skills", "reference_date": "2026-03-20"}).json()
    assert r_sk["evaluated"]["overall_status"] == "needs_info" and r_sk["applied"] is None

    r_val = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Budget -5000", "reference_date": "2026-03-20"}).json()
    assert r_val["evaluated"]["overall_status"] == "needs_info" and r_val["applied"] is None

    r_sh = client.post(f"/api/intake/threads/{tid}/message", json={"message": "We stopped March 5", "reference_date": "2026-03-20"}).json()
    assert "past_effective_date_clamped_to_today" in r_sh["evaluated"]["warnings"]

    conn = connect(db_file)
    req_end = conn.execute("SELECT end_date FROM staffing_requests WHERE id=?", (rid,)).fetchone()[0]
    a_row = conn.execute("SELECT end_date, status FROM allocations WHERE id=?", (allocs[0],)).fetchone()
    conn.close()
    assert req_end == "2026-03-19"
    assert a_row["end_date"] == "2026-03-19" and a_row["status"] == "completed"


# -----------------------------------------------------------------------------
# 12. Multi-role mixed state (Delivery 1 confirmed + Delivery 2 needs_info) stays in T1b!
# -----------------------------------------------------------------------------
def test_e2e_mixed_multi_delivery_role1_confirmed_role2_needs_info_stays_in_t1b(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="MixedCo",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        start_date="2026-04-06",
                        end_date="2026-05-15",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag", "python"],
                    ),
                    LLMExtractedRequest(
                        kind="delivery",
                        primary_skill_slugs=["sql_analytics"],
                    ),
                ],
            ),
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[
                    PatchOperation(target_index=1, field="start_date", value="2026-04-06"),
                    PatchOperation(target_index=1, field="end_date", value="2026-05-15"),
                    PatchOperation(target_index=1, field="region", value="EMEA"),
                    PatchOperation(target_index=1, field="work_mode", value="remote_ok"),
                ],
            ),
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Role 1 ready + Role 2 incomplete"}).json()
    rid1, _rid2 = r1["persisted"]["request_ids"]

    # Confirm Role 1 while Role 2 is still needs_info!
    pl1 = client.get(f"/api/staffing/requests/{rid1}/plans").json()["plans"][0]
    p1 = client.post(f"/api/staffing/requests/{rid1}/propose", json={"plan": pl1}).json()
    client.post(f"/api/staffing/allocations/{p1['allocation_ids'][0]}/staff-checkin", json={"decision": "approved"}).raise_for_status()
    client.post(f"/api/staffing/plans/{p1['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()

    # Now reply to complete Role 2 -> MUST stay in T1b (not hijacked by T2!)
    r2 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Role 2 is Apr 6 to May 15 EMEA remote"}).json()
    assert r2["route"] == "t1b_intake_patch"
    rid1_after, rid2_after = r2["persisted"]["request_ids"]
    assert rid1_after == rid1

    conn = connect(db_file)
    st1 = conn.execute("SELECT status FROM staffing_requests WHERE id=?", (rid1_after,)).fetchone()[0]
    st2 = conn.execute("SELECT status FROM staffing_requests WHERE id=?", (rid2_after,)).fetchone()[0]
    conn.close()
    assert st1 == "confirmed"
    assert st2 == "ready"


# -----------------------------------------------------------------------------
# 13. Manual PATCH hardening + T1b add_language alias fix
# -----------------------------------------------------------------------------
def test_e2e_patch_hardening_and_language_aliases(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="PatchHard",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        start_date="2026-04-06",
                        end_date="2026-05-15",
                        region="EMEA",
                        city="Paris",
                        work_mode="hard_onsite",
                        matched_job_slugs=["fde"],
                    )
                ],
            ),
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[PatchOperation(target_index=0, field="add_language", value="german:fluent")],
            ),
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "1 FDE Paris onsite"}).json()
    rid = r1["persisted"]["request_ids"][0]

    # (a) PATCH skills clears expanded_from_jobs so next T1b turn does NOT resurrect FDE skills!
    client.patch(f"/api/staffing/requests/{rid}", json={"primary_skill_slugs": ["computer_vision"]}).raise_for_status()
    r2 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Must speak fluent German"})
    r2.raise_for_status()
    rid = r2.json()["persisted"]["request_ids"][0]

    conn = connect(db_file)
    sks = {
        str(r[0])
        for r in conn.execute(
            "SELECT s.slug FROM request_skills rs JOIN skills s ON s.id=rs.skill_id WHERE rs.request_id=?", (rid,)
        ).fetchall()
    }
    langs = {
        str(r[0]) for r in conn.execute("SELECT language_code FROM request_languages WHERE request_id=?", (rid,)).fetchall()
    }
    conn.close()
    assert sks == {"computer_vision"}
    assert "de" in langs

    # (b) PATCH region EMEA -> NA clears stale Paris city and flips hard_onsite -> needs_info!
    p_reg = client.patch(f"/api/staffing/requests/{rid}", json={"region": "NA"})
    p_reg.raise_for_status()
    assert p_reg.json()["status"] == "needs_info"
    conn = connect(db_file)
    assert conn.execute("SELECT city FROM staffing_requests WHERE id=?", (rid,)).fetchone()[0] is None
    conn.close()

    # (c) PATCH invalid language code returns 400 (not 500 FK crash!)
    bad_lg = client.patch(
        f"/api/staffing/requests/{rid}",
        json={"required_languages": [{"language_code": "zz", "min_level": "fluent"}]},
    )
    assert bad_lg.status_code == 400

    # (d) PATCH workshop start_date moves date instead of snapping back + hard_onsite enforces 0.5 FTE floor
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="WsPatch",
                requests=[
                    LLMExtractedRequest(
                        kind="workshop",
                        adhoc_hours=2.0,
                        workshop_datetime_iso="2026-03-05T14:00:00+01:00",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag"],
                    )
                ],
            )
        ],
    )
    tid_w = client.post("/api/intake/threads", json={}).json()["thread_id"]
    rw = client.post(f"/api/intake/threads/{tid_w}/message", json={"message": "2h workshop March 5"}).json()
    rid_w = rw["persisted"]["request_ids"][0]
    pw = client.patch(
        f"/api/staffing/requests/{rid_w}",
        json={"start_date": "2026-03-12", "end_date": "2026-03-12", "work_mode": "hard_onsite", "city": "Paris"},
    )
    pw.raise_for_status()
    conn = connect(db_file)
    rw_row = conn.execute("SELECT start_date, fte_per_slot FROM staffing_requests WHERE id=?", (rid_w,)).fetchone()
    conn.close()
    assert rw_row["start_date"] == "2026-03-12"
    assert float(rw_row["fte_per_slot"]) == 0.5


# -----------------------------------------------------------------------------
# 14. Variant 1E handover brief + brief dedup + R8 partial Plan B1 relay unfilled demand
# -----------------------------------------------------------------------------
def test_e2e_variant_1e_handover_brief_dedup_and_r8_partial_relay_unfilled(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_file = e2e_env
    _, pid, rid, _allocs = _create_and_confirm_delivery(
        client, monkeypatch, customer="HandoverCo", start_date="2026-03-02", end_date="2026-04-30", headcount=2, contract_value=400000.0
    )
    handovers: list[dict[str, Any]] = []

    class _StubBriefAgent(BriefAgent):
        def __init__(self) -> None:
            pass

        def run(self, *, brief_type: Any, context: dict[str, Any], output_language: Any = "en", **kwargs: Any) -> BriefRunTrace:
            if brief_type == "staff_handover":
                handovers.append(context)
            body = f"Brief {brief_type} for {context.get('customer_name')} ({context.get('outgoing_person', '')}->{context.get('incoming_person', '')})"
            return BriefRunTrace(
                model="stub",
                prompt_version="v1",
                schema_valid=True,
                raw_output=None,
                evaluated=EvaluatedBriefResult(
                    brief_type=brief_type,
                    output_language=output_language,
                    status="generated",
                    subject="Subj",
                    body=body,
                ),
                input_prompt="",
                raw_llm_json="{}",
                latency_ms=1.0,
                prompt_tokens=10,
                completion_tokens=10,
                cost_usd=0.0,
            )

    stub = _StubBriefAgent()
    generate_and_persist_project_briefs(pid, output_language="fr", agent=stub)

    # Trigger Variant 1E mid-flight unavailability on Slot 2 -> assign replacement -> regenerate briefs!
    conn = connect(db_file)
    slot2 = conn.execute("SELECT person_id FROM allocations WHERE request_id=? AND slot_index=2", (rid,)).fetchone()
    conn.close()
    reported = client.post(
        f"/api/talent/people/{slot2['person_id']}/unavailability",
        json={"project_id": pid, "effective_date": "2026-04-06", "reason": "pto", "reference_date": "2026-03-20"},
    )
    reported.raise_for_status()
    assert reported.json()["applied"]["applied"]
    assert "replan_options" not in reported.json()["applied"]

    # Check R8 Unfilled Demand sees exact prorated open FTE on partial request (Apr 6-30 = 19/22 = 0.86 FTE; nominal = 1.0)!
    dash_partial = client.get("/api/analytics/dashboard?month=2026-04").json()
    assert any(
        req["request_id"] == rid
        and 0.84 <= req["open_fte"] <= 0.88
        and req["nominal_open_fte"] == 1.0
        for req in dash_partial["unfilled_demand"]["open_requests"]
    )

    rc = client.get(f"/api/staffing/requests/{rid}/replacement-candidates").json()
    client.post(
        "/api/staffing/assign-replacement",
        json={
            "request_id": rid,
            "slot_index": rc["slot_index"],
            "person_id": rc["candidates"][0]["person_id"],
            "start_date": rc["cutover_date"],
            "end_date": rc["end_date"],
            "allocated_fte": rc["allocated_fte"],
        },
    ).raise_for_status()

    gen2 = generate_and_persist_project_briefs(pid, output_language="fr", agent=stub)
    roles_created = [b["recipient_role"] for b in gen2["briefs"]]
    assert "staff_handover" in roles_created
    handover, = handovers
    assert handover["outgoing_dates"] == "2026-03-02 to 2026-04-05"
    assert handover["incoming_dates"] == "2026-04-06 to 2026-04-30"
    assert handover["overlap_window"].startswith("Cutover on 2026-04-06")
    assert handover["incoming_person"] == rc["candidates"][0]["full_name"]

    conn = connect(db_file)
    # Stale client_external was replaced (deduped -> exactly 1!)
    client_brief_cnt = conn.execute(
        "SELECT COUNT(*) FROM briefs WHERE project_id=? AND recipient_role='client_external'", (pid,)
    ).fetchone()[0]
    conn.close()
    assert client_brief_cnt == 1


# -----------------------------------------------------------------------------
# 15. Sequential multi-slot partial accept/decline, post-promotion retraction & R8 contract resync
# -----------------------------------------------------------------------------
def test_e2e_sequential_multislot_retraction_and_r8_contract_resync(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _db_file = e2e_env
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="SeqRetract",
                contract_value_usd=240000.0,
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=2,
                        fte_per_slot=1.0,
                        start_date="2026-04-01",
                        end_date="2026-05-31",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag", "python"],
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "2 Applied AI Apr-May $240k"}).json()
    pid = r1["persisted"]["project_id"]
    rid = r1["persisted"]["request_ids"][0]

    pl1 = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"][0]
    p1 = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": pl1}).json()
    a1, a2 = p1["allocation_ids"]

    # Both accept -> promoted to sent_to_al + AL ping
    c1 = client.post(f"/api/staffing/allocations/{a1}/staff-checkin", json={"decision": "approved"}).json()
    assert c1["promoted_to_al"] is False
    c2 = client.post(f"/api/staffing/allocations/{a2}/staff-checkin", json={"decision": "approved"}).json()
    assert c2["promoted_to_al"] is True

    # Slot 1 now declines BEFORE AL decides -> superseded + retraction posted to AL thread!
    client.post(
        f"/api/staffing/allocations/{a1}/staff-checkin",
        json={"decision": "declined_with_constraint", "feedback": "Last minute conflict"},
    ).raise_for_status()
    th_after_retract = client.get(f"/api/intake/threads/{tid}").json()
    assert any("a été retiré" in m["content"] for m in th_after_retract["messages"])

    # Confirm replacement plan and check R8 monthly contract value resync on T2 extend_end_date (2m -> 6m)
    pl2 = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"][0]
    p2 = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": pl2}).json()
    for aid in p2["allocation_ids"]:
        client.post(f"/api/staffing/allocations/{aid}/staff-checkin", json={"decision": "approved"}).raise_for_status()
    client.post(f"/api/staffing/plans/{p2['plan_id']}/al-decision", json={"decision": "approved"}).raise_for_status()

    kpi_2m = client.get("/api/analytics/dashboard?month=2026-04").json()["staffing_kpis"]["monthly_prorated_contract_value_usd"]

    _install_scripted_t2(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="extend_end_date",
                        params=[ActionParam(key="target_req_id", value=rid), ActionParam(key="new_end_date", value="2026-09-30")],
                    )
                ],
            )
        ],
    )
    client.post(
        f"/api/staffing/projects/{pid}/apply-change",
        json={"message": "Extend to Sept 30", "reference_date": "2026-04-10"},
    ).raise_for_status()
    kpi_6m = client.get("/api/analytics/dashboard?month=2026-04").json()["staffing_kpis"]["monthly_prorated_contract_value_usd"]
    # Extending 2-month $240k contract to 6 months reduces monthly prorated revenue by ~$80k/mo!
    assert kpi_2m - kpi_6m >= 60000.0


# -----------------------------------------------------------------------------
# 16. R9 Confidentiality & Layer-3 External Brief DLP + Slack DM Isolation
# -----------------------------------------------------------------------------
def test_r9_queue_redaction_dlp_scanner_and_slack_dm_isolation(
    e2e_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.domains.briefs.sanitizer import scan_external_brief_for_leaks
    from backend.domains.slack.bridge import SlackEventBridge
    from backend.domains.slack.transport import RecordingDryRunTransport

    client, _db_file = e2e_env

    # 1. Create request, propose plan, specialist declines with sensitive feedback, then propose another
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="R9VaultCo",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=1,
                        fte_per_slot=1.0,
                        start_date="2026-04-06",
                        end_date="2026-05-15",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag"],
                    )
                ],
            )
        ],
    )
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    r1 = client.post(f"/api/intake/threads/{tid}/message", json={"message": "1 Applied AI RAG Apr-May"}).json()
    rid = r1["persisted"]["request_ids"][0]
    plans = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
    p1 = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": plans[0]}).json()
    a1 = p1["allocation_ids"][0]
    client.post(
        f"/api/staffing/allocations/{a1}/staff-checkin",
        json={"decision": "declined_with_constraint", "feedback": "Medical sick leave + competing project OmegaBank"},
    ).raise_for_status()

    # SM view (include_internal_briefs=true) sees declined feedback for re-matching
    sm_projects = client.get("/api/staffing/queue?include_internal_briefs=true").json()["projects"]
    sm_item = next(req for p in sm_projects for req in p["requests"] if req["id"] == rid)
    assert len(sm_item["declined_allocations"]) == 1
    assert "Medical sick leave" in str(sm_item["declined_allocations"][0]["staff_feedback"])

    # Propose a 2nd plan (draft awaiting specialist check-in) and verify AL queue hides BOTH
    # the draft plan AND its proposed allocations, while force_staff_approval=False blocks confirmation!
    plans2 = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
    p2 = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": plans2[0]}).json()
    assert client.post(f"/api/staffing/plans/{p2['plan_id']}/confirm", json={"force_staff_approval": False}).status_code == 409

    # AL / external-safe view (include_internal_briefs=false) MUST strip ALL internal R9 fields & draft candidates!
    al_projects = client.get("/api/staffing/queue?include_internal_briefs=false").json()["projects"]
    al_item = next(req for p in al_projects for req in p["requests"] if req["id"] == rid)
    assert al_item["declined_allocations"] == []
    assert al_item["latest_rejected_plan"] is None
    assert al_item["collision_superseded_notice"] is None
    assert al_item["plans"] == []
    assert al_item["allocations"] == []

    # After specialist accepts -> promoted to sent_to_al -> AL now sees the plan (with rationale_md redacted) & allocation!
    client.post(f"/api/staffing/allocations/{p2['allocation_ids'][0]}/staff-checkin", json={"decision": "approved"}).raise_for_status()
    al_projects_ready = client.get("/api/staffing/queue?include_internal_briefs=false").json()["projects"]
    al_item_ready = next(req for p in al_projects_ready for req in p["requests"] if req["id"] == rid)
    assert len(al_item_ready["plans"]) == 1
    assert al_item_ready["plans"][0]["al_approval_status"] == "sent_to_al"
    assert al_item_ready["plans"][0]["rationale_md"] == ""
    assert len(al_item_ready["allocations"]) == 1
    assert al_item_ready["allocations"][0]["staff_feedback"] is None

    # 2. Layer-3 deterministic DLP scanner catches 3-letter clients (EDF/BNP), rates/margins, bare "medical", & real XML tags
    from backend.domains.briefs.sanitizer import scan_brief_for_leaks

    leaks = scan_external_brief_for_leaks(
        "The team ($950/day, 68% margin) had no medical details shared from <cloisonned_context> and EDF / BNP.",
        other_customer_names=["EDF", "BNP", "OmegaBank"],
    )
    assert any("dlp_daily_rate_or_margin" in x for x in leaks)
    assert any("dlp_medical" in x for x in leaks)
    assert any("dlp_prompt_tag" in x for x in leaks)
    assert any("dlp_competing_customer_leak:EDF" in x for x in leaks)
    assert any("dlp_competing_customer_leak:BNP" in x for x in leaks)
    assert any("dlp_medical" in x for x in scan_brief_for_leaks("Note: No medical details shared.", brief_type="staff_handover"))
    assert scan_external_brief_for_leaks("Bonjour, votre équipe Applied AI démarre le 6 avril.", other_customer_names=["EDF", "BNP"]) == []

    # 3. get_thread_messages(limit=5) returns the LATEST 5 messages (not the oldest 5!)
    from backend.core.threads_repository import get_thread_messages, post_thread_message

    conn = connect(_db_file)
    for idx in range(12):
        post_thread_message(conn, thread_id=tid, sender_role="account_lead", sender_name="AL", content=f"msg-{idx}")
    conn.commit()
    tail5 = [m["content"] for m in get_thread_messages(conn, tid, limit=5)]
    conn.close()
    assert tail5 == ["msg-7", "msg-8", "msg-9", "msg-10", "msg-11"]

    # 4. SlackEventBridge._resolve_specialist_destination NEVER falls back to #staffing-requests in live mode
    class _FakeLiveTx(RecordingDryRunTransport):
        mode = "live_socket_mode"

    monkeypatch.setenv("SLACK_DEMO_MIRROR_CHANNEL", "")
    monkeypatch.setenv("SLACK_REQUESTS_CHANNEL", "C-AL-PUBLIC")
    get_settings.cache_clear()
    bridge = SlackEventBridge(transport_provider=lambda: _FakeLiveTx())
    dest_ch, _ = bridge._resolve_specialist_destination(
        person_slack_id=None,
        person_name="Alice Martin",
        project_id="PRJ-1",
        tx=_FakeLiveTx(),
    )
    assert dest_ch is None
    get_settings.cache_clear()

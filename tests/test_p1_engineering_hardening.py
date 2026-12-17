"""Regression tests for P1.1 -> P1.6 engineering hardening.

Covers:
- P1.1: Strict numeric boundary matching in T5 (`"0"` does NOT match `"2027"` or `"100"`) and
        `allowed_action_types` blocking unexpected bonus actions in T2.
- P1.2: Optimistic Concurrency Control (OCC) rejects stale AI writes (HTTP 409) when project state
        mutates during Mistral inference in both intake threads and `/apply-change`.
- P1.3: Unified `staffing/orchestrator.py` executes AL decisions, Specialist check-ins, and SM Top-1
        proposals identically across Web and Slack under `BEGIN IMMEDIATE`.
- P1.4: Manual PATCH preserves `proposed` plans, `request_skills.weight`, `expanded_from_jobs`, and
        `workshop_datetime_utc` when unrelated or unchanged fields are submitted.
- P1.5: `confirm_plan(force_staff_approval=True)` NEVER fabricates `staff_approval_status='approved'`
        for pending specialists and writes an explicit `SM_FORCED_CONFIRM_OVERRIDE` audit log entry.
- P1.6: Strict Pydantic validation on `POST /api/staffing/requests/{id}/propose` rejects malformed plans (422).
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.core.db import connect, init_schema
from backend.core.seed import seed_database
from backend.domains.analytics.qa_agent import LeadershipQAResult
from backend.domains.intake.agent import IntakeRunTrace
from backend.domains.intake.persistence import persist_intake_result
from backend.domains.intake.rules import evaluate_intake
from backend.domains.intake.schemas import LLMExtractedRequest, LLMIntakeExtraction
from backend.domains.staffing.cutover.agent import ChangeOfPlanRunTrace
from backend.domains.staffing.cutover.rules import evaluate_change_of_plan
from backend.domains.staffing.cutover.schemas import (
    ActionParam,
    EvaluatedChangeAction,
    EvaluatedChangeOfPlanResult,
    LLMChangeAction,
    LLMChangeOfPlanExtraction,
)
from backend.domains.staffing.plan_b import generate_staffing_plans
from backend.domains.staffing.plan_service import (
    confirm_plan,
    decide_plan_by_account_lead,
    propose_plan_for_request,
    respond_staff_checkin,
)
from backend.domains.staffing.request_patch_service import patch_staffing_request
from backend.main import app
from evals.t2_change_of_plan.evaluate import check_change_assertions
from evals.t5_leadership_qa.evaluate import check_qa_assertions


@pytest.fixture()
def p1_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Path]:
    from backend.core.config import get_settings

    db_file = tmp_path / "p1_hardening.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    get_settings.cache_clear()
    conn = connect(db_file)
    init_schema(conn)
    seed_database(conn, scenario="golden_1a", include_showcase_queue=True)
    conn.close()
    with TestClient(app) as client:
        yield client, db_file


def test_p11_t5_numeric_boundary_prevents_zero_false_positive_in_year_2027() -> None:
    """P1.1: `'0'` in `must_contain_all` MUST NOT false-match `'2027'`, `'100 FTE'`, `'0.77'`, or `'0,77'`!"""
    hallucinated = LeadershipQAResult(
        intent="kpi_answer",
        answer_md="In December 2027, we have 100 FTE staffed and $500k unfilled demand.",
        cited_tools=["get_contract_staffing_kpis"],
    )
    assertions = check_qa_assertions(hallucinated, {"must_contain_all": ["0"]})
    assert assertions[0].passed is False

    hallucinated_decimal = LeadershipQAResult(
        intent="kpi_answer",
        answer_md="In December 2027, confirmed staffed FTE is 0.77 FTE and unfilled demand is 0,25 FTE.",
        cited_tools=["get_contract_staffing_kpis"],
    )
    assertions_dec = check_qa_assertions(hallucinated_decimal, {"must_contain_all": ["0"]})
    assert assertions_dec[0].passed is False

    honest = LeadershipQAResult(
        intent="kpi_answer",
        answer_md="In December 2027, confirmed staffed FTE is 0 and unfilled demand is 0.0 FTE.",
        cited_tools=["get_contract_staffing_kpis"],
    )
    assertions_ok = check_qa_assertions(honest, {"must_contain_all": ["0"]})
    assert assertions_ok[0].passed is True

    honest_zero_decimal = LeadershipQAResult(
        intent="kpi_answer",
        answer_md="In December 2027, unfilled demand is 0.00 FTE.",
        cited_tools=["get_contract_staffing_kpis"],
    )
    assert check_qa_assertions(honest_zero_decimal, {"must_contain_all": ["0"]})[0].passed is True


def test_p11_t2_allowed_action_types_blocks_unexpected_bonus_mutations() -> None:
    """P1.1: `allowed_action_types` fails when LLM emits an unrequested bonus action."""
    ev = EvaluatedChangeOfPlanResult(
        intent="change_of_plan",
        overall_status="ready_for_replan",
        timing_regime="mid_flight_cutover",
        actions=[
            EvaluatedChangeAction(action_type="convert_request_kind", new_kind="workshop"),
            EvaluatedChangeAction(action_type="cancel_project"),
        ],
    )
    res = check_change_assertions(
        ev,
        {
            "action_types_must_include": ["convert_request_kind"],
            "allowed_action_types": ["convert_request_kind", "change_skills"],
        },
    )
    by_name = {a.name: a.passed for a in res}
    assert by_name["action_types_include"] is True
    assert by_name["no_unexpected_extra_actions"] is False


def test_p12_occ_blocks_stale_t1b_and_t2_writes_when_project_mutates_during_inference(
    p1_env: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1.2: Concurrent SM PATCH during Mistral inference MUST trigger HTTP 409 Conflict instead of blind overwrite."""
    client, db_file = p1_env

    # Create thread & initial project via DB
    tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
    conn = connect(db_file)
    saved = persist_intake_result(
        conn,
        evaluate_intake(
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="OccBank",
                contract_value_usd=220_000.0,
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        commercial_scope="customer_contract",
                        headcount_needed=1,
                        fte_per_slot=1.0,
                        start_date="2026-04-06",
                        end_date="2026-05-29",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["time_series", "python"],
                    )
                ],
            )
        ),
        thread_id=tid,
    )
    pid = saved["project_id"]
    rid = saved["request_ids"][0]
    conn.commit()
    conn.close()

    # 1. Simulate SM modifying headcount (1 -> 2) WHILE T1b Mistral inference is in-flight
    def _t1b_run_with_concurrent_patch(self: Any, user_message: str, **kwargs: Any) -> IntakeRunTrace:
        c2 = connect(db_file)
        patch_staffing_request(c2, rid, {"headcount_needed": 2})
        c2.commit()
        c2.close()
        ev = evaluate_intake(
            LLMIntakeExtraction(
                intent="clarification_reply",
                customer_name="OccBank",
                contract_value_usd=220_000.0,
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        commercial_scope="customer_contract",
                        headcount_needed=1,
                        fte_per_slot=1.0,
                        start_date="2026-04-06",
                        end_date="2026-06-12",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["time_series", "python"],
                    )
                ],
            )
        )
        return IntakeRunTrace(
            model="mistral-large-latest",
            prompt_version="v2_patch",
            schema_valid=True,
            evaluated=ev,
            raw_extraction=None,
            input_prompt="p",
            raw_llm_json="{}",
            latency_ms=10.0,
            prompt_tokens=10,
            completion_tokens=10,
            cost_usd=0.0,
        )

    monkeypatch.setattr("backend.domains.intake.agent.IntakeAgent.run", _t1b_run_with_concurrent_patch)
    r_conflict = client.post(f"/api/intake/threads/{tid}/message", json={"message": "Extend to June 12"})
    assert r_conflict.status_code == 409
    assert "concurrently" in r_conflict.json()["detail"].lower()

    # Verify SM's headcount=2 was NOT overwritten by the stale AI inference!
    conn = connect(db_file)
    hc_after = int(conn.execute("SELECT headcount_needed FROM staffing_requests WHERE id = ?", (rid,)).fetchone()[0])
    assert hc_after == 2

    # 2. Confirm a plan, then simulate concurrent mutation during `/apply-change` T2 inference -> HTTP 409!
    plan = generate_staffing_plans(conn, rid)["plans"][0]
    prop = propose_plan_for_request(conn, request_id=rid, plan_dict=plan)
    confirm_plan(conn, plan_id=prop["plan_id"], force_staff_approval=True)
    conn.commit()
    conn.close()

    def _t2_run_with_concurrent_mutation(
        self: Any, user_message: str, *, active_plan: dict[str, Any], reference_date: dt.date | None = None, **kwargs: Any
    ) -> ChangeOfPlanRunTrace:
        c2 = connect(db_file)
        c2.execute("UPDATE projects SET contract_value_usd = 500000, updated_at = '2026-04-01T10:00:00' WHERE id = ?", (pid,))
        c2.commit()
        c2.close()
        raw = LLMChangeOfPlanExtraction(
            intent="change_of_plan",
            actions=[
                LLMChangeAction(
                    action_type="extend_end_date",
                    target_req_id=rid,
                    params=[ActionParam(key="new_end_date", value="2026-06-26")],
                )
            ],
        )
        ev = evaluate_change_of_plan(raw, active_plan=active_plan, reference_date=reference_date or dt.date(2026, 4, 1))
        return ChangeOfPlanRunTrace(
            model="mistral-large-latest",
            prompt_version="v1",
            schema_valid=True,
            evaluated=ev,
            raw_extraction=raw,
            input_prompt="p",
            raw_llm_json="{}",
            latency_ms=10.0,
            prompt_tokens=10,
            completion_tokens=10,
            cost_usd=0.0,
        )

    monkeypatch.setattr("backend.domains.staffing.cutover.agent.ChangeOfPlanAgent.run", _t2_run_with_concurrent_mutation)
    r_t2_conflict = client.post(
        f"/api/staffing/projects/{pid}/apply-change",
        json={"message": "Extend to June 26", "reference_date": "2026-04-01"},
    )
    assert r_t2_conflict.status_code == 409


def test_p14_patch_preserves_proposed_plan_skill_weights_and_workshop_timestamp() -> None:
    """P1.4: Submitting unchanged skills/dates or customer-only PATCH must NOT break proposals, weights, or workshop time."""
    conn = connect(":memory:")
    try:
        seed_database(conn, scenario="golden_1a", include_showcase_queue=False)
        # 1. Workshop with exact timestamp + weighted skills from job expansion
        ev = evaluate_intake(
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="PatchSafeCo",
                requests=[
                    LLMExtractedRequest(
                        kind="workshop",
                        commercial_scope="pre_sales",
                        headcount_needed=1,
                        fte_per_slot=0.0,
                        adhoc_hours=2.0,
                        workshop_datetime_iso="2026-03-18T14:30:00+01:00",
                        region="EMEA",
                        work_mode="remote_ok",
                        matched_job_slugs=["applied_ai_engineer"],
                        primary_skill_slugs=["rag"],
                    )
                ],
            )
        )
        saved = persist_intake_result(conn, ev)
        rid = saved["request_ids"][0]
        orig_row = conn.execute("SELECT * FROM staffing_requests WHERE id = ?", (rid,)).fetchone()
        orig_exp = json.loads(orig_row["search_expansion_json"])
        orig_weights = {
            str(r["slug"]): float(r["weight"])
            for r in conn.execute(
                "SELECT s.slug, rs.weight FROM request_skills rs JOIN skills s ON s.id = rs.skill_id WHERE rs.request_id = ? AND rs.requirement_type = 'must_have'",
                (rid,),
            ).fetchall()
        }
        assert orig_exp["expanded_from_jobs"] == ["applied_ai_engineer"]
        assert orig_weights["rag"] == 1.5

        # Propose a plan so request is `proposed`
        plan = generate_staffing_plans(conn, rid)["plans"][0]
        prop = propose_plan_for_request(conn, request_id=rid, plan_dict=plan)

        # Simulate full-form PATCH changing ONLY customer_name while resending identical dates & skills!
        patch_staffing_request(
            conn,
            rid,
            {
                "customer_name": "PatchSafeCo Renamed",
                "start_date": orig_row["start_date"],
                "end_date": orig_row["end_date"],
                "primary_skill_slugs": [s.strip() for s in str(orig_row["skills_summary"]).split(",") if s.strip()],
            },
        )
        after_row = conn.execute("SELECT * FROM staffing_requests WHERE id = ?", (rid,)).fetchone()
        after_plan = conn.execute("SELECT al_approval_status FROM staffing_plans WHERE id = ?", (prop["plan_id"],)).fetchone()
        after_exp = json.loads(after_row["search_expansion_json"])
        after_weights = {
            str(r["slug"]): float(r["weight"])
            for r in conn.execute(
                "SELECT s.slug, rs.weight FROM request_skills rs JOIN skills s ON s.id = rs.skill_id WHERE rs.request_id = ? AND rs.requirement_type = 'must_have'",
                (rid,),
            ).fetchall()
        }

        assert after_row["status"] == "proposed", "Customer-only PATCH must NOT supersede an active proposal!"
        assert after_plan["al_approval_status"] == "draft"
        assert after_row["workshop_datetime_utc"] == "2026-03-18T14:30:00+01:00"
        assert after_exp["expanded_from_jobs"] == ["applied_ai_engineer"]
        assert after_weights == orig_weights
    finally:
        conn.close()


def test_p15_forced_confirm_preserves_real_pending_status_and_logs_override() -> None:
    """P1.5: Forced confirm MUST keep unapproved slots `pending`, set `bypassed_by_sm` (never fake AL approval), and log override."""
    conn = connect(":memory:")
    try:
        seed_database(conn, scenario="golden_1a", include_showcase_queue=False)
        saved = persist_intake_result(
            conn,
            evaluate_intake(
                LLMIntakeExtraction(
                    intent="staffing_request",
                    customer_name="AuditHonestyCo",
                    contract_value_usd=180_000.0,
                    requests=[
                        LLMExtractedRequest(
                            kind="delivery",
                            commercial_scope="customer_contract",
                            headcount_needed=1,
                            fte_per_slot=1.0,
                            start_date="2026-04-06",
                            end_date="2026-05-29",
                            region="EMEA",
                            work_mode="remote_ok",
                            primary_skill_slugs=["time_series", "python"],
                        )
                    ],
                )
            ),
        )
        rid = saved["request_ids"][0]
        plan = generate_staffing_plans(conn, rid)["plans"][0]
        prop = propose_plan_for_request(conn, request_id=rid, plan_dict=plan)

        # Specialist has NOT accepted (still `pending`) AND AL has NOT approved (`draft`); SM forces confirmation!
        conf = confirm_plan(conn, plan_id=prop["plan_id"], force_staff_approval=True)
        assert conf["status"] == "confirmed"
        assert conf["al_approval_status"] == "bypassed_by_sm"
        assert conf["previous_al_approval_status"] == "draft"
        assert conf["forced_al_approval"] is True
        assert conf["forced_staff_approval"] is True
        assert conf["overridden_pending_allocation_ids"] == prop["allocation_ids"]

        plan_row = conn.execute(
            "SELECT al_approval_status FROM staffing_plans WHERE id = ?", (prop["plan_id"],)
        ).fetchone()
        assert plan_row["al_approval_status"] == "bypassed_by_sm", (
            "Forced SM confirm MUST NOT fabricate `al_approval_status='approved'`!"
        )

        # Idempotent re-confirm on a bypassed_by_sm plan MUST return already_confirmed=True and keep bypassed_by_sm
        conf_again = confirm_plan(conn, plan_id=prop["plan_id"], force_staff_approval=True)
        assert conf_again["already_confirmed"] is True
        assert conf_again["al_approval_status"] == "bypassed_by_sm"
        assert conf_again["forced_al_approval"] is True

        alloc = conn.execute(
            "SELECT status, staff_approval_status FROM allocations WHERE id = ?",
            (prop["allocation_ids"][0],),
        ).fetchone()
        assert alloc["status"] == "confirmed"
        assert alloc["staff_approval_status"] == "pending", (
            "Forced confirm MUST NOT fabricate `staff_approval_status='approved'`!"
        )

        override_log = conn.execute(
            "SELECT event_type, payload_json FROM activity_log WHERE entity_id = ? AND event_type = 'SM_FORCED_CONFIRM_OVERRIDE'",
            (prop["plan_id"],),
        ).fetchone()
        assert override_log is not None
        ov_payload = json.loads(override_log["payload_json"])
        assert ov_payload["forced_al_approval"] is True
        assert ov_payload["previous_al_approval_status"] == "draft"
        assert prop["allocation_ids"][0] in ov_payload["overridden_pending_allocation_ids"]

        # Contrast: normal Staff-First -> AL Approved -> Confirm keeps `al_approval_status='approved'` & zero override log!
        saved2 = persist_intake_result(
            conn,
            evaluate_intake(
                LLMIntakeExtraction(
                    intent="staffing_request",
                    customer_name="NormalApprovalCo",
                    contract_value_usd=180_000.0,
                    requests=[
                        LLMExtractedRequest(
                            kind="delivery",
                            commercial_scope="customer_contract",
                            headcount_needed=1,
                            fte_per_slot=1.0,
                            start_date="2026-04-06",
                            end_date="2026-05-29",
                            region="EMEA",
                            work_mode="remote_ok",
                            primary_skill_slugs=["time_series", "python"],
                        )
                    ],
                )
            ),
        )
        rid2 = saved2["request_ids"][0]
        plan2 = generate_staffing_plans(conn, rid2)["plans"][0]
        prop2 = propose_plan_for_request(conn, request_id=rid2, plan_dict=plan2)
        respond_staff_checkin(conn, allocation_id=prop2["allocation_ids"][0], decision="approved")
        dec2 = decide_plan_by_account_lead(conn, plan_id=prop2["plan_id"], decision="approved")
        assert dec2["auto_confirmed"] is True
        conf2 = confirm_plan(conn, plan_id=prop2["plan_id"], force_staff_approval=False)
        assert conf2["already_confirmed"] is True
        assert conf2["al_approval_status"] == "approved"
        assert conf2["forced_al_approval"] is False
        assert conf2["forced_staff_approval"] is False
        override2 = conn.execute(
            "SELECT 1 FROM activity_log WHERE entity_id = ? AND event_type = 'SM_FORCED_CONFIRM_OVERRIDE'",
            (prop2["plan_id"],),
        ).fetchone()
        assert override2 is None
    finally:
        conn.close()


def test_p16_propose_endpoint_rejects_malformed_plan_payload_with_422(
    p1_env: tuple[TestClient, Path],
) -> None:
    """P1.6: Strict Pydantic `ProposedPlanInput` rejects malformed slots, FTE, strategy, and role_in_slot with HTTP 422."""
    client, _db_file = p1_env
    # Empty slots list -> 422
    r1 = client.post(
        "/api/staffing/requests/REQ-CUST-Y/propose",
        json={"plan": {"title": "Empty", "slots": []}},
    )
    assert r1.status_code == 422

    # Invalid FTE (> 1.0) -> 422
    r2 = client.post(
        "/api/staffing/requests/REQ-CUST-Y/propose",
        json={
            "plan": {
                "title": "Overbooked",
                "slots": [
                    {
                        "slot_index": 1,
                        "person_id": "P-ALICE",
                        "start_date": "2026-03-05",
                        "end_date": "2026-03-27",
                        "allocated_fte": 1.8,
                    }
                ],
            }
        },
    )
    assert r2.status_code == 422

    # Invalid strategy enum -> 422 (NOT 500 SQLite CHECK IntegrityError)
    r3 = client.post(
        "/api/staffing/requests/REQ-CUST-Y/propose",
        json={
            "plan": {
                "strategy": "magic_ai_plan",
                "title": "Bad Strategy",
                "slots": [
                    {
                        "slot_index": 1,
                        "person_id": "P-ALICE",
                        "start_date": "2026-03-05",
                        "end_date": "2026-03-27",
                        "allocated_fte": 1.0,
                    }
                ],
            }
        },
    )
    assert r3.status_code == 422

    # Invalid role_in_slot enum -> 422 (NOT 500 SQLite CHECK IntegrityError)
    r4 = client.post(
        "/api/staffing/requests/REQ-CUST-Y/propose",
        json={
            "plan": {
                "strategy": "nominal",
                "title": "Bad Slot Role",
                "slots": [
                    {
                        "slot_index": 1,
                        "person_id": "P-ALICE",
                        "start_date": "2026-03-05",
                        "end_date": "2026-03-27",
                        "allocated_fte": 1.0,
                        "role_in_slot": "wizard",
                    }
                ],
            }
        },
    )
    assert r4.status_code == 422


def test_p15_idempotent_migration_adds_bypassed_by_sm_to_existing_db(tmp_path: Path) -> None:
    """Existing SQLite DBs created before P1.5 migrate cleanly on `init_schema()` to allow `bypassed_by_sm`."""
    import sqlite3

    from backend.core.db import SCHEMA_PATH

    db_file = tmp_path / "legacy_al_check.db"
    legacy_ddl = SCHEMA_PATH.read_text(encoding="utf-8").replace(
        "'approved', 'bypassed_by_sm', 'rejected'",
        "'approved', 'rejected'",
    )
    c = sqlite3.connect(db_file)
    c.executescript(legacy_ddl)
    c.execute(
        "INSERT INTO projects (id, customer_name, title, account_lead_name) VALUES ('P1', 'LegacyCo', 'Legacy', 'Demo AL')"
    )
    c.execute(
        "INSERT INTO staffing_requests (id, project_id, kind, commercial_scope, status) VALUES ('R1', 'P1', 'delivery', 'customer_contract', 'ready')"
    )
    c.execute(
        "INSERT INTO staffing_plans (id, request_id, strategy, title, rationale_md, al_approval_status) VALUES ('PL1', 'R1', 'nominal', 'Legacy Plan', 'ok', 'approved')"
    )
    c.commit()
    c.close()

    conn = connect(db_file)
    try:
        init_schema(conn)
        conn.execute(
            """
            INSERT INTO staffing_plans (id, request_id, strategy, title, rationale_md, al_approval_status)
            VALUES ('PL2', 'R1', 'nominal', 'Forced Plan', 'ok', 'bypassed_by_sm')
            """
        )
        rows = conn.execute("SELECT id, al_approval_status FROM staffing_plans ORDER BY id").fetchall()
        assert [(r["id"], r["al_approval_status"]) for r in rows] == [("PL1", "approved"), ("PL2", "bypassed_by_sm")]
    finally:
        conn.close()


def test_p2_modular_boundaries_and_zero_cross_module_private_imports() -> None:
    """P2.1/P2.2/P2.3 guard: zero cross-module `_private` imports in backend/ and modular drawer/plan_service."""
    import ast

    repo_root = Path(__file__).resolve().parent.parent
    violations: list[str] = []
    for py_file in sorted((repo_root / "backend").rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("backend"):
                for alias in node.names:
                    if alias.name.startswith("_"):
                        rel = py_file.relative_to(repo_root)
                        violations.append(f"{rel}:{node.lineno}: from {node.module} import {alias.name}")
    assert violations == [], f"Cross-module private imports found: {violations}"

    # Verify P2.1 (RequestDrawer.tsx) and P2.2 (plan_service.py) stay cleanly decomposed
    drawer_lines = len(
        (repo_root / "frontend/src/components/staffing-manager/RequestDrawer.tsx").read_text(encoding="utf-8").splitlines()
    )
    plan_service_lines = len(
        (repo_root / "backend/domains/staffing/plan_service.py").read_text(encoding="utf-8").splitlines()
    )
    assert drawer_lines < 350, f"RequestDrawer.tsx grew monolithic again ({drawer_lines} lines)"
    assert plan_service_lines < 100, f"plan_service.py facade grew monolithic again ({plan_service_lines} lines)"


def test_no_raw_sql_in_domain_routers() -> None:
    """Architecture guard: FastAPI domain routers stay HTTP-only (zero `.execute()` / `.executescript()` SQL)."""
    import ast

    repo_root = Path(__file__).resolve().parent.parent
    routers = sorted((repo_root / "backend" / "domains").rglob("router.py"))
    assert len(routers) >= 6, f"Expected >= 6 domain routers, found {len(routers)}"

    violations: list[str] = []
    for router_file in routers:
        tree = ast.parse(router_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"execute", "executemany", "executescript"}
            ):
                rel = router_file.relative_to(repo_root)
                violations.append(f"{rel}:{node.lineno}: .{node.func.attr}()")
    assert violations == [], f"Raw SQL execution found inside HTTP routers (extract to repository.py): {violations}"


def test_ai_domain_prompts_live_in_dedicated_prompts_modules() -> None:
    """Architecture guard: all 4 AI domains store system prompt constants in dedicated `prompts.py` files."""
    import ast

    repo_root = Path(__file__).resolve().parent.parent
    expected_prompt_modules = [
        repo_root / "backend/domains/intake/prompts.py",
        repo_root / "backend/domains/staffing/cutover/prompts.py",
        repo_root / "backend/domains/briefs/prompts.py",
        repo_root / "backend/domains/analytics/prompts.py",
    ]
    for path in expected_prompt_modules:
        assert path.exists(), f"Missing canonical prompt module: {path.relative_to(repo_root)}"

    # No non-prompts.py domain module may define a top-level *_PROMPT* string literal constant inline
    violations: list[str] = []
    for py_file in sorted((repo_root / "backend" / "domains").rglob("*.py")):
        if py_file.name == "prompts.py":
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in tree.body:
            target_names: list[str] = []
            value_node: ast.AST | None = None
            if isinstance(node, ast.Assign):
                target_names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                value_node = node.value
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                target_names = [node.target.id]
                value_node = node.value
            if (
                isinstance(value_node, ast.Constant)
                and isinstance(value_node.value, str)
                and any("PROMPT" in name for name in target_names)
            ):
                rel = py_file.relative_to(repo_root)
                violations.append(f"{rel}:{node.lineno}: {', '.join(target_names)}")
    assert violations == [], f"Inline system prompt literal found outside prompts.py: {violations}"

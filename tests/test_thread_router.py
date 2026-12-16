"""Unit tests for the Unified Step 1 Topic & Casual Router (`RouterDecision`), T2 parity, and mixed-project preservation."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from types import SimpleNamespace

from backend.core.seed import seed_database
from backend.domains.intake.persistence import persist_intake_result
from backend.domains.intake.schemas import EvaluatedIntakeResult, EvaluatedRequest
from backend.domains.intake.skill_search import execute_search_skills
from backend.domains.intake.thread_router import RouterDecision, run_step1_thread_router
from backend.domains.staffing.cutover.rules import evaluate_change_of_plan
from backend.domains.staffing.cutover.schemas import (
    ActionParam,
    LLMChangeAction,
    LLMChangeOfPlanExtraction,
)
from backend.domains.staffing.cutover.service import apply_cutover_change


def _fake_parse_response(decision: RouterDecision) -> SimpleNamespace:
    return SimpleNamespace(
        usage=SimpleNamespace(prompt_tokens=120, completion_tokens=30),
        choices=[SimpleNamespace(message=SimpleNamespace(parsed=decision, content=decision.model_dump_json()))],
    )


def test_router_pure_casual_short_circuits() -> None:
    dec = RouterDecision(route="pure_casual_chat", casual_reply="Au top ! On staffe qui aujourd'hui ?")
    out = run_step1_thread_router(
        call_fn=lambda fn, **kw: fn(**kw),
        client_parse_fn=lambda **kw: _fake_parse_response(dec),
        model="mistral-small-latest",
        user_prompt="Salut, ça va ?",
        stage="t1",
    )
    assert out.route == "pure_casual_chat"
    assert out.casual_reply == "Au top ! On staffe qui aujourd'hui ?"
    assert out.skill_out is None and out.job_out is None


def test_router_catalog_search_runs_fts5_multilingual() -> None:
    dec = RouterDecision(
        route="staffing_catalog_search",
        job_queries=["Principal AI Safety Lead"],
        skill_queries=["OCR factures", "RAG juridique conformité"],
    )
    out = run_step1_thread_router(
        call_fn=lambda fn, **kw: fn(**kw),
        client_parse_fn=lambda **kw: _fake_parse_response(dec),
        model="mistral-small-latest",
        user_prompt="OCR factures + RAG juridique",
        stage="t2",
    )
    assert out.route == "staffing_catalog_search"
    assert out.casual_reply is None
    assert out.skill_out is not None
    slugs = {c["slug"] for c in out.skill_out["unique_canonical_candidates"]}
    assert "ocr_document_ai" in slugs
    assert "legal_compliance" in slugs
    assert out.job_out is not None
    job_slugs = {j["slug"] for j in out.job_out["unique_job_profiles"]}
    assert "ai_security_architect" in job_slugs


def test_router_pass_through_never_returns_casual_reply() -> None:
    dec = RouterDecision(route="staffing_pass_through", casual_reply="Should be ignored")
    out = run_step1_thread_router(
        call_fn=lambda fn, **kw: fn(**kw),
        client_parse_fn=lambda **kw: _fake_parse_response(dec),
        model="mistral-small-latest",
        user_prompt="Paris",
        stage="t1b",
    )
    assert out.route == "staffing_pass_through"
    assert out.casual_reply is None


def test_router_safety_guard_ignores_casual_when_queries_present() -> None:
    dec = RouterDecision(
        route="pure_casual_chat",
        casual_reply="Salut !",
        skill_queries=["RAG"],
    )
    out = run_step1_thread_router(
        call_fn=lambda fn, **kw: fn(**kw),
        client_parse_fn=lambda **kw: _fake_parse_response(dec),
        model="mistral-small-latest",
        user_prompt="Salut ! Au fait il me faut un dev RAG",
        stage="t1",
    )
    assert out.route == "staffing_catalog_search"
    assert out.casual_reply is None
    assert out.skill_out is not None


def test_multilingual_fts5_aliases_resolve_french_german_portuguese() -> None:
    res = execute_search_skills(["OCR factures", "juridique conformite", "Betrugserkennung", "EDF energie"])
    slugs = {c["slug"] for c in res["unique_canonical_candidates"]}
    assert {"ocr_document_ai", "legal_compliance", "anomaly_detection", "energy_utilities"}.issubset(slugs)


def test_t2_parity_global_region_city_normalization_and_scoping_fte() -> None:
    active_plan = {
        "project_id": "PRJ-T",
        "customer_name": "EuroBank",
        "contract_value_usd": 300000,
        "exclusive_focus": False,
        "is_plan_b": False,
        "requests": [
            {
                "req_id": "REQ-1",
                "kind": "delivery",
                "start_date": "2026-04-01",
                "end_date": "2026-05-31",
                "headcount_needed": 1,
                "fte_per_slot": 1.0,
                "region": "EMEA",
                "work_mode": "hybrid",
                "city": "Paris",
            }
        ],
        "allocations": [
            {
                "alloc_id": "ALLOC-1",
                "req_id": "REQ-1",
                "slot_index": 1,
                "person_name": "Alice Martin",
                "start_date": "2026-04-01",
                "end_date": "2026-05-31",
                "allocated_fte": 1.0,
                "status": "CONFIRMED",
                "is_handover": False,
            }
        ],
    }
    ext = LLMChangeOfPlanExtraction(
        intent="change_of_plan",
        actions=[
            LLMChangeAction(
                action_type="change_work_mode_or_location",
                params=[
                    ActionParam(key="target_req_id", value="REQ-1"),
                    ActionParam(key="new_work_mode", value="hybrid"),
                    ActionParam(key="new_city", value="München"),
                    ActionParam(key="new_region", value="GLOBAL"),
                ],
            )
        ],
    )
    ev = evaluate_change_of_plan(ext, active_plan=active_plan, reference_date=dt.date(2026, 3, 10))
    assert ev.overall_status == "ready_for_replan"
    assert ev.actions[0].new_city == "Munich"
    assert ev.actions[0].new_region == "GLOBAL"

    ext_scoping = LLMChangeOfPlanExtraction(
        intent="change_of_plan",
        actions=[
            LLMChangeAction(
                action_type="convert_request_kind",
                params=[
                    ActionParam(key="target_req_id", value="REQ-1"),
                    ActionParam(key="new_kind", value="scoping"),
                    ActionParam(key="new_start_date", value="2026-04-01"),
                    ActionParam(key="new_end_date", value="2026-04-10"),
                ],
            )
        ],
    )
    ev_sc = evaluate_change_of_plan(ext_scoping, active_plan=active_plan, reference_date=dt.date(2026, 3, 10))
    assert ev_sc.actions[0].new_fte == 0.25


def test_t2_change_skills_separates_canonical_vs_emerging_and_mixed_project_no_dup() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    seed_database(conn)

    # 1. Mixed project: confirmed scoping + draft delivery -> updating delivery MUST NOT duplicate scoping!
    ev1 = EvaluatedIntakeResult(
        intent="staffing_request",
        customer_name="MixedNoDupCo",
        requests=[
            EvaluatedRequest(
                kind="scoping",
                commercial_scope="pre_sales",
                status="ready",
                headcount_needed=1,
                fte_per_slot=0.25,
                start_date="2026-03-02",
                end_date="2026-03-10",
                region="EMEA",
                work_mode="remote_ok",
                primary_skill_slugs=["rag"],
            ),
            EvaluatedRequest(
                kind="delivery",
                commercial_scope="customer_contract",
                status="needs_info",
                headcount_needed=1,
                fte_per_slot=1.0,
                preceded_by_index=0,
                primary_skill_slugs=["rag"],
            ),
        ],
        overall_status="partial_ready",
    )
    p1 = persist_intake_result(conn, ev1)
    pid = p1["project_id"]
    scoping_id = p1["request_ids"][0]
    conn.execute("UPDATE staffing_requests SET status = 'confirmed' WHERE id = ?", (scoping_id,))

    # Update delivery phase to ready
    ev2 = ev1.model_copy(deep=True)
    ev2.requests[1].status = "ready"
    ev2.requests[1].start_date = "2026-03-16"
    ev2.requests[1].end_date = "2026-04-30"
    ev2.requests[1].region = "EMEA"
    ev2.requests[1].work_mode = "remote_ok"
    ev2.overall_status = "ready"
    p2 = persist_intake_result(conn, ev2, project_id=pid)

    rows = conn.execute(
        "SELECT id, kind, status, preceded_by_request_id FROM staffing_requests WHERE project_id = ? AND status != 'cancelled'",
        (pid,),
    ).fetchall()
    assert len(rows) == 2
    assert p2["request_ids"][0] == scoping_id
    delivery_row = next(r for r in rows if r["kind"] == "delivery")
    assert delivery_row["preceded_by_request_id"] == scoping_id

    # 2. T2 change_skills: canonical 'ocr_document_ai' goes to request_skills; emerging 'grpo_v2' stays in JSON only!
    delivery_id = str(delivery_row["id"])
    ev_t2 = evaluate_change_of_plan(
        LLMChangeOfPlanExtraction(
            intent="change_of_plan",
            actions=[
                LLMChangeAction(
                    action_type="change_skills",
                    params=[
                        ActionParam(key="target_req_id", value=delivery_id),
                        ActionParam(key="added_skill", value="ocr_document_ai"),
                        ActionParam(key="added_skill", value="grpo_v2"),
                    ],
                )
            ],
        ),
        active_plan={
            "project_id": pid,
            "customer_name": "MixedNoDupCo",
            "requests": [{"req_id": delivery_id, "kind": "delivery", "start_date": "2026-03-16", "end_date": "2026-04-30"}],
            "allocations": [],
        },
        reference_date=dt.date(2026, 3, 1),
    )
    apply_cutover_change(conn, project_id=pid, evaluated=ev_t2, reference_date=dt.date(2026, 3, 1))
    rs_slugs = {
        r["slug"]
        for r in conn.execute(
            "SELECT s.slug FROM request_skills rs JOIN skills s ON s.id = rs.skill_id WHERE rs.request_id = ?",
            (delivery_id,),
        ).fetchall()
    }
    assert "ocr_document_ai" in rs_slugs
    assert "grpo_v2" not in rs_slugs
    exp = json.loads(
        conn.execute("SELECT search_expansion_json FROM staffing_requests WHERE id = ?", (delivery_id,)).fetchone()[
            "search_expansion_json"
        ]
    )
    assert "grpo_v2" in exp["emerging_skills"]
    assert "ocr_document_ai" in exp["explicit_primary_skills"]


def test_replace_jobs_clears_stale_emerging_and_responder_pushes_client_name() -> None:
    from backend.domains.intake.responder import _enforce_missing_fields_grounding
    from backend.domains.intake.rules import apply_correction_patch
    from backend.domains.intake.schemas import LLMCorrectionPatch, PatchOperation

    prior = {
        "customer_name": None,
        "requests": [
            {
                "kind": "delivery",
                "emerging_skills": ["2spi"],
                "primary_skill_slugs": [],
                "matched_job_slugs": [],
            }
        ],
    }
    patch = LLMCorrectionPatch(
        intent="clarification_reply",
        operations=[
            PatchOperation(target_index=0, field="replace_jobs", value="applied_ai_engineer"),
            PatchOperation(target_index=0, field="kind", value="workshop"),
        ],
    )
    merged = apply_correction_patch(prior, patch)
    assert merged.requests[0].matched_job_slugs == ["applied_ai_engineer"]
    assert merged.requests[0].emerging_skills == []

    # Responder safeguard MUST push for client name in FR when customer_name_missing is True!
    nudged = _enforce_missing_fields_grounding(
        "Top, tout est prêt dans le cockpit !",
        {"customer_name_missing": True, "requests": [{"missing_blocking_fields": []}]},
        "EMEA",
    )
    assert "client" in nudged.lower()

    # Upgrading Unnamed Customer -> Bouygues also upgrades projects.title!
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    seed_database(conn)
    ev_anon = EvaluatedIntakeResult(
        intent="staffing_request",
        customer_name=None,
        requests=[
            EvaluatedRequest(
                kind="workshop",
                commercial_scope="pre_sales",
                status="ready",
                headcount_needed=1,
                fte_per_slot=0.0,
                adhoc_hours=2.0,
                start_date="2026-12-17",
                end_date="2026-12-17",
                region="EMEA",
                work_mode="remote_ok",
                primary_skill_slugs=["rag"],
            )
        ],
        overall_status="ready",
    )
    p = persist_intake_result(conn, ev_anon)
    ev_named = ev_anon.model_copy(deep=True)
    ev_named.customer_name = "Bouygues"
    persist_intake_result(conn, ev_named, project_id=p["project_id"])
    row = conn.execute("SELECT customer_name, title FROM projects WHERE id = ?", (p["project_id"],)).fetchone()
    assert row["customer_name"] == "Bouygues"
    assert row["title"] == "Bouygues Staffing Engagement"

    # Renaming an auto-titled project (Bouygues -> TotalEnergies) also refreshes projects.title!
    ev_renamed = ev_named.model_copy(deep=True)
    ev_renamed.customer_name = "TotalEnergies"
    persist_intake_result(conn, ev_renamed, project_id=p["project_id"])
    row2 = conn.execute("SELECT customer_name, title FROM projects WHERE id = ?", (p["project_id"],)).fetchone()
    assert row2["customer_name"] == "TotalEnergies"
    assert row2["title"] == "TotalEnergies Staffing Engagement"

    # Bug #13 regression guard: workshop switched remote_ok (0.0 FTE) -> hard_onsite MUST enforce 0.5 FTE (R2)!
    from backend.domains.intake.rules import evaluate_intake

    ws_prior = {
        "customer_name": "Michelin",
        "requests": [
            {
                "kind": "workshop",
                "commercial_scope": "pre_sales",
                "headcount_needed": 1,
                "fte_per_slot": 0.0,
                "adhoc_hours": 1.0,
                "workshop_datetime_iso": "2026-02-25T14:00:00+01:00",
                "region": "EMEA",
                "work_mode": "remote_ok",
                "primary_skill_slugs": ["rag"],
            }
        ],
    }
    ws_patch = LLMCorrectionPatch(
        intent="clarification_reply",
        operations=[
            PatchOperation(target_index=0, field="adhoc_hours", value="3.0"),
            PatchOperation(target_index=0, field="work_mode", value="hard_onsite"),
            PatchOperation(target_index=0, field="city", value="Paris"),
        ],
    )
    ws_eval = evaluate_intake(apply_correction_patch(ws_prior, ws_patch))
    assert ws_eval.requests[0].work_mode == "hard_onsite"
    assert ws_eval.requests[0].fte_per_slot == 0.5



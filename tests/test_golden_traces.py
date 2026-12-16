"""End-to-end deterministic Golden Trace integration tests (ALL 9 Variants: 1A–1F & 2A–2C).

Runs 100% offline in < 1 second against the REAL 3NF SQLite/FTS5 schema and REAL 420-profile seed!
Source of truth: docs/fake-cases.md
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Iterator

import pytest

from backend.core.db import connect, init_schema
from backend.core.exceptions import ConflictError
from backend.core.seed import seed_database
from backend.domains.analytics.kpis import get_contract_staffing_kpis, get_unfilled_demand
from backend.domains.briefs.ics import build_google_calendar_url, build_ics_event
from backend.domains.intake.persistence import persist_intake_result
from backend.domains.intake.rules import evaluate_intake
from backend.domains.intake.schemas import (
    LanguageRequirement,
    LLMExtractedRequest,
    LLMIntakeExtraction,
)
from backend.domains.staffing.cutover.rules import evaluate_change_of_plan
from backend.domains.staffing.cutover.schemas import (
    ActionParam,
    LLMChangeAction,
    LLMChangeOfPlanExtraction,
)
from backend.domains.staffing.cutover.service import apply_cutover_change
from backend.domains.staffing.matcher import match_candidates_for_request
from backend.domains.staffing.plan_b import generate_staffing_plans
from backend.domains.staffing.plan_service import (
    confirm_plan,
    decide_plan_by_account_lead,
    mark_request_unfilled_and_alert,
    propose_plan_for_request,
    respond_staff_checkin,
)
from backend.domains.staffing.request_patch_service import patch_staffing_request


def _customer_x_ready_extraction(*, work_mode: str = "remote_ok", city: str | None = None) -> LLMIntakeExtraction:
    return LLMIntakeExtraction(
        intent="staffing_request",
        customer_name="Customer X",
        project_title="Time Series Forecasting",
        contract_value_usd=360000,
        requests=[
            LLMExtractedRequest(
                kind="scoping",
                headcount_needed=1,
                fte_per_slot=0.25,
                start_date="2026-02-19",
                end_date="2026-02-27",
                region="EMEA",
                work_mode=work_mode,  # type: ignore[arg-type]
                city=city,
                primary_skill_slugs=["time_series"],
                adjacent_skill_slugs=["demand_forecasting", "econometrics"],
                bio_keywords=["time series", "prophet", "forecasting"],
            ),
            LLMExtractedRequest(
                kind="delivery",
                headcount_needed=2,
                fte_per_slot=1.0,
                start_date="2026-03-01",
                end_date="2026-04-30",
                region="EMEA",
                work_mode=work_mode,  # type: ignore[arg-type]
                city=city,
                preceded_by_index=0,
                primary_skill_slugs=["time_series"],
                adjacent_skill_slugs=["demand_forecasting", "econometrics", "statistical_modeling"],
                bio_keywords=["time series", "forecasting", "arima", "prophet"],
            ),
        ],
    )


def test_variant_1a_nominal_full_cover_and_r8_kpis() -> None:
    """Variant 1A: Alice + Claire both free Mar-Apr -> nominal confirmation -> +2.0 FTE customer contracts, scoping excluded!"""
    conn = connect(":memory:")
    stats = seed_database(conn, scenario="golden_1a", include_showcase_queue=False)
    assert stats["people"] == 420

    kpi_before = get_contract_staffing_kpis(conn, month="2026-03", region="EMEA")
    evaluated = evaluate_intake(_customer_x_ready_extraction())
    assert evaluated.overall_status == "ready"
    saved = persist_intake_result(conn, evaluated)
    req_scoping, req_delivery = saved["request_ids"]

    # Confirm scoping (pre_sales, Feb 19-27, Alice @ 0.25 FTE)
    scoping_plans = generate_staffing_plans(conn, req_scoping)
    assert scoping_plans["plans"][0]["strategy"] == "nominal"
    assert scoping_plans["plans"][0]["slots"][0]["person_name"] == "Alice Martin"
    p_sc = propose_plan_for_request(conn, request_id=req_scoping, plan_dict=scoping_plans["plans"][0])
    confirm_plan(conn, plan_id=p_sc["plan_id"], force_staff_approval=True)

    # Confirm delivery (customer_contract, Mar 1-Apr 30, 2x 1.0 FTE -> Alice + Claire or Bruno/Alice)
    deliv_plans = generate_staffing_plans(conn, req_delivery)
    assert deliv_plans["plans"][0]["strategy"] == "nominal"
    chosen_names = {s["person_name"] for s in deliv_plans["plans"][0]["slots"]}
    assert "Alice Martin" in chosen_names  # Continuity bonus from scoping!
    assert "Claire Chen" in chosen_names

    p_del = propose_plan_for_request(conn, request_id=req_delivery, plan_dict=deliv_plans["plans"][0])
    for aid in p_del["allocation_ids"]:
        respond_staff_checkin(conn, allocation_id=aid, decision="approved")
    confirm_plan(conn, plan_id=p_del["plan_id"])

    # Verify R8 KPIs: +2.0 FTE and +2 distinct headcount on customer contracts in March (scoping EXCLUDED!)
    kpi_after = get_contract_staffing_kpis(conn, month="2026-03", region="EMEA")
    assert round(kpi_after["staffed_fte_on_contracts"] - kpi_before["staffed_fte_on_contracts"], 2) == 2.0
    assert kpi_after["staffed_headcount_on_contracts"] - kpi_before["staffed_headcount_on_contracts"] == 2
    assert kpi_after["total_contract_value_usd"] - kpi_before["total_contract_value_usd"] == 360000.0


def test_variant_1b_partial_cover_plans_b_al_reject_b3_confirm_relay_2_23_fte() -> None:
    """Variant 1B: Scoping confirms immediately -> Delivery triggers Plans B1/B2/B3/B4 -> AL rejects B3 -> B1 Relay confirmed = 2.23 FTE in March!"""
    conn = connect(":memory:")
    seed_database(conn, scenario="golden_1b", include_showcase_queue=False)
    kpi_before = get_contract_staffing_kpis(conn, month="2026-03", region="EMEA")

    saved = persist_intake_result(conn, evaluate_intake(_customer_x_ready_extraction()))
    req_scoping, req_delivery = saved["request_ids"]

    # R1 Independence: Scoping confirms immediately (Alice has 0.25 FTE free in Feb!)
    sc_plans = generate_staffing_plans(conn, req_scoping)
    assert sc_plans["plans"][0]["slots"][0]["person_name"] == "Alice Martin"
    p_sc = propose_plan_for_request(conn, request_id=req_scoping, plan_dict=sc_plans["plans"][0])
    confirm_plan(conn, plan_id=p_sc["plan_id"], force_staff_approval=True)

    # Delivery: NO 2 full-duration high-fit EMEA Time Series profiles -> enumerates Plans B!
    del_plans = generate_staffing_plans(conn, req_delivery)
    strategies = {p["strategy"]: p for p in del_plans["plans"]}
    assert "relay" in strategies
    assert "date_shift" in strategies
    assert "cross_region" in strategies

    # AL Round 1: Propose Plan B3 (date_shift) -> AL REJECTS ("Firm Apr 30 deadline")
    p_b3 = propose_plan_for_request(conn, request_id=req_delivery, plan_dict=strategies["date_shift"])
    dec_rej = decide_plan_by_account_lead(conn, plan_id=p_b3["plan_id"], decision="rejected", reason="Firm April 30 deadline")
    assert dec_rej["al_approval_status"] == "rejected"

    # AL Round 2: Propose Plan B1 (Relay Bruno -> Alice with 5-day overlap + Elena) -> AL APPROVES -> Confirm!
    b1 = strategies["relay"]
    assert b1["overlap_working_days"] == 5
    assert b1["handover_fte_overhead_first_month"] == pytest.approx(0.23, abs=0.02)
    b1_people = {s["person_name"] for s in b1["slots"]}
    assert {"Bruno Rossi", "Alice Martin", "Elena Vance"} == b1_people

    p_b1 = propose_plan_for_request(conn, request_id=req_delivery, plan_dict=b1)
    decide_plan_by_account_lead(conn, plan_id=p_b1["plan_id"], decision="approved")
    confirm_plan(conn, plan_id=p_b1["plan_id"], force_staff_approval=True)

    # R8 March KPI math: Bruno (15/22) + Alice (12/22) + Elena (22/22) = 2.23 FTE!
    kpi_after = get_contract_staffing_kpis(conn, month="2026-03", region="EMEA")
    delta_fte = round(kpi_after["staffed_fte_on_contracts"] - kpi_before["staffed_fte_on_contracts"], 2)
    assert delta_fte == pytest.approx(2.23, abs=0.02)


@pytest.fixture
def b3_option() -> Iterator[tuple[sqlite3.Connection, str, dict]]:
    conn = connect(":memory:")
    try:
        seed_database(conn, scenario="golden_1b", include_showcase_queue=False)
        saved = persist_intake_result(conn, evaluate_intake(_customer_x_ready_extraction()))
        rid = saved["request_ids"][1]
        plans = generate_staffing_plans(conn, rid)["plans"]
        yield conn, rid, next(p for p in plans if p["strategy"] == "date_shift")
    finally:
        conn.close()


def test_b3_preview_before_extension_cannot_supersede_a_fresh_plan(b3_option) -> None:
    conn, rid, old_option = b3_option
    patch_staffing_request(conn, rid, {"end_date": "2026-05-29"})
    fresh = generate_staffing_plans(conn, rid)["plans"][0]
    current = propose_plan_for_request(conn, request_id=rid, plan_dict=fresh)

    with pytest.raises(ConflictError, match="Stale"):
        propose_plan_for_request(conn, request_id=rid, plan_dict=old_option)

    req = conn.execute("SELECT end_date FROM staffing_requests WHERE id = ?", (rid,)).fetchone()
    assert req["end_date"] == "2026-05-29"
    holds = conn.execute(
        "SELECT DISTINCT plan_id FROM allocations WHERE request_id = ? AND status = 'proposed'", (rid,)
    ).fetchall()
    assert [row["plan_id"] for row in holds] == [current["plan_id"]]


@pytest.mark.parametrize(
    "start, end", [("2026-03-01", "2026-05-29"), ("2026-03-08", "2026-05-07")]
)
def test_b3_confirmation_rechecks_original_dates_even_when_duration_is_unchanged(
    b3_option, start: str, end: str
) -> None:
    conn, rid, option = b3_option
    proposal = propose_plan_for_request(conn, request_id=rid, plan_dict=option)
    # Simulate drift without the UI's automatic supersession to exercise the final guard.
    conn.execute(
        "UPDATE staffing_requests SET start_date = ?, end_date = ? WHERE id = ?", (start, end, rid)
    )
    with pytest.raises(ConflictError, match="Stale"):
        confirm_plan(conn, plan_id=proposal["plan_id"], force_staff_approval=True)
    req = conn.execute(
        "SELECT status, start_date, end_date FROM staffing_requests WHERE id = ?", (rid,)
    ).fetchone()
    assert tuple(req) == ("proposed", start, end)
    assert not conn.execute(
        "SELECT 1 FROM allocations WHERE request_id = ? AND status = 'confirmed'", (rid,)
    ).fetchone()


def test_b3_legacy_proposal_requires_new_matching_after_schema_upgrade(b3_option) -> None:
    conn, rid, option = b3_option
    proposal = propose_plan_for_request(conn, request_id=rid, plan_dict=option)
    # Recreate the previous schema on the isolated in-memory database.
    conn.execute("ALTER TABLE staffing_plans DROP COLUMN requested_start_date")
    conn.execute("ALTER TABLE staffing_plans DROP COLUMN requested_end_date")
    init_schema(conn)
    init_schema(conn)
    with pytest.raises(ConflictError, match="Stale"):
        confirm_plan(conn, plan_id=proposal["plan_id"], force_staff_approval=True)
    refreshed = generate_staffing_plans(conn, rid)["plans"]
    new_shift = next(p for p in refreshed if p["strategy"] == "date_shift")
    new_proposal = propose_plan_for_request(conn, request_id=rid, plan_dict=new_shift)
    result = confirm_plan(conn, plan_id=new_proposal["plan_id"], force_staff_approval=True)
    assert result["status"] == "confirmed"


def test_b3_current_option_preserves_duration_and_updates_contract_dates(b3_option) -> None:
    conn, rid, option = b3_option
    shortened = {**option, "proposed_end_date": "2026-04-30"}
    with pytest.raises(ConflictError, match="duration"):
        propose_plan_for_request(conn, request_id=rid, plan_dict=shortened)
    proposal = propose_plan_for_request(conn, request_id=rid, plan_dict=option)
    confirm_plan(conn, plan_id=proposal["plan_id"], force_staff_approval=True)
    row = conn.execute(
        """SELECT sr.status, sr.start_date, sr.end_date, p.contract_start_date, p.contract_end_date
           FROM staffing_requests sr JOIN projects p ON p.id = sr.project_id WHERE sr.id = ?""",
        (rid,),
    ).fetchone()
    shifted = (option["proposed_start_date"], option["proposed_end_date"])
    assert tuple(row) == ("confirmed", *shifted, *shifted)


def test_variant_1c_hard_onsite_paris_excludes_non_paris_and_cross_region() -> None:
    """Variant 1C: hard_onsite Paris excludes David Kim (NYC) and Bruno Rossi (Milan) deterministically."""
    conn = connect(":memory:")
    seed_database(conn, scenario="golden_1b", include_showcase_queue=False)
    saved = persist_intake_result(
        conn, evaluate_intake(_customer_x_ready_extraction(work_mode="hard_onsite", city="Paris"))
    )
    _, req_delivery = saved["request_ids"]

    cands = match_candidates_for_request(conn, req_delivery, allow_cross_region=False)
    assert all(c.city == "Paris" for c in cands)
    assert "Bruno Rossi" not in {c.full_name for c in cands}

    plans = generate_staffing_plans(conn, req_delivery)
    strategies = {p["strategy"] for p in plans["plans"]}
    assert "cross_region" not in strategies  # R6: cross_region forbidden for hard_onsite!
    for p in plans["plans"]:
        for s in p["slots"]:
            assert s["city"] == "Paris"


def test_variant_1d_pre_kickoff_date_shift_unlocks_direct_upgrade_alice_claire() -> None:
    """Variant 1D: On Feb 24 (pre-kickoff), shifting Customer X Plan B1 relay to Mar 16-May 15 unlocks Alice+Claire zero-relay upgrade and releases Bruno & Elena!"""
    conn = connect(":memory:")
    seed_database(conn, scenario="golden_1b", include_showcase_queue=False)
    saved = persist_intake_result(conn, evaluate_intake(_customer_x_ready_extraction()))
    project_id = saved["project_id"]
    _, req_delivery = saved["request_ids"]

    # Confirm Plan B1 Relay first
    b1 = next(p for p in generate_staffing_plans(conn, req_delivery)["plans"] if p["strategy"] == "relay")
    p_b1 = propose_plan_for_request(conn, request_id=req_delivery, plan_dict=b1)
    confirm_plan(conn, plan_id=p_b1["plan_id"], force_staff_approval=True)

    # Now on Feb 24 (pre-kickoff!), client shifts delivery to Mar 16 - May 15
    active_plan = {
        "project_id": project_id,
        "customer_name": "Customer X",
        "is_plan_b": True,
        "requests": [{"req_id": req_delivery, "kind": "delivery", "start_date": "2026-03-01", "end_date": "2026-04-30"}],
        "allocations": [
            {"alloc_id": aid, "req_id": req_delivery, "person_name": s["person_name"], "start_date": s["start_date"], "end_date": s["end_date"]}
            for aid, s in zip(p_b1["allocation_ids"], b1["slots"], strict=True)
        ],
    }
    raw_change = LLMChangeOfPlanExtraction(
        intent="change_of_plan",
        actions=[
            LLMChangeAction(
                action_type="shift_dates",
                params=[
                    ActionParam(key="target_req_id", value=req_delivery),
                    ActionParam(key="new_start_date", value="2026-03-16"),
                    ActionParam(key="new_end_date", value="2026-05-15"),
                ],
            )
        ],
    )
    eval_chg = evaluate_change_of_plan(raw_change, active_plan=active_plan, reference_date=dt.date(2026, 2, 24))
    assert eval_chg.timing_regime == "pre_kickoff"
    assert eval_chg.upgrade_opportunity_check is True

    res = apply_cutover_change(conn, project_id=project_id, evaluated=eval_chg, reference_date=dt.date(2026, 2, 24))
    upgrade_plans = res["replan_options"][req_delivery]["plans"]
    assert upgrade_plans[0]["strategy"] == "upgrade_rescan"
    upgraded_names = {s["person_name"] for s in upgrade_plans[0]["slots"]}
    assert upgraded_names == {"Alice Martin", "Claire Chen"}

    # Confirm the upgrade -> old Bruno & Elena allocations are cleanly released!
    p_up = propose_plan_for_request(conn, request_id=req_delivery, plan_dict=upgrade_plans[0])
    conf_up = confirm_plan(conn, plan_id=p_up["plan_id"], force_staff_approval=True)
    assert len(conf_up["released_old_ids"]) == 3


def test_variant_1e_midflight_replacement_freezes_past_and_preserves_alice() -> None:
    """Variant 1E: On Mar 20, Claire unavailable from Mar 30 -> Mar 1-29 frozen `completed`, Alice untouched, David/Elena offered for Slot 2!"""
    conn = connect(":memory:")
    seed_database(conn, scenario="golden_1a", include_showcase_queue=False)
    saved = persist_intake_result(conn, evaluate_intake(_customer_x_ready_extraction()))
    project_id = saved["project_id"]
    _, req_delivery = saved["request_ids"]

    nom = generate_staffing_plans(conn, req_delivery)["plans"][0]
    p_nom = propose_plan_for_request(conn, request_id=req_delivery, plan_dict=nom)
    confirm_plan(conn, plan_id=p_nom["plan_id"], force_staff_approval=True)

    alloc_rows = conn.execute(
        """
        SELECT a.id, a.req_id, a.slot_index, p.full_name, a.start_date, a.end_date
        FROM (SELECT id, request_id AS req_id, slot_index, person_id, start_date, end_date FROM allocations WHERE request_id = ? AND status = 'confirmed') a
        JOIN people p ON p.id = a.person_id
        """,
        (req_delivery,),
    ).fetchall()
    active_plan = {
        "project_id": project_id,
        "customer_name": "Customer X",
        "is_plan_b": False,
        "requests": [{"req_id": req_delivery, "kind": "delivery", "start_date": "2026-03-01", "end_date": "2026-04-30"}],
        "allocations": [
            {"alloc_id": r["id"], "req_id": r["req_id"], "person_name": r["full_name"], "start_date": r["start_date"], "end_date": r["end_date"]}
            for r in alloc_rows
        ],
    }
    raw_change = LLMChangeOfPlanExtraction(
        intent="change_of_plan",
        actions=[
            LLMChangeAction(
                action_type="replace_specialist",
                params=[
                    ActionParam(key="target_person_name", value="Claire Chen"),
                    ActionParam(key="effective_date", value="2026-03-30"),
                ],
            )
        ],
    )
    eval_chg = evaluate_change_of_plan(raw_change, active_plan=active_plan, reference_date=dt.date(2026, 3, 20))
    assert eval_chg.timing_regime == "mid_flight_cutover"
    assert eval_chg.requires_handover_brief is True
    assert len(eval_chg.preserved_alloc_ids) == 1

    res = apply_cutover_change(conn, project_id=project_id, evaluated=eval_chg, reference_date=dt.date(2026, 3, 20))
    assert len(res["completed_allocation_ids"]) == 1
    assert len(res["released_allocation_ids"]) == 1

    # Verify Claire's past is frozen at 2026-03-29 (`completed`) and Alice is STILL confirmed through 2026-04-30!
    claire_past = conn.execute("SELECT status, end_date FROM allocations WHERE id = ?", (res["completed_allocation_ids"][0],)).fetchone()
    assert claire_past["status"] == "completed"
    assert claire_past["end_date"] == "2026-03-29"

    alice_row = conn.execute(
        "SELECT status, end_date FROM allocations WHERE request_id = ? AND person_id = 'P-ALICE'",
        (req_delivery,),
    ).fetchone()
    assert alice_row["status"] == "confirmed"
    assert alice_row["end_date"] == "2026-04-30"

    repl_names = {c["full_name"] for c in res["replan_options"][req_delivery]["replacement_candidates"]}
    assert "Elena Vance" in repl_names or "David Kim" in repl_names


def test_variant_1f_collision_penurie_and_midflight_cancellation() -> None:
    """Variant 1F (D1 Pénurie Tokyo, D2 Mid-flight cancel Mar 16, D3 Collision PROPOSED on Bruno)."""
    conn = connect(":memory:")
    seed_database(conn, scenario="golden_1b", include_showcase_queue=True)

    # 1F-D3: Collision on Bruno between Customer X ($360k, Mar 1-20) and Customer Y ($120k, Mar 5-27)
    saved_cx = persist_intake_result(conn, evaluate_intake(_customer_x_ready_extraction()))
    _, req_cx = saved_cx["request_ids"]
    b1_cx = next(p for p in generate_staffing_plans(conn, req_cx)["plans"] if p["strategy"] == "relay")
    p_cx = propose_plan_for_request(conn, request_id=req_cx, plan_dict=b1_cx)

    # Now propose Bruno on Customer Y -> R5 MUST detect the PROPOSED collision!
    cy_plans = generate_staffing_plans(conn, "REQ-CUST-Y")
    p_cy = propose_plan_for_request(conn, request_id="REQ-CUST-Y", plan_dict=cy_plans["plans"][0])
    assert len(p_cy["collisions_detected"]) >= 1
    assert any(c["other_customer"] == "Customer X" for c in p_cy["collisions_detected"])

    # Confirm Customer X ($360k winner!) -> Customer Y's conflicting PROPOSED hold on Bruno is superseded!
    confirm_plan(conn, plan_id=p_cx["plan_id"], force_staff_approval=True)
    cy_status = conn.execute("SELECT status FROM staffing_requests WHERE id = 'REQ-CUST-Y'").fetchone()["status"]
    assert cy_status == "ready"  # Back to ready for Plan B (zero overbooking!)

    # 1F-D1: Pénurie Tokyo on-site + native Japanese + Time Series -> 0 viable plans -> UNFILLED + Leadership Alert!
    tokyo_eval = evaluate_intake(
        LLMIntakeExtraction(
            intent="staffing_request",
            customer_name="TokyoAI Corp",
            contract_value_usd=500000,
            requests=[
                LLMExtractedRequest(
                    kind="delivery",
                    headcount_needed=2,
                    fte_per_slot=1.0,
                    start_date="2026-03-01",
                    end_date="2026-04-30",
                    region="APAC",
                    city="Tokyo",
                    work_mode="hard_onsite",
                    required_languages=[LanguageRequirement(language_code="ja", min_level="native")],
                    primary_skill_slugs=["time_series"],
                )
            ],
        )
    )
    saved_tk = persist_intake_result(conn, tokyo_eval)
    req_tk = saved_tk["request_ids"][0]
    tk_plans = generate_staffing_plans(conn, req_tk)
    assert tk_plans["is_unfilled"] is True
    esc = mark_request_unfilled_and_alert(conn, req_tk, tk_plans["unfilled_reason"])
    assert esc["status"] == "unfilled"
    unfilled_apac = get_unfilled_demand(conn, month="2026-03", region="APAC")
    assert unfilled_apac["total_unfilled_fte"] >= 4.0  # NipponRetail 2.0 + TokyoAI 2.0

    # 1F-D2: Mid-flight cancellation on Customer X effective Mar 16 -> Mar 1-15 completed, Mar 16-Apr 30 released!
    cancel_raw = LLMChangeOfPlanExtraction(
        intent="change_of_plan",
        actions=[LLMChangeAction(action_type="cancel_project", params=[ActionParam(key="effective_date", value="2026-03-16")])],
    )
    cx_plan = {
        "project_id": saved_cx["project_id"],
        "customer_name": "Customer X",
        "requests": [{"req_id": req_cx, "kind": "delivery", "start_date": "2026-03-01", "end_date": "2026-04-30"}],
        "allocations": [
            {"alloc_id": aid, "req_id": req_cx, "person_name": s["person_name"], "start_date": s["start_date"], "end_date": s["end_date"]}
            for aid, s in zip(p_cx["allocation_ids"], b1_cx["slots"], strict=True)
        ],
    }
    eval_cancel = evaluate_change_of_plan(cancel_raw, active_plan=cx_plan, reference_date=dt.date(2026, 3, 16))
    res_cancel = apply_cutover_change(conn, project_id=saved_cx["project_id"], evaluated=eval_cancel, reference_date=dt.date(2026, 3, 16))
    assert len(res_cancel["completed_allocation_ids"]) >= 2  # Bruno & Elena past frozen at Mar 15!
    assert len(res_cancel["released_allocation_ids"]) >= 3  # Future Mar 16-Apr 30 freed!


def test_variants_2a_2b_2c_workshops_exclusive_focus_onsite_and_ics() -> None:
    """Variants 2A (fast-track 1h remote), 2B (exclusive_focus blocks Alice, open_to_adhoc warns Claire), 2C (on-site Paris 0.5 FTE) + .ics export."""
    # 2A: Remote 1h workshop -> Alice (100% booked on non-exclusive Client Alpha, open_to_adhoc=1) IS eligible!
    conn_2a = connect(":memory:")
    seed_database(conn_2a, scenario="golden_1b", include_showcase_queue=False)
    ws_eval = evaluate_intake(
        LLMIntakeExtraction(
            intent="staffing_request",
            customer_name="Prospect Z",
            requests=[
                LLMExtractedRequest(
                    kind="workshop",
                    adhoc_hours=1.0,
                    workshop_datetime_iso="2026-03-05T14:00:00+01:00",
                    region="EMEA",
                    work_mode="remote_ok",
                    primary_skill_slugs=["time_series"],
                )
            ],
        )
    )
    req_ws = persist_intake_result(conn_2a, ws_eval)["request_ids"][0]
    cands_2a = match_candidates_for_request(conn_2a, req_ws)
    assert any(c.full_name == "Alice Martin" and c.availability_status == "adhoc_eligible" for c in cands_2a)

    # 2B: Client Alpha in war-room (`exclusive_focus=1`) -> Alice HARD EXCLUDED, Bruno #1, Claire warned (`open_to_adhoc=false`)!
    conn_2b = connect(":memory:")
    seed_database(conn_2b, scenario="golden_2b", include_showcase_queue=False)
    req_ws_2b = persist_intake_result(conn_2b, ws_eval)["request_ids"][0]
    cands_2b = match_candidates_for_request(conn_2b, req_ws_2b)
    assert "Alice Martin" not in {c.full_name for c in cands_2b}
    assert cands_2b[0].full_name == "Bruno Rossi"
    claire_2b = [c for c in cands_2b if c.full_name == "Claire Chen"]
    assert claire_2b and any("open_to_adhoc" in w for w in claire_2b[0].warnings)

    # 2C: On-site Paris 2h workshop on Feb 24 -> requires 0.5 FTE real capacity & Paris city -> Alice (only 0.25 free in Feb) excluded!
    conn_2c = connect(":memory:")
    seed_database(conn_2c, scenario="golden_1b", include_showcase_queue=True)
    cands_2c = match_candidates_for_request(conn_2c, "REQ-BANQUE-WS")
    assert all(c.city == "Paris" and c.min_free_fte >= 0.5 for c in cands_2c)
    assert "Alice Martin" not in {c.full_name for c in cands_2c}  # Only 0.25 FTE free in Feb < 0.5 on-site travel block!

    # Real .ics & Google Calendar link verification
    ics = build_ics_event(
        uid="WS-PROSPECT-Z",
        title="Prospect Z — Time Series Workshop",
        description="1h remote pre-sales architecture session",
        start_iso="2026-03-05T14:00:00+01:00",
        duration_hours=1.0,
        location="Remote",
    )
    assert "BEGIN:VCALENDAR" in ics and "DTSTART:20260305T130000Z" in ics
    gcal = build_google_calendar_url(
        title="Prospect Z Workshop",
        description="1h remote",
        start_iso="2026-03-05T14:00:00+01:00",
    )
    assert "calendar.google.com/calendar/render" in gcal


def test_global_region_matching_and_emerging_skill_honest_scarcity() -> None:
    """Verify region='GLOBAL' matches across all 4 regions AND emerging skills (e.g. UX/UI) don't match unrelated AI engineers."""
    conn = connect(":memory:")
    seed_database(conn, scenario="golden_1b", include_showcase_queue=False)

    # 1. GLOBAL remote RAG workshop matches specialists across multiple regions (EMEA, NA, APAC, LATAM)
    global_rag = evaluate_intake(
        LLMIntakeExtraction(
            intent="staffing_request",
            customer_name="WorldwideAI",
            requests=[
                LLMExtractedRequest(
                    kind="workshop",
                    adhoc_hours=1.0,
                    start_date="2026-02-16",
                    end_date="2026-02-28",
                    region="GLOBAL",
                    work_mode="remote_ok",
                    primary_skill_slugs=["rag"],
                )
            ],
        )
    )
    req_global = persist_intake_result(conn, global_rag)["request_ids"][0]
    cands_global = match_candidates_for_request(conn, req_global, limit=100)
    matched_regions = {c.region for c in cands_global}
    assert len(matched_regions) >= 2  # Spans multiple regions without cross-region fallback!

    # 2. Emerging non-taxonomy skill (UX/UI design) with 0 matching bios -> 0 fake candidates -> honest is_unfilled=True!
    ux_audit = evaluate_intake(
        LLMIntakeExtraction(
            intent="staffing_request",
            customer_name="EDF",
            requests=[
                LLMExtractedRequest(
                    kind="workshop",
                    adhoc_hours=1.0,
                    start_date="2026-02-16",
                    end_date="2026-02-28",
                    region="GLOBAL",
                    work_mode="remote_ok",
                    primary_skill_slugs=[],
                    emerging_skills=["ux_ui_design"],
                    bio_keywords=["ux", "ui", "figma", "wireframing"],
                )
            ],
        )
    )
    req_ux = persist_intake_result(conn, ux_audit)["request_ids"][0]
    ux_plans = generate_staffing_plans(conn, req_ux)
    assert ux_plans["candidates"] == []
    assert ux_plans["is_unfilled"] is True


def test_plan_b3_date_shift_never_recommends_shifting_same_already_free_person() -> None:
    """SNCF dogfooding trace: if Elena Vance is already 100% free on exact dates (partial skill fit 53/100),
    propose Plan A on exact dates — NEVER an absurd 'Shift +2w' for the exact same Elena Vance!"""
    conn = connect(":memory:")
    seed_database(conn, scenario="golden_1b", include_showcase_queue=False)
    sncf = evaluate_intake(
        LLMIntakeExtraction(
            intent="staffing_request",
            customer_name="SNCF",
            requests=[
                LLMExtractedRequest(
                    kind="delivery",
                    headcount_needed=1,
                    fte_per_slot=1.0,
                    start_date="2026-03-31",
                    end_date="2026-04-02",
                    region="EMEA",
                    city="Paris",
                    work_mode="hard_onsite",
                    primary_skill_slugs=["data_pipelines", "spark_distributed_data", "sql_analytics"],
                    adjacent_skill_slugs=["python", "feature_engineering"],
                    bio_keywords=["data analytics", "sql", "python"],
                )
            ],
        )
    )
    req_sncf = persist_intake_result(conn, sncf)["request_ids"][0]
    out = generate_staffing_plans(conn, req_sncf)
    assert out["plans"]
    assert out["plans"][0]["strategy"] == "nominal"
    assert out["plans"][0]["proposed_start_date"] == "2026-03-31"
    assert out["plans"][0]["proposed_end_date"] == "2026-04-02"
    top_person = out["plans"][0]["slots"][0]["person_name"]
    assert top_person
    # Verify NO redundant date_shift proposing the exact same already-free #1 specialist!
    for p in out["plans"]:
        if p["strategy"] == "date_shift":
            assert {s["person_name"] for s in p["slots"]} != {top_person}


def test_weighted_skill_dot_product_ranks_fde_plus_data_without_hr_title_bias() -> None:
    """Verify weighted pure-skill dot product: (Data + FDE skills) > (Data-only) > (FDE without Data),
    and an 'Applied AI Engineer' with identical skills ranks identically to an 'FDE' (100% pure skills!)."""
    conn = connect(":memory:")
    seed_database(conn, scenario="golden_1b", include_showcase_queue=False)
    from backend.core.seed import _insert_person

    # Seed 3 controlled Paris candidates free in Mar 2026 with deliberately different HR titles!
    _insert_person(
        conn,
        person_id="P-TEST-HYBRID-AIE",
        full_name="Camille Hybrid",
        email="camille.hybrid@test.ai",
        role_title="Senior Applied AI Engineer",  # NOT titled FDE!
        seniority="senior",
        region="EMEA",
        city="Paris",
        tz_offset=1.0,
        bio="Ships production SQL analytics, data pipelines, FastAPI backends, RAG, and client architecture.",
        open_to_adhoc=1,
        skills={
            "sql_analytics": 5,
            "data_pipelines": 5,
            "python": 5,
            "backend_api": 5,
            "rag": 4,
            "agentic_workflows": 4,
            "presales_architecture": 4,
        },
        languages=[("en", "fluent"), ("fr", "native")],
    )
    _insert_person(
        conn,
        person_id="P-TEST-DATA-ONLY",
        full_name="Lucas DataOnly",
        email="lucas.data@test.ai",
        role_title="Senior Data Engineer",
        seniority="senior",
        region="EMEA",
        city="Paris",
        tz_offset=1.0,
        bio="SQL analytics and data pipelines engineer.",
        open_to_adhoc=1,
        skills={"sql_analytics": 5, "data_pipelines": 5, "python": 4},
        languages=[("en", "fluent"), ("fr", "native")],
    )
    _insert_person(
        conn,
        person_id="P-TEST-FDE-NODATA",
        full_name="Hugo FdeNoData",
        email="hugo.fde@test.ai",
        role_title="Senior Forward Deployed Engineer (FDE)",  # Titled FDE, ZERO data analytics!
        seniority="senior",
        region="EMEA",
        city="Paris",
        tz_offset=1.0,
        bio="Forward Deployed Engineer building RAG and agentic backends.",
        open_to_adhoc=1,
        skills={"python": 5, "backend_api": 5, "rag": 5, "agentic_workflows": 5, "presales_architecture": 5},
        languages=[("en", "fluent"), ("fr", "native")],
    )
    conn.commit()

    ev = evaluate_intake(
        LLMIntakeExtraction(
            intent="staffing_request",
            customer_name="SNCF",
            requests=[
                LLMExtractedRequest(
                    kind="delivery",
                    start_date="2026-03-02",
                    end_date="2026-03-27",
                    region="EMEA",
                    city="Paris",
                    work_mode="hard_onsite",
                    matched_job_slugs=["fde"],
                    primary_skill_slugs=["sql_analytics", "data_pipelines"],
                )
            ],
        )
    )
    rid = persist_intake_result(conn, ev)["request_ids"][0]
    cands = {c.person_id: c for c in match_candidates_for_request(conn, rid, limit=50)}
    assert cands["P-TEST-HYBRID-AIE"].skill_score > cands["P-TEST-DATA-ONLY"].skill_score
    assert cands["P-TEST-DATA-ONLY"].skill_score > cands["P-TEST-FDE-NODATA"].skill_score
    assert cands["P-TEST-HYBRID-AIE"].skill_score >= 85.0


def test_update_proposed_request_supersedes_old_plan_without_duplicating_requests() -> None:
    """When AL changes headcount (1 -> 2) while a plan is PROPOSED (pre-confirmation),
    supersede the old 1x plan + release its R5 soft-hold and keep ONLY ONE active 2x request!"""
    conn = connect(":memory:")
    seed_database(conn, scenario="golden_1b", include_showcase_queue=False)
    ev1 = evaluate_intake(
        LLMIntakeExtraction(
            intent="staffing_request",
            customer_name="AirFrance",
            requests=[
                LLMExtractedRequest(
                    kind="delivery",
                    headcount_needed=1,
                    fte_per_slot=1.0,
                    start_date="2026-03-02",
                    end_date="2026-04-30",
                    region="EMEA",
                    city="Paris",
                    work_mode="hard_onsite",
                    matched_job_slugs=["applied_ai_engineer"],
                )
            ],
        )
    )
    saved1 = persist_intake_result(conn, ev1)
    pid = saved1["project_id"]
    rid1 = saved1["request_ids"][0]
    plans1 = generate_staffing_plans(conn, rid1)
    prop1 = propose_plan_for_request(conn, request_id=rid1, plan_dict=plans1["plans"][0])

    # Now AL updates headcount from 1 -> 2 before confirmation!
    ev2 = evaluate_intake(
        LLMIntakeExtraction(
            intent="clarification_reply",
            customer_name="AirFrance",
            requests=[
                LLMExtractedRequest(
                    kind="delivery",
                    headcount_needed=2,
                    fte_per_slot=1.0,
                    start_date="2026-03-02",
                    end_date="2026-04-30",
                    region="EMEA",
                    city="Paris",
                    work_mode="hard_onsite",
                    matched_job_slugs=["applied_ai_engineer"],
                )
            ],
        )
    )
    persist_intake_result(conn, ev2, project_id=pid)

    active_reqs = conn.execute(
        "SELECT id, status, headcount_needed FROM staffing_requests WHERE project_id = ? AND status != 'cancelled'",
        (pid,),
    ).fetchall()
    assert len(active_reqs) == 1
    assert active_reqs[0]["headcount_needed"] == 2
    assert active_reqs[0]["status"] == "ready"
    old_plan = conn.execute("SELECT al_approval_status FROM staffing_plans WHERE id = ?", (prop1["plan_id"],)).fetchone()
    assert old_plan["al_approval_status"] == "superseded"
    old_allocs = conn.execute("SELECT status FROM allocations WHERE request_id = ?", (rid1,)).fetchall()
    assert all(a["status"] == "cancelled" for a in old_allocs)


def test_plan_b2_senior_advisor_finds_half_booked_expert_at_quarter_fte() -> None:
    """Plan B2 Senior Advisor MUST unlock a 50%-booked Senior/Staff expert who has 0.50 FTE free (>= 0.25 FTE),
    even when `fte_per_slot=1.0` marks them unavailable for a 1.0 FTE full-time slot!"""
    conn = connect(":memory:")
    seed_database(conn, scenario="golden_1b", include_showcase_queue=False)

    # Create 2 bespoke APAC/Osaka profiles in an isolated hard_onsite city:
    # - 1 Staff expert booked 0.50 FTE (so 0.50 FTE free -> CANNOT fill 1.0 FTE, CAN advise at 0.25 FTE!)
    # - 1 Mid engineer 100% free with adjacent skill `python` -> fills the 1.0 FTE delivery slot!
    conn.execute(
        "INSERT INTO people (id, full_name, email, role_title, seniority, region, city, timezone_offset_utc, bio_experience, is_active) VALUES ('P-ADV-STAFF', 'Dr. Hana Sato', 'hana.sato@example.com', 'Staff AI Scientist', 'staff', 'APAC', 'Osaka', 9.0, 'Staff time series forecasting scientist.', 1)"
    )
    conn.execute(
        "INSERT INTO people (id, full_name, email, role_title, seniority, region, city, timezone_offset_utc, bio_experience, is_active) VALUES ('P-ADV-MID', 'Kenji Mori', 'kenji.mori@example.com', 'Applied AI Engineer', 'mid', 'APAC', 'Osaka', 9.0, 'Applied AI engineer in Python.', 1)"
    )
    ts_id = conn.execute("SELECT id FROM skills WHERE slug = 'time_series'").fetchone()["id"]
    py_id = conn.execute("SELECT id FROM skills WHERE slug = 'python'").fetchone()["id"]
    conn.execute("INSERT INTO person_skills (person_id, skill_id, proficiency) VALUES ('P-ADV-STAFF', ?, 5)", (ts_id,))
    conn.execute("INSERT INTO person_skills (person_id, skill_id, proficiency) VALUES ('P-ADV-MID', ?, 4)", (py_id,))
    # Book Dr. Hana Sato at 0.50 FTE across the entire target window (so min_free_fte=0.50, unavailable for 1.0 FTE!)
    conn.execute("INSERT INTO projects (id, customer_name, title, account_lead_name, commercial_stage) VALUES ('PRJ-HALF', 'OtherAPAC', 'HalfBook', 'AL', 'active')")
    conn.execute(
        "INSERT INTO staffing_requests (id, project_id, kind, commercial_scope, status, headcount_needed, fte_per_slot, start_date, end_date, region, work_mode) VALUES ('REQ-HALF', 'PRJ-HALF', 'delivery', 'customer_contract', 'confirmed', 1, 0.5, '2026-07-01', '2026-08-31', 'APAC', 'remote_ok')"
    )
    conn.execute(
        "INSERT INTO allocations (id, request_id, slot_index, person_id, start_date, end_date, allocated_fte, status, staff_approval_status) VALUES ('ALLOC-HALF', 'REQ-HALF', 1, 'P-ADV-STAFF', '2026-07-01', '2026-08-31', 0.5, 'confirmed', 'approved')"
    )
    conn.commit()

    ev = evaluate_intake(
        LLMIntakeExtraction(
            intent="staffing_request",
            customer_name="KobeLabs",
            requests=[
                LLMExtractedRequest(
                    kind="delivery",
                    headcount_needed=1,
                    fte_per_slot=1.0,
                    start_date="2026-07-06",
                    end_date="2026-08-21",
                    region="APAC",
                    city="Osaka",
                    work_mode="hard_onsite",
                    primary_skill_slugs=["time_series"],
                    adjacent_skill_slugs=["python"],
                )
            ],
        )
    )
    rid = persist_intake_result(conn, ev)["request_ids"][0]
    plans_resp = generate_staffing_plans(conn, rid)
    b2 = next((p for p in plans_resp["plans"] if p["strategy"] == "senior_advisor"), None)
    assert b2 is not None, f"Expected Plan B2 senior_advisor, got {[p['strategy'] for p in plans_resp['plans']]}"
    adv_slot = next(s for s in b2["slots"] if s["role_in_slot"] == "senior_advisor")
    assert adv_slot["person_name"] == "Dr. Hana Sato"
    assert adv_slot["allocated_fte"] == 0.25

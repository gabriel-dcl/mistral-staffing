"""Dedicated regression suite for P0.1 -> P0.7 domain, financial, coverage & cutover invariants.

Verifies:
- P0.1: Pre-sales phases (scoping/workshop) NEVER contaminate `projects.contract_start_date/end_date`
        or R8 `Contract Value / FTE` across confirm, PATCH, and T2 cutover mutations.
- P0.2: Unified `coverage.py` engine drives KPIs, partial cutover gaps, and status derivation consistently.
- P0.3: `get_unfilled_demand(month=...)` prorates by real working days in the target month and accounts for
        partial-slot coverage so short high-FTE needs never outrank full-month shortages.
- P0.4: Leadership dashboard API exposes distinct `staffed_headcount_on_contracts` and ranked `unfilled_demand.by_region`.
- P0.5: Mid-flight cutovers block impossible replacements, prevent `extend_end_date` from leaving uncovered tails
        marked `confirmed`, clamp mid-flight `shift_dates`, prevent blind `partial -> confirmed` flips on headcount
        reduction, and block historical double-counting on `confirm_plan`.
- P0.6: `confirm_plan` rejects stale proposed plans when headcount, dates, FTE, or intra-slot overlap constraints fail.
"""

from __future__ import annotations

import datetime as dt

import pytest

from backend.core.db import connect
from backend.core.exceptions import ConflictError, DomainValidationError
from backend.core.seed import seed_database
from backend.domains.analytics.kpis import (
    get_contract_staffing_kpis,
    get_leadership_dashboard_snapshot,
    get_unfilled_demand,
)
from backend.domains.intake.persistence import persist_intake_result
from backend.domains.intake.rules import evaluate_intake
from backend.domains.intake.schemas import LLMExtractedRequest, LLMIntakeExtraction
from backend.domains.staffing.coverage import evaluate_request_coverage
from backend.domains.staffing.cutover.rules import evaluate_change_of_plan
from backend.domains.staffing.cutover.schemas import (
    ActionParam,
    LLMChangeAction,
    LLMChangeOfPlanExtraction,
)
from backend.domains.staffing.cutover.service import (
    apply_cutover_change,
    assign_slot_replacement,
    describe_partial_cutover,
)
from backend.domains.staffing.plan_b import generate_staffing_plans
from backend.domains.staffing.plan_service import confirm_plan, propose_plan_for_request
from backend.domains.staffing.read_models import build_active_plan_dict
from backend.domains.staffing.request_patch_service import patch_staffing_request


def _make_scoping_plus_delivery_extraction() -> LLMIntakeExtraction:
    return LLMIntakeExtraction(
        intent="staffing_request",
        customer_name="PreSalesIsolationCorp",
        project_title="Forecasting Transformation",
        contract_value_usd=360_000.0,
        requests=[
            LLMExtractedRequest(
                kind="scoping",
                commercial_scope="pre_sales",
                headcount_needed=1,
                fte_per_slot=0.25,
                start_date="2026-02-16",
                end_date="2026-02-27",
                region="EMEA",
                work_mode="remote_ok",
                primary_skill_slugs=["time_series"],
            ),
            LLMExtractedRequest(
                kind="delivery",
                commercial_scope="customer_contract",
                preceded_by_index=0,
                headcount_needed=1,
                fte_per_slot=1.0,
                start_date="2026-03-01",
                end_date="2026-04-30",
                region="EMEA",
                work_mode="remote_ok",
                primary_skill_slugs=["time_series", "python"],
            ),
        ],
    )


def test_p01_presales_phases_never_contaminate_contract_bounds_or_financial_kpis() -> None:
    """Confirming, patching, or rescheduling a pre-sales scoping MUST NOT alter `contract_start_date` or Value/FTE."""
    conn = connect(":memory:")
    try:
        seed_database(conn, scenario="golden_1a", include_showcase_queue=False)
        saved = persist_intake_result(conn, evaluate_intake(_make_scoping_plus_delivery_extraction()))
        pid = saved["project_id"]
        req_scoping, req_delivery = saved["request_ids"]

        # 1. Confirm delivery first -> contract bounds must strictly equal Mar 1 -> Apr 30 (2.0 months)
        del_plan = generate_staffing_plans(conn, req_delivery)["plans"][0]
        p_del = propose_plan_for_request(conn, request_id=req_delivery, plan_dict=del_plan)
        confirm_plan(conn, plan_id=p_del["plan_id"], force_staff_approval=True)

        proj_before = conn.execute(
            "SELECT contract_start_date, contract_end_date FROM projects WHERE id = ?", (pid,)
        ).fetchone()
        assert proj_before["contract_start_date"] == "2026-03-01"
        assert proj_before["contract_end_date"] == "2026-04-30"
        kpi_before = get_contract_staffing_kpis(conn, month="2026-03")

        # 2. Confirm pre-sales scoping (Feb 16-27) -> contract bounds & financial KPI MUST stay bit-for-bit identical!
        sc_plan = generate_staffing_plans(conn, req_scoping)["plans"][0]
        p_sc = propose_plan_for_request(conn, request_id=req_scoping, plan_dict=sc_plan)
        confirm_plan(conn, plan_id=p_sc["plan_id"], force_staff_approval=True)

        proj_after_sc = conn.execute(
            "SELECT contract_start_date, contract_end_date FROM projects WHERE id = ?", (pid,)
        ).fetchone()
        assert proj_after_sc["contract_start_date"] == "2026-03-01"
        assert proj_after_sc["contract_end_date"] == "2026-04-30"
        kpi_after_sc = get_contract_staffing_kpis(conn, month="2026-03")
        assert kpi_after_sc["monthly_prorated_contract_value_usd"] == kpi_before["monthly_prorated_contract_value_usd"]
        assert kpi_after_sc["contract_value_per_fte_annual_usd"] == kpi_before["contract_value_per_fte_annual_usd"]

        # 3. Manual PATCH on an extra pre-sales workshop earlier in Feb -> still zero contamination!
        ws_ext = evaluate_intake(
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="PreSalesIsolationCorp",
                requests=[
                    LLMExtractedRequest(
                        kind="workshop",
                        commercial_scope="pre_sales",
                        headcount_needed=1,
                        fte_per_slot=0.0,
                        adhoc_hours=2.0,
                        start_date="2026-02-05",
                        end_date="2026-02-05",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag"],
                    )
                ],
            )
        )
        ws_saved = persist_intake_result(conn, ws_ext, project_id=pid)
        ws_req = next(r for r in ws_saved["request_ids"] if r not in (req_scoping, req_delivery))
        patch_staffing_request(conn, ws_req, {"start_date": "2026-02-02", "end_date": "2026-02-02"})
        proj_after_patch = conn.execute(
            "SELECT contract_start_date, contract_end_date FROM projects WHERE id = ?", (pid,)
        ).fetchone()
        assert proj_after_patch["contract_start_date"] == "2026-03-01"
        assert proj_after_patch["contract_end_date"] == "2026-04-30"
    finally:
        conn.close()


def test_p02_p03_unfilled_demand_prorates_duration_and_partial_slot_coverage() -> None:
    """Short 2-day high-FTE need MUST NOT outrank a full-month shortage; partial slots count only uncovered days."""
    conn = connect(":memory:")
    try:
        seed_database(conn, scenario="golden_1a", include_showcase_queue=False)

        # Region LATAM: short 2-working-day request (Mar 30-31) @ 2.0 FTE -> 4/22 = 0.18 prorated FTE!
        latam_ext = evaluate_intake(
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="ShortSprintLATAM",
                contract_value_usd=50_000.0,
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        commercial_scope="customer_contract",
                        headcount_needed=2,
                        fte_per_slot=1.0,
                        start_date="2026-03-30",
                        end_date="2026-03-31",
                        region="LATAM",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag"],
                    )
                ],
            )
        )
        persist_intake_result(conn, latam_ext)

        # Region NA: full-month request (Mar 1-31) @ 1.0 FTE -> 22/22 = 1.00 prorated FTE!
        na_ext = evaluate_intake(
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="FullMonthNA",
                contract_value_usd=300_000.0,
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        commercial_scope="customer_contract",
                        headcount_needed=1,
                        fte_per_slot=1.0,
                        start_date="2026-03-01",
                        end_date="2026-03-31",
                        region="NA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag"],
                    )
                ],
            )
        )
        persist_intake_result(conn, na_ext)

        # Region EMEA: 1.0 FTE full month (Mar 1-31), half covered Mar 1-15 (10 wds) + uncovered Mar 16-31 (12 wds) -> 12/22 = 0.55 FTE!
        emea_ext = evaluate_intake(
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="HalfCoveredEMEA",
                contract_value_usd=200_000.0,
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        commercial_scope="customer_contract",
                        headcount_needed=1,
                        fte_per_slot=1.0,
                        start_date="2026-03-01",
                        end_date="2026-03-31",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["time_series"],
                    )
                ],
            )
        )
        emea_saved = persist_intake_result(conn, emea_ext)
        emea_rid = emea_saved["request_ids"][0]
        # Confirm first half only (Mar 1-15) -> mark partial
        conn.execute(
            """
            INSERT INTO allocations (
                id, request_id, slot_index, person_id, start_date, end_date,
                allocated_fte, role_in_slot, status, staff_approval_status
            ) VALUES ('ALLOC-HALF-1', ?, 1, 'P-ALICE', '2026-03-01', '2026-03-15', 1.0, 'primary', 'completed', 'approved')
            """,
            (emea_rid,),
        )
        conn.execute("UPDATE staffing_requests SET status = 'partial' WHERE id = ?", (emea_rid,))

        unfilled = get_unfilled_demand(conn, month="2026-03")
        ranked_regions = [r["region"] for r in unfilled["by_region"]]
        assert ranked_regions == ["NA", "EMEA", "LATAM"], f"Expected NA > EMEA > LATAM, got {unfilled['by_region']}"

        by_reg = {r["region"]: r["unfilled_fte"] for r in unfilled["by_region"]}
        assert by_reg["NA"] == 1.0
        assert by_reg["EMEA"] == 0.55  # 12/22 working days uncovered
        assert by_reg["LATAM"] == 0.18  # 2 slots * 2 wds / 22 = 4/22 = 0.18

        # Unified coverage engine agrees with KPI engine to the hundredth!
        cov_emea = evaluate_request_coverage(
            conn, emea_rid, window_start=dt.date(2026, 3, 1), window_end=dt.date(2026, 3, 31)
        )
        assert cov_emea.prorated_open_fte == 0.55
        assert len(cov_emea.gaps) == 1
        assert cov_emea.gaps[0].start_date == "2026-03-16"
        assert cov_emea.gaps[0].end_date == "2026-03-31"
    finally:
        conn.close()


def test_p04_leadership_dashboard_exposes_distinct_headcount_and_ranked_unfilled_regions() -> None:
    conn = connect(":memory:")
    try:
        seed_database(conn, scenario="golden_1b", include_showcase_queue=True)
        snap = get_leadership_dashboard_snapshot(conn, month="2026-03")
        assert snap["staffing_kpis"]["staffed_headcount_on_contracts"] == 308
        assert all("staffed_headcount" in r for r in snap["staffing_kpis"]["by_region"])
        regions = snap["unfilled_demand"]["by_region"]
        assert len(regions) >= 2
        assert regions[0]["region"] == "APAC"
        assert regions[0]["unfilled_fte"] == 2.0
        assert regions[1]["region"] == "EMEA"
        assert regions[1]["unfilled_fte"] == 0.77  # REQ-CUST-Y Mar 5-27 = 17/22 working days
    finally:
        conn.close()


def test_p05_extend_end_date_without_capacity_transitions_to_partial_and_surfaces_gap() -> None:
    """When extending a confirmed delivery hits a PTO/booking conflict on the tail, status MUST become `partial`."""
    conn = connect(":memory:")
    try:
        seed_database(conn, scenario="golden_1a", include_showcase_queue=False)
        saved = persist_intake_result(
            conn,
            evaluate_intake(
                LLMIntakeExtraction(
                    intent="staffing_request",
                    customer_name="ExtendConflictCo",
                    contract_value_usd=250_000.0,
                    requests=[
                        LLMExtractedRequest(
                            kind="delivery",
                            commercial_scope="customer_contract",
                            headcount_needed=1,
                            fte_per_slot=1.0,
                            start_date="2026-03-02",
                            end_date="2026-04-30",
                            region="EMEA",
                            work_mode="remote_ok",
                            primary_skill_slugs=["time_series", "python"],
                        )
                    ],
                )
            ),
        )
        pid = saved["project_id"]
        rid = saved["request_ids"][0]
        plan = generate_staffing_plans(conn, rid)["plans"][0]
        prop = propose_plan_for_request(conn, request_id=rid, plan_dict=plan)
        confirm_plan(conn, plan_id=prop["plan_id"], force_staff_approval=True)

        staffed_pid = str(plan["slots"][0]["person_id"])
        # Block staffed specialist on May 1-29 with PTO so tail extension cannot extend them!
        conn.execute(
            "INSERT INTO time_off (id, person_id, start_date, end_date, fte_unavailable, reason) VALUES ('TO-EXT-BLK', ?, '2026-05-01', '2026-05-29', 1.0, 'pto')",
            (staffed_pid,),
        )

        active = build_active_plan_dict(conn, pid)
        ev = evaluate_change_of_plan(
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="extend_end_date",
                        target_req_id=rid,
                        params=[ActionParam(key="new_end_date", value="2026-05-29")],
                    )
                ],
            ),
            active_plan=active,
            reference_date=dt.date(2026, 3, 20),
        )
        apply_cutover_change(conn, project_id=pid, evaluated=ev, reference_date=dt.date(2026, 3, 20))

        req_after = conn.execute("SELECT status, end_date FROM staffing_requests WHERE id = ?", (rid,)).fetchone()
        assert req_after["end_date"] == "2026-05-29"
        assert req_after["status"] == "partial", "Uncovered extension tail MUST transition request to `partial`!"

        pc = describe_partial_cutover(conn, rid)
        assert pc is not None
        assert pc["slot_index"] == 1
        assert pc["cutover_date"] == "2026-05-01"
        assert pc["end_date"] == "2026-05-29"
        assert pc["reason"] == "extension_gap"
    finally:
        conn.close()


def test_p05_midflight_shift_and_invalid_replacement_and_partial_hc_drop_guards() -> None:
    """Verify mid-flight shift clamping, invalid replacement guards, and partial HC-reduction safety."""
    conn = connect(":memory:")
    try:
        seed_database(conn, scenario="golden_1a", include_showcase_queue=False)
        saved = persist_intake_result(
            conn,
            evaluate_intake(
                LLMIntakeExtraction(
                    intent="staffing_request",
                    customer_name="MidflightGuardsCo",
                    contract_value_usd=350_000.0,
                    requests=[
                        LLMExtractedRequest(
                            kind="delivery",
                            commercial_scope="customer_contract",
                            headcount_needed=2,
                            fte_per_slot=1.0,
                            start_date="2026-03-02",
                            end_date="2026-04-30",
                            region="EMEA",
                            work_mode="remote_ok",
                            primary_skill_slugs=["time_series", "python"],
                        )
                    ],
                )
            ),
        )
        pid = saved["project_id"]
        rid = saved["request_ids"][0]
        plan = generate_staffing_plans(conn, rid)["plans"][0]
        prop = propose_plan_for_request(conn, request_id=rid, plan_dict=plan)
        confirm_plan(conn, plan_id=prop["plan_id"], force_staff_approval=True)

        # 1. Mid-flight shift_dates (Mar 20) trying to push start_date forward to Apr 1 -> clamped to Mar 2!
        active = build_active_plan_dict(conn, pid)
        ev_shift = evaluate_change_of_plan(
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="shift_dates",
                        target_req_id=rid,
                        params=[
                            ActionParam(key="new_start_date", value="2026-04-01"),
                            ActionParam(key="new_end_date", value="2026-05-15"),
                        ],
                    )
                ],
            ),
            active_plan=active,
            reference_date=dt.date(2026, 3, 20),
        )
        apply_cutover_change(conn, project_id=pid, evaluated=ev_shift, reference_date=dt.date(2026, 3, 20))
        req_s = conn.execute("SELECT start_date, end_date FROM staffing_requests WHERE id = ?", (rid,)).fetchone()
        assert req_s["start_date"] == "2026-03-02", "Mid-flight shift MUST NOT erase worked past start_date!"
        assert req_s["end_date"] == "2026-05-15"

        # 2. Replace Slot 1 mid-flight -> Slot 1 has completed (Mar 2-31) + released (Apr 1-May 15)
        slot1_name = str(plan["slots"][0]["person_name"])
        ev_rep = evaluate_change_of_plan(
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="replace_specialist",
                        target_req_id=rid,
                        params=[
                            ActionParam(key="target_person_name", value=slot1_name),
                            ActionParam(key="effective_date", value="2026-04-01"),
                        ],
                    )
                ],
            ),
            active_plan=build_active_plan_dict(conn, pid),
            reference_date=dt.date(2026, 3, 25),
        )
        apply_cutover_change(conn, project_id=pid, evaluated=ev_rep, reference_date=dt.date(2026, 3, 25))

        # 2a. Out-of-range slot_index (slot 3 > hc 2) MUST be rejected
        with pytest.raises(DomainValidationError, match="headcount_needed"):
            assign_slot_replacement(
                conn,
                request_id=rid,
                slot_index=3,
                person_id="P-ELENA",
                start_date="2026-04-01",
                end_date="2026-05-15",
                allocated_fte=1.0,
            )

        # 2b. Replacement overlapping frozen `completed` past (Mar 20 -> May 15 overlaps Mar 2-31!) MUST be blocked
        with pytest.raises(ConflictError, match="completed"):
            assign_slot_replacement(
                conn,
                request_id=rid,
                slot_index=1,
                person_id="P-ELENA",
                start_date="2026-03-20",
                end_date="2026-05-15",
                allocated_fte=1.0,
            )

        # 2c. Headcount drop (2 -> 1, releasing Slot 2) while Slot 1 is STILL uncovered -> MUST STAY `partial`!
        ev_hc = evaluate_change_of_plan(
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="change_headcount",
                        target_req_id=rid,
                        params=[
                            ActionParam(key="new_headcount", value="1"),
                            ActionParam(key="effective_date", value="2026-04-01"),
                        ],
                    )
                ],
            ),
            active_plan=build_active_plan_dict(conn, pid),
            reference_date=dt.date(2026, 3, 25),
        )
        apply_cutover_change(conn, project_id=pid, evaluated=ev_hc, reference_date=dt.date(2026, 3, 25))
        st_after_drop = str(conn.execute("SELECT status FROM staffing_requests WHERE id = ?", (rid,)).fetchone()["status"])
        assert st_after_drop == "partial", "Dropping slot #2 must NOT mark request confirmed while slot #1 has a gap!"
    finally:
        conn.close()


def test_p05_p06_confirm_plan_blocks_stale_specs_and_historical_double_counting() -> None:
    """`confirm_plan` MUST reject stale headcount/dates/FTE plans AND plans overlapping frozen mid-flight history."""
    conn = connect(":memory:")
    try:
        seed_database(conn, scenario="golden_1a", include_showcase_queue=False)
        saved = persist_intake_result(
            conn,
            evaluate_intake(
                LLMIntakeExtraction(
                    intent="staffing_request",
                    customer_name="StaleGuardCo",
                    contract_value_usd=200_000.0,
                    requests=[
                        LLMExtractedRequest(
                            kind="delivery",
                            commercial_scope="customer_contract",
                            headcount_needed=1,
                            fte_per_slot=0.5,
                            start_date="2026-03-02",
                            end_date="2026-04-30",
                            region="EMEA",
                            work_mode="remote_ok",
                            primary_skill_slugs=["time_series", "python"],
                        )
                    ],
                )
            ),
        )
        rid = saved["request_ids"][0]
        plan_05 = generate_staffing_plans(conn, rid)["plans"][0]
        prop = propose_plan_for_request(conn, request_id=rid, plan_dict=plan_05)

        # 1. Simulate stale headcount drift (request now needs 2 slots, plan only proposes 1) -> BLOCKED!
        conn.execute("UPDATE staffing_requests SET headcount_needed = 2 WHERE id = ?", (rid,))
        with pytest.raises(ConflictError, match="Stale or incomplete plan"):
            confirm_plan(conn, plan_id=prop["plan_id"], force_staff_approval=True)
        conn.execute("UPDATE staffing_requests SET headcount_needed = 1 WHERE id = ?", (rid,))

        # 2. Simulate stale FTE drift (request now needs 1.0 FTE, plan only proposes 0.5 FTE) -> BLOCKED!
        conn.execute("UPDATE staffing_requests SET fte_per_slot = 1.0 WHERE id = ?", (rid,))
        with pytest.raises(ConflictError, match="FTE"):
            confirm_plan(conn, plan_id=prop["plan_id"], force_staff_approval=True)
        conn.execute("UPDATE staffing_requests SET fte_per_slot = 0.5 WHERE id = ?", (rid,))

        # 3. Simulate stale dates drift (request extended to May 29, plan ends Apr 30) -> BLOCKED!
        conn.execute("UPDATE staffing_requests SET end_date = '2026-05-29' WHERE id = ?", (rid,))
        with pytest.raises(ConflictError, match="Stale or incomplete plan"):
            confirm_plan(conn, plan_id=prop["plan_id"], force_staff_approval=True)
        conn.execute("UPDATE staffing_requests SET end_date = '2026-04-30' WHERE id = ?", (rid,))

        # 4. Valid confirmation succeeds cleanly!
        conf1 = confirm_plan(conn, plan_id=prop["plan_id"], force_staff_approval=True)
        assert conf1["status"] == "confirmed"

        # 5. Proposing a NEW full-window plan (Mar 2 -> Apr 30) and confirming mid-flight (Mar 20)
        #    MUST be blocked to prevent R7 historical double-counting over Mar 2 -> Mar 19!
        plan_2 = generate_staffing_plans(conn, rid)["plans"][0]
        prop_2 = propose_plan_for_request(conn, request_id=rid, plan_dict=plan_2)
        with pytest.raises(ConflictError, match="double-counting"):
            confirm_plan(
                conn,
                plan_id=prop_2["plan_id"],
                force_staff_approval=True,
                reference_date=dt.date(2026, 3, 20),
            )
    finally:
        conn.close()

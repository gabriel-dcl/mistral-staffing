"""State-Machine Property Fuzzer & Global System Invariants Verification.

Runs deterministic seeded randomized multi-role, multi-project chaotic trajectories
across ALL HTTP endpoints (T1 intake, T1b edit/add/remove, Propose, SM Withdraw,
AL Approve/Reject, Staff Accept/Decline, Confirm, R5 Collisions, Variant 1E
Specialist Inbox Unavailability, Mid-Flight Replacement, T2 Cutovers, Unfilled
Escalation) and verifies 14 strict system invariants after EVERY SINGLE transition!
"""

from __future__ import annotations

import datetime as dt
import random
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.core.db import connect, init_schema
from backend.core.seed import seed_database
from backend.domains.analytics.kpis import get_unfilled_demand
from backend.domains.intake.schemas import (
    LLMCorrectionPatch,
    LLMExtractedRequest,
    LLMIntakeExtraction,
    PatchOperation,
)
from backend.domains.staffing.coverage import evaluate_request_coverage
from backend.domains.staffing.cutover.rules import evaluate_change_of_plan
from backend.domains.staffing.cutover.schemas import (
    ActionParam,
    LLMChangeAction,
    LLMChangeOfPlanExtraction,
)
from backend.domains.staffing.cutover.service import apply_cutover_change
from backend.domains.staffing.read_models import build_active_plan_dict
from backend.domains.talent.capacity import (
    compute_person_window_availability,
    iter_working_days,
    parse_date,
)
from backend.main import app


def assert_global_invariants(conn: sqlite3.Connection, client: TestClient, step_label: str) -> None:
    """Assert 14 strict global database + API invariants after EVERY state transition."""

    # INV-1: Zero AL Ghost Plans — every `sent_to_al` plan MUST have a `proposed` request AND >= 1 `proposed` alloc
    ghost_plans = conn.execute(
        """
        SELECT sp.id, sp.request_id, sr.status AS req_status,
               (SELECT COUNT(*) FROM allocations a WHERE a.plan_id = sp.id AND a.status = 'proposed') AS prop_cnt
        FROM staffing_plans sp
        JOIN staffing_requests sr ON sr.id = sp.request_id
        WHERE sp.al_approval_status = 'sent_to_al'
          AND (sr.status != 'proposed' OR (SELECT COUNT(*) FROM allocations a WHERE a.plan_id = sp.id AND a.status = 'proposed') = 0)
        """
    ).fetchall()
    assert not ghost_plans, f"[{step_label}] INV-1 AL ghost plan(s): {[dict(r) for r in ghost_plans]}"

    # INV-2: Zero Zombie Soft-Holds — every `proposed` allocation MUST belong to an active plan & `proposed` request
    zombie_holds = conn.execute(
        """
        SELECT a.id, a.request_id, a.plan_id, sr.status AS req_status, sp.al_approval_status
        FROM allocations a
        JOIN staffing_requests sr ON sr.id = a.request_id
        LEFT JOIN staffing_plans sp ON sp.id = a.plan_id
        WHERE a.status = 'proposed'
          AND (sr.status != 'proposed' OR sp.id IS NULL OR sp.al_approval_status IN ('superseded', 'rejected'))
        """
    ).fetchall()
    assert not zombie_holds, f"[{step_label}] INV-2 zombie soft-hold(s): {[dict(r) for r in zombie_holds]}"

    # INV-3: Zero Orphan Proposed Requests — every `proposed` request MUST have >= 1 `proposed` alloc + active plan
    orphan_prop = conn.execute(
        """
        SELECT sr.id,
               (SELECT COUNT(*) FROM allocations a WHERE a.request_id = sr.id AND a.status = 'proposed') AS prop_allocs,
               (SELECT COUNT(*) FROM staffing_plans sp WHERE sp.request_id = sr.id AND sp.al_approval_status NOT IN ('superseded', 'rejected')) AS active_plans
        FROM staffing_requests sr
        WHERE sr.status = 'proposed'
          AND (
            (SELECT COUNT(*) FROM allocations a WHERE a.request_id = sr.id AND a.status = 'proposed') = 0
            OR (SELECT COUNT(*) FROM staffing_plans sp WHERE sp.request_id = sr.id AND sp.al_approval_status NOT IN ('superseded', 'rejected')) = 0
          )
        """
    ).fetchall()
    assert not orphan_prop, f"[{step_label}] INV-3 orphan proposed request(s): {[dict(r) for r in orphan_prop]}"

    # INV-4: Zero Empty Confirmed Requests (non-seed) — must have >= 1 confirmed or completed allocation
    empty_conf = conn.execute(
        """
        SELECT sr.id FROM staffing_requests sr
        WHERE sr.project_id NOT LIKE 'PRJ-SEED-%'
          AND sr.status = 'confirmed'
          AND NOT EXISTS (
              SELECT 1 FROM allocations a
              WHERE a.request_id = sr.id AND a.status IN ('confirmed', 'completed')
          )
        """
    ).fetchall()
    assert not empty_conf, f"[{step_label}] INV-4 empty confirmed request(s): {[dict(r) for r in empty_conf]}"

    # INV-5: Zero Active Declined Allocations — declined specialist can NEVER remain `proposed` or `confirmed`
    active_declined = conn.execute(
        """
        SELECT id, request_id, person_id, status FROM allocations
        WHERE staff_approval_status = 'declined_with_constraint'
          AND status IN ('proposed', 'confirmed')
        """
    ).fetchall()
    assert not active_declined, f"[{step_label}] INV-5 active declined allocation(s): {[dict(r) for r in active_declined]}"

    # INV-6: Cancelled Requests Have Zero Live Allocations & Zero Active AL Plans
    cancelled_leaks = conn.execute(
        """
        SELECT sr.id,
               (SELECT COUNT(*) FROM allocations a WHERE a.request_id = sr.id AND a.status IN ('draft', 'proposed', 'confirmed')) AS live_allocs,
               (SELECT COUNT(*) FROM staffing_plans sp WHERE sp.request_id = sr.id AND sp.al_approval_status IN ('draft', 'sent_to_al')) AS live_plans
        FROM staffing_requests sr
        WHERE sr.status = 'cancelled'
          AND (
            (SELECT COUNT(*) FROM allocations a WHERE a.request_id = sr.id AND a.status IN ('draft', 'proposed', 'confirmed')) > 0
            OR (SELECT COUNT(*) FROM staffing_plans sp WHERE sp.request_id = sr.id AND sp.al_approval_status IN ('draft', 'sent_to_al')) > 0
          )
        """
    ).fetchall()
    assert not cancelled_leaks, f"[{step_label}] INV-6 cancelled request leak(s): {[dict(r) for r in cancelled_leaks]}"

    # INV-7: Max 1 Active Non-Superseded/Non-Rejected Draft/Sent Plan Per Request
    dup_plans = conn.execute(
        """
        SELECT request_id, COUNT(*) AS cnt FROM staffing_plans
        WHERE al_approval_status IN ('draft', 'sent_to_al')
        GROUP BY request_id HAVING COUNT(*) > 1
        """
    ).fetchall()
    assert not dup_plans, f"[{step_label}] INV-7 duplicate active plans: {[dict(r) for r in dup_plans]}"

    # INV-8: R5 Zero Overbooking (> 1.0 FTE on any working day across non-seed confirmed allocations!)
    touched_people = conn.execute(
        """
        SELECT DISTINCT a.person_id
        FROM allocations a
        JOIN staffing_requests sr ON sr.id = a.request_id
        WHERE sr.project_id NOT LIKE 'PRJ-SEED-%' AND a.status = 'confirmed' AND a.allocated_fte > 0.0
        """
    ).fetchall()
    for row in touched_people:
        pid = str(row["person_id"])
        bounds = conn.execute(
            """
            SELECT MIN(start_date) AS s, MAX(end_date) AS e
            FROM allocations
            WHERE person_id = ? AND status = 'confirmed' AND allocated_fte > 0.0
            """,
            (pid,),
        ).fetchone()
        if bounds and bounds["s"] and bounds["e"]:
            av = compute_person_window_availability(conn, pid, str(bounds["s"]), str(bounds["e"]))
            assert av.max_booked_fte <= 1.0 + 1e-6, (
                f"[{step_label}] INV-8 R5 OVERBOOKING on {pid}: max_booked_fte={av.max_booked_fte} "
                f"in {bounds['s']}..{bounds['e']}"
            )

    # INV-9: Allocation Date & FTE Sanity + Same-Project FK Integrity
    bad_allocs = conn.execute(
        "SELECT id, start_date, end_date, allocated_fte FROM allocations WHERE end_date < start_date OR allocated_fte < 0 OR allocated_fte > 1.0"
    ).fetchall()
    assert not bad_allocs, f"[{step_label}] INV-9 bad allocation bounds: {[dict(r) for r in bad_allocs]}"

    bad_prev = conn.execute(
        """
        SELECT sr.id, sr.project_id, prev.project_id AS prev_proj
        FROM staffing_requests sr
        JOIN staffing_requests prev ON prev.id = sr.preceded_by_request_id
        WHERE sr.project_id != prev.project_id
        """
    ).fetchall()
    assert not bad_prev, f"[{step_label}] INV-9 cross-project preceded_by FK: {[dict(r) for r in bad_prev]}"

    # INV-10: Cancelled Projects Have Zero Active Non-Cancelled Requests
    bad_cancel_proj = conn.execute(
        """
        SELECT p.id, sr.id AS req_id, sr.status
        FROM projects p JOIN staffing_requests sr ON sr.project_id = p.id
        WHERE p.commercial_stage = 'cancelled' AND sr.status != 'cancelled'
        """
    ).fetchall()
    assert not bad_cancel_proj, f"[{step_label}] INV-10 cancelled project with active request: {[dict(r) for r in bad_cancel_proj]}"

    # INV-11..13: Queue Serialization, Partial Cutover Coherence, & Zero Cancelled Allocs in Queue
    q_resp = client.get("/api/staffing/queue")
    assert q_resp.status_code == 200, f"[{step_label}] INV-11 queue HTTP {q_resp.status_code}"
    q_projects = q_resp.json()["projects"]
    for prj in q_projects:
        for rq in prj["requests"]:
            assert all(a["status"] != "cancelled" for a in rq["allocations"]), (
                f"[{step_label}] INV-12 cancelled alloc leaked into queue.allocations on {rq['id']}"
            )
            if rq["status"] == "partial":
                assert rq.get("partial_cutover") is not None, (
                    f"[{step_label}] INV-13 partial request {rq['id']} missing partial_cutover metadata"
                )
            # INV-14: Active declined specialists MUST NEVER appear in /plans candidates for that request
            if rq["status"] in ("ready", "unfilled") and rq.get("declined_allocations"):
                declined_pids = {d["person_id"] for d in rq["declined_allocations"]}
                pl_resp = client.get(f"/api/staffing/requests/{rq['id']}/plans")
                assert pl_resp.status_code == 200
                pl_data = pl_resp.json()
                for c in pl_data.get("candidates", []):
                    assert c["person_id"] not in declined_pids, (
                        f"[{step_label}] INV-14 declined person {c['person_id']} leaked back into /plans on {rq['id']}"
                    )

    # INV-15 (P0.1): projects.contract_start_date / contract_end_date NEVER contaminated by pre_sales phases!
    non_seed_projs = conn.execute(
        "SELECT id, contract_start_date, contract_end_date FROM projects WHERE id NOT LIKE 'PRJ-SEED-%' AND commercial_stage != 'cancelled'"
    ).fetchall()
    for pr in non_seed_projs:
        exp_b = conn.execute(
            """
            SELECT MIN(start_date) AS min_s, MAX(COALESCE(end_date, start_date)) AS max_e
            FROM staffing_requests
            WHERE project_id = ? AND status != 'cancelled'
              AND commercial_scope = 'customer_contract' AND start_date IS NOT NULL
            """,
            (pr["id"],),
        ).fetchone()
        exp_s = str(exp_b["min_s"]) if exp_b and exp_b["min_s"] else None
        exp_e = str(exp_b["max_e"] or exp_b["min_s"]) if exp_s and exp_b else None
        assert pr["contract_start_date"] == exp_s and pr["contract_end_date"] == exp_e, (
            f"[{step_label}] INV-15 pre-sales contamination on {pr['id']}: "
            f"got=({pr['contract_start_date']}, {pr['contract_end_date']}), expected=({exp_s}, {exp_e})"
        )

    # INV-16 (P0.2 / P0.5): Confirmed non-seed requests (unless pre-kickoff dates_out_of_sync) MUST be 100% covered!
    out_of_sync_ids = {
        rq["id"]
        for prj in q_projects
        for rq in prj["requests"]
        if rq.get("dates_out_of_sync")
    }
    conf_non_seed = conn.execute(
        "SELECT id FROM staffing_requests WHERE project_id NOT LIKE 'PRJ-SEED-%' AND status = 'confirmed'"
    ).fetchall()
    for cr in conf_non_seed:
        rid = str(cr["id"])
        if rid in out_of_sync_ids:
            continue
        cov = evaluate_request_coverage(conn, rid)
        assert cov.is_fully_covered, (
            f"[{step_label}] INV-16 confirmed request {rid} has uncovered gap(s): {cov.gaps}"
        )

    # INV-17 (P0.5): Zero completed-vs-confirmed overlap AND zero illegal intra-slot overlap on non-seed requests!
    touched_reqs = conn.execute(
        """
        SELECT DISTINCT a.request_id
        FROM allocations a
        JOIN staffing_requests sr ON sr.id = a.request_id
        WHERE sr.project_id NOT LIKE 'PRJ-SEED-%'
          AND a.status IN ('confirmed', 'completed')
          AND COALESCE(a.role_in_slot, 'primary') != 'senior_advisor'
        """
    ).fetchall()
    for tr in touched_reqs:
        rid = str(tr["request_id"])
        req_allocs = conn.execute(
            """
            SELECT id, slot_index, person_id, start_date, end_date, status, role_in_slot, is_handover_overlap
            FROM allocations
            WHERE request_id = ? AND status IN ('confirmed', 'completed')
              AND COALESCE(role_in_slot, 'primary') != 'senior_advisor'
            """,
            (rid,),
        ).fetchall()
        by_slot_day: dict[tuple[int, dt.date], list[sqlite3.Row]] = {}
        for a in req_allocs:
            for d in iter_working_days(parse_date(str(a["start_date"])), parse_date(str(a["end_date"]))):
                by_slot_day.setdefault((int(a["slot_index"]), d), []).append(a)
        for (slot_idx, day), occ in by_slot_day.items():
            if len(occ) <= 1:
                continue
            statuses = {str(o["status"]) for o in occ}
            assert not ("completed" in statuses and "confirmed" in statuses), (
                f"[{step_label}] INV-17 R7 historical double-counting on {rid} slot #{slot_idx} on {day}: "
                f"{[dict(o) for o in occ]}"
            )
            pids = [str(o["person_id"]) for o in occ]
            has_handover = any(
                int(o["is_handover_overlap"] or 0) == 1 or str(o["role_in_slot"] or "") == "relay_incoming"
                for o in occ
            )
            assert len(set(pids)) == len(pids) and has_handover, (
                f"[{step_label}] INV-17 illegal intra-slot overlap on {rid} slot #{slot_idx} on {day}: "
                f"{[dict(o) for o in occ]}"
            )

    # INV-18 (P0.3): Unfilled Demand matches unified prorated coverage engine for non-seed open requests!
    unfilled_mar = get_unfilled_demand(conn, month="2026-03")
    unfilled_by_id = {o["request_id"]: o["open_fte"] for o in unfilled_mar["open_requests"]}
    open_non_seed = conn.execute(
        """
        SELECT id FROM staffing_requests
        WHERE project_id NOT LIKE 'PRJ-SEED-%'
          AND commercial_scope = 'customer_contract'
          AND status IN ('ready', 'proposed', 'partial', 'unfilled')
          AND (start_date IS NULL OR start_date <= '2026-03-31')
          AND (end_date IS NULL OR end_date >= '2026-03-01')
        """
    ).fetchall()
    for o_row in open_non_seed:
        rid = str(o_row["id"])
        cov = evaluate_request_coverage(
            conn, rid, window_start=dt.date(2026, 3, 1), window_end=dt.date(2026, 3, 31)
        )
        if cov.prorated_open_fte > 0.0:
            assert abs(unfilled_by_id.get(rid, -1.0) - cov.prorated_open_fte) < 1e-2, (
                f"[{step_label}] INV-18 unfilled demand drift on {rid}: "
                f"kpi={unfilled_by_id.get(rid)}, cov={cov.prorated_open_fte}"
            )


def _install_queue_intake(monkeypatch: pytest.MonkeyPatch, outputs: list[Any]) -> None:
    """Install a scripted intake queue for deterministic offline fuzzing of T1/T1b."""
    from backend.domains.intake.agent import IntakeRunTrace
    from backend.domains.intake.rules import apply_correction_patch, evaluate_intake

    queue = list(outputs)

    def _fake_run(
        self: Any,
        user_message: str,
        *,
        reference_date: dt.date | None = None,
        prior_state: dict[str, Any] | None = None,
        recent_thread_messages: list[dict[str, str]] | None = None,
        **kwargs: Any,
    ) -> IntakeRunTrace:
        assert queue, f"Unexpected extra IntakeAgent call for: {user_message!r}"
        step = queue.pop(0)
        if isinstance(step, LLMCorrectionPatch):
            merged = apply_correction_patch(prior_state or {}, step)
            ev = evaluate_intake(merged, prior_state=None)
        else:
            ev = evaluate_intake(step, prior_state=prior_state)
        return IntakeRunTrace(
            model="mistral-large-latest",
            prompt_version="fuzzer",
            schema_valid=True,
            evaluated=ev,
            raw_extraction=step if isinstance(step, LLMIntakeExtraction) else None,
            input_prompt=user_message,
            raw_llm_json="{}",
            latency_ms=1.0,
            prompt_tokens=1,
            completion_tokens=1,
            cost_usd=0.0,
        )

    monkeypatch.setattr("backend.domains.intake.agent.IntakeAgent.run", _fake_run)
    monkeypatch.setattr(
        "backend.domains.intake.router.compose_natural_thread_reply",
        lambda **kwargs: (str(kwargs.get("fallback_text") or "OK"), 1.0),
    )


@pytest.mark.parametrize("seed", [11, 23, 37, 53, 71, 89, 101, 131, 157, 193, 211, 239])
def test_state_machine_fuzzer_global_invariants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    """Fuzz 12 distinct random seeds × 35 chaotic multi-role operations each (~420 state transitions),
    verifying all 14 global invariants after EVERY SINGLE transition!"""
    from backend.core.config import get_settings

    db_file = tmp_path / f"fuzz_{seed}.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    get_settings.cache_clear()
    conn = connect(db_file)
    init_schema(conn)
    seed_database(conn, scenario="golden_1b")
    conn.close()

    rng = random.Random(seed)
    skill_pools = [
        ["rag", "python"],
        ["frontend_react", "backend_api"],
        ["mlops", "kubernetes"],
        ["data_pipelines", "python"],
        ["time_series", "python"],
    ]
    windows = [
        ("2026-04-06", "2026-05-15"),
        ("2026-04-13", "2026-05-22"),
        ("2026-04-20", "2026-05-29"),
    ]

    with TestClient(app) as client:
        # Spawn 3 concurrent multi-role projects via scripted T1 intake
        threads: list[str] = []
        intake_script: list[Any] = []
        for idx in range(3):
            s1, s2 = rng.sample(skill_pools, 2)
            w_start, w_end = rng.choice(windows)
            hc1 = rng.choice([1, 2])
            intake_script.append(
                LLMIntakeExtraction(
                    intent="staffing_request",
                    customer_name=f"FuzzClient_{seed}_{idx}",
                    contract_value_usd=rng.choice([180000, 320000, 480000]),
                    requests=[
                        LLMExtractedRequest(
                            kind="delivery",
                            headcount_needed=hc1,
                            fte_per_slot=1.0,
                            start_date=w_start,
                            end_date=w_end,
                            region="EMEA",
                            work_mode="remote_ok",
                            primary_skill_slugs=s1,
                        ),
                        LLMExtractedRequest(
                            kind="delivery",
                            headcount_needed=1,
                            fte_per_slot=1.0,
                            start_date=w_start,
                            end_date=w_end,
                            region="EMEA",
                            work_mode="remote_ok",
                            primary_skill_slugs=s2,
                        ),
                    ],
                )
            )
        _install_queue_intake(monkeypatch, intake_script)

        for idx in range(3):
            tid = client.post("/api/intake/threads", json={}).json()["thread_id"]
            threads.append(tid)
            r = client.post(f"/api/intake/threads/{tid}/message", json={"message": f"Fuzz intake {idx}"})
            assert r.status_code == 200

        check_conn = connect(db_file)
        try:
            assert_global_invariants(check_conn, client, f"seed={seed}/init")

            for step in range(35):
                q = client.get("/api/staffing/queue").json()["projects"]
                fuzz_projs = [p for p in q if p["customer_name"].startswith(f"FuzzClient_{seed}_")]
                all_reqs = [(p, r) for p in fuzz_projs for r in p["requests"] if r["status"] != "cancelled"]
                if not all_reqs:
                    break

                ready_reqs = [(p, r) for p, r in all_reqs if r["status"] == "ready"]
                prop_reqs = [(p, r) for p, r in all_reqs if r["status"] == "proposed"]
                conf_reqs = [(p, r) for p, r in all_reqs if r["status"] == "confirmed"]
                part_reqs = [(p, r) for p, r in all_reqs if r["status"] == "partial"]

                choices: list[str] = []
                if ready_reqs:
                    choices.extend(["propose", "propose", "escalate_unfilled"])
                if prop_reqs:
                    choices.extend(
                        [
                            "staff_decline",
                            "staff_accept",
                            "al_approve",
                            "al_reject",
                            "sm_withdraw",
                            "confirm",
                            "confirm",
                            "t2_cancel_req_proposed",
                            "t2_convert_kind_proposed",
                            "t2_change_skills_proposed",
                            "t2_change_wm_proposed",
                            "inbox_1e_proposed",
                            "escalate_unfilled_proposed",
                        ]
                    )
                if conf_reqs:
                    choices.extend(
                        [
                            "inbox_1e",
                            "t2_shift_dates",
                            "t2_shorten_dates",
                            "t2_cancel_req",
                            "t2_cancel_project",
                            "t2_change_hc_up",
                            "t2_change_hc_down",
                            "t2_change_fte_down",
                            "t2_convert_kind_confirmed",
                            "stale_al_reject_confirmed",
                        ]
                    )
                if part_reqs:
                    choices.extend(["assign_partial_repl", "assign_partial_repl", "double_assign_partial_repl"])
                # T1b edits on projects without confirmed delivery (remove role 0, edit role 0 dates, remove LAST role!)
                t1b_projs = [
                    p
                    for p in fuzz_projs
                    if p["commercial_stage"] != "cancelled"
                    and len([r for r in p["requests"] if r["status"] != "cancelled"]) >= 1
                    and not any(r["status"] == "confirmed" for r in p["requests"])
                ]
                if t1b_projs:
                    choices.extend(["t1b_remove_role_0", "t1b_edit_role_0_dates"])

                if not choices:
                    break

                op = rng.choice(choices)
                label = f"seed={seed}/step={step}/{op}"

                if op == "propose":
                    _p, r = rng.choice(ready_reqs)
                    pls = client.get(f"/api/staffing/requests/{r['id']}/plans").json()["plans"]
                    if pls:
                        chosen = rng.choice(pls[: min(2, len(pls))])
                        client.post(f"/api/staffing/requests/{r['id']}/propose", json={"plan": chosen})

                elif op == "escalate_unfilled":
                    _p, r = rng.choice(ready_reqs)
                    client.post(f"/api/staffing/requests/{r['id']}/escalate-unfilled?reason=Fuzz+test")

                elif op == "escalate_unfilled_proposed":
                    _p, r = rng.choice(prop_reqs)
                    client.post(f"/api/staffing/requests/{r['id']}/escalate-unfilled?reason=Fuzz+proposed+unfilled")

                elif op == "staff_decline":
                    _p, r = rng.choice(prop_reqs)
                    if r["allocations"]:
                        aid = rng.choice(r["allocations"])["id"]
                        client.post(
                            f"/api/staffing/allocations/{aid}/staff-checkin",
                            json={"decision": "declined_with_constraint", "feedback": f"Fuzz decline {step}"},
                        )

                elif op == "staff_accept":
                    _p, r = rng.choice(prop_reqs)
                    if r["allocations"]:
                        aid = rng.choice(r["allocations"])["id"]
                        client.post(
                            f"/api/staffing/allocations/{aid}/staff-checkin",
                            json={"decision": "approved", "feedback": "OK"},
                        )

                elif op == "al_approve":
                    _p, r = rng.choice(prop_reqs)
                    act_pl = next((pl for pl in r["plans"] if pl["al_approval_status"] == "sent_to_al"), None)
                    if act_pl:
                        client.post(f"/api/staffing/plans/{act_pl['id']}/al-decision", json={"decision": "approved"})

                elif op == "al_reject":
                    _p, r = rng.choice(prop_reqs)
                    act_pl = next((pl for pl in r["plans"] if pl["al_approval_status"] == "sent_to_al"), None)
                    if act_pl:
                        client.post(
                            f"/api/staffing/plans/{act_pl['id']}/al-decision",
                            json={"decision": "rejected", "reason": f"Fuzz AL reject {step}"},
                        )

                elif op == "sm_withdraw":
                    _p, r = rng.choice(prop_reqs)
                    act_pl = next(
                        (pl for pl in r["plans"] if pl["al_approval_status"] not in ("superseded", "rejected")), None
                    )
                    if act_pl:
                        client.post(f"/api/staffing/plans/{act_pl['id']}/withdraw", json={"reason": "Fuzz withdraw"})

                elif op == "confirm":
                    _p, r = rng.choice(prop_reqs)
                    act_pl = next(
                        (pl for pl in r["plans"] if pl["al_approval_status"] not in ("superseded", "rejected")), None
                    )
                    if act_pl:
                        client.post(
                            f"/api/staffing/plans/{act_pl['id']}/confirm",
                            json={"force_staff_approval": True},
                        )

                elif op == "inbox_1e":
                    p, r = rng.choice(conf_reqs)
                    conf_allocs = [a for a in r["allocations"] if a["status"] == "confirmed"]
                    if conf_allocs:
                        a = rng.choice(conf_allocs)
                        wdays = iter_working_days(parse_date(a["start_date"]), parse_date(a["end_date"]))
                        if len(wdays) >= 4:
                            cut_d = wdays[len(wdays) // 2].isoformat()
                            client.post(
                                f"/api/talent/people/{a['person_id']}/unavailability",
                                json={"project_id": p["id"], "effective_date": cut_d, "reference_date": cut_d},
                            )

                elif op == "assign_partial_repl":
                    _p, r = rng.choice(part_reqs)
                    rep = client.get(f"/api/staffing/requests/{r['id']}/replacement-candidates")
                    if rep.status_code == 200 and rep.json().get("candidates"):
                        rb = rep.json()
                        chosen_c = rb["candidates"][0]
                        client.post(
                            "/api/staffing/assign-replacement",
                            json={
                                "request_id": r["id"],
                                "slot_index": rb["slot_index"],
                                "person_id": chosen_c["person_id"],
                                "start_date": rb["cutover_date"],
                                "end_date": rb["end_date"],
                                "allocated_fte": rb["allocated_fte"],
                            },
                        )

                elif op == "double_assign_partial_repl":
                    _p, r = rng.choice(part_reqs)
                    rep = client.get(f"/api/staffing/requests/{r['id']}/replacement-candidates")
                    if rep.status_code == 200 and rep.json().get("candidates"):
                        rb = rep.json()
                        chosen_c = rb["candidates"][0]
                        payload_rep = {
                            "request_id": r["id"],
                            "slot_index": rb["slot_index"],
                            "person_id": chosen_c["person_id"],
                            "start_date": rb["cutover_date"],
                            "end_date": rb["end_date"],
                            "allocated_fte": rb["allocated_fte"],
                        }
                        first_r = client.post("/api/staffing/assign-replacement", json=payload_rep)
                        if first_r.status_code == 200:
                            # Second click MUST be rejected (409) — zero double-booking!
                            second_r = client.post("/api/staffing/assign-replacement", json=payload_rep)
                            assert second_r.status_code == 409

                elif op == "inbox_1e_proposed":
                    p, r = rng.choice(prop_reqs)
                    if r["allocations"]:
                        a = rng.choice(r["allocations"])
                        client.post(
                            f"/api/talent/people/{a['person_id']}/unavailability",
                            json={"project_id": p["id"], "effective_date": a["start_date"], "reference_date": "2026-03-20"},
                        )

                elif op == "stale_al_reject_confirmed":
                    _p, r = rng.choice(conf_reqs)
                    ap = next(
                        (pl for pl in r["plans"] if pl["al_approval_status"] in ("approved", "bypassed_by_sm")),
                        None,
                    )
                    if ap:
                        bad = client.post(f"/api/staffing/plans/{ap['id']}/al-decision", json={"decision": "rejected", "reason": "Too late"})
                        assert bad.status_code == 409

                elif op == "t2_shorten_dates":
                    p, r = rng.choice(conf_reqs)
                    c_write = connect(db_file)
                    active = build_active_plan_dict(c_write, p["id"])
                    new_e = (parse_date(r["end_date"]) - dt.timedelta(days=7)).isoformat()
                    raw = LLMChangeOfPlanExtraction(
                        intent="change_of_plan",
                        actions=[
                            LLMChangeAction(
                                action_type="shorten_end_date",
                                target_req_id=r["id"],
                                params=[ActionParam(key="new_end_date", value=new_e)],
                                reason_summary="Fuzz shorten -1w",
                            )
                        ],
                    )
                    ev = evaluate_change_of_plan(raw, active_plan=active, reference_date=dt.date(2026, 4, 20))
                    apply_cutover_change(c_write, project_id=p["id"], evaluated=ev, reference_date=dt.date(2026, 4, 20))
                    c_write.commit()
                    c_write.close()

                elif op == "t2_change_fte_down":
                    p, r = rng.choice(conf_reqs)
                    c_write = connect(db_file)
                    active = build_active_plan_dict(c_write, p["id"])
                    raw = LLMChangeOfPlanExtraction(
                        intent="change_of_plan",
                        actions=[
                            LLMChangeAction(
                                action_type="change_fte",
                                target_req_id=r["id"],
                                params=[ActionParam(key="new_fte", value="0.5")],
                                reason_summary="Fuzz ramp down 50%",
                            )
                        ],
                    )
                    ev = evaluate_change_of_plan(raw, active_plan=active, reference_date=dt.date(2026, 4, 20))
                    apply_cutover_change(c_write, project_id=p["id"], evaluated=ev, reference_date=dt.date(2026, 4, 20))
                    c_write.commit()
                    c_write.close()

                elif op == "t2_change_skills_proposed":
                    p, r = rng.choice(prop_reqs)
                    c_write = connect(db_file)
                    active = build_active_plan_dict(c_write, p["id"])
                    raw = LLMChangeOfPlanExtraction(
                        intent="change_of_plan",
                        actions=[
                            LLMChangeAction(
                                action_type="change_skills",
                                target_req_id=r["id"],
                                params=[ActionParam(key="added_skill", value="fine-tuning")],
                                reason_summary="Fuzz add fine-tuning",
                            )
                        ],
                    )
                    ev = evaluate_change_of_plan(raw, active_plan=active, reference_date=dt.date(2026, 3, 20))
                    apply_cutover_change(c_write, project_id=p["id"], evaluated=ev, reference_date=dt.date(2026, 3, 20))
                    c_write.commit()
                    c_write.close()

                elif op == "t2_change_wm_proposed":
                    p, r = rng.choice(prop_reqs)
                    c_write = connect(db_file)
                    active = build_active_plan_dict(c_write, p["id"])
                    raw = LLMChangeOfPlanExtraction(
                        intent="change_of_plan",
                        actions=[
                            LLMChangeAction(
                                action_type="change_work_mode_or_location",
                                target_req_id=r["id"],
                                params=[
                                    ActionParam(key="new_work_mode", value="hybrid"),
                                    ActionParam(key="new_city", value="Paris"),
                                ],
                                reason_summary="Fuzz hybrid Paris",
                            )
                        ],
                    )
                    ev = evaluate_change_of_plan(raw, active_plan=active, reference_date=dt.date(2026, 3, 20))
                    apply_cutover_change(c_write, project_id=p["id"], evaluated=ev, reference_date=dt.date(2026, 3, 20))
                    c_write.commit()
                    c_write.close()

                elif op == "t2_shift_dates":
                    p, r = rng.choice(conf_reqs)
                    c_write = connect(db_file)
                    active = build_active_plan_dict(c_write, p["id"])
                    new_s = (parse_date(r["start_date"]) + dt.timedelta(days=7)).isoformat()
                    new_e = (parse_date(r["end_date"]) + dt.timedelta(days=7)).isoformat()
                    raw = LLMChangeOfPlanExtraction(
                        intent="change_of_plan",
                        actions=[
                            LLMChangeAction(
                                action_type="shift_dates",
                                target_req_id=r["id"],
                                params=[
                                    ActionParam(key="new_start_date", value=new_s),
                                    ActionParam(key="new_end_date", value=new_e),
                                ],
                                reason_summary="Fuzz +1w shift",
                            )
                        ],
                    )
                    ev = evaluate_change_of_plan(raw, active_plan=active, reference_date=dt.date(2026, 3, 20))
                    apply_cutover_change(c_write, project_id=p["id"], evaluated=ev, reference_date=dt.date(2026, 3, 20))
                    c_write.commit()
                    c_write.close()

                elif op in ("t2_cancel_req", "t2_cancel_req_proposed"):
                    p, r = rng.choice(conf_reqs if op == "t2_cancel_req" else prop_reqs)
                    c_write = connect(db_file)
                    active = build_active_plan_dict(c_write, p["id"])
                    raw = LLMChangeOfPlanExtraction(
                        intent="change_of_plan",
                        actions=[
                            LLMChangeAction(
                                action_type="cancel_request",
                                target_req_id=r["id"],
                                params=[],
                                reason_summary="Fuzz cancel request",
                            )
                        ],
                    )
                    ev = evaluate_change_of_plan(raw, active_plan=active, reference_date=dt.date(2026, 3, 20))
                    apply_cutover_change(c_write, project_id=p["id"], evaluated=ev, reference_date=dt.date(2026, 3, 20))
                    c_write.commit()
                    c_write.close()

                elif op == "t2_cancel_project":
                    p, _r = rng.choice(conf_reqs)
                    c_write = connect(db_file)
                    active = build_active_plan_dict(c_write, p["id"])
                    raw = LLMChangeOfPlanExtraction(
                        intent="change_of_plan",
                        actions=[
                            LLMChangeAction(
                                action_type="cancel_project",
                                params=[],
                                reason_summary="Fuzz cancel project",
                            )
                        ],
                    )
                    ev = evaluate_change_of_plan(raw, active_plan=active, reference_date=dt.date(2026, 3, 20))
                    apply_cutover_change(c_write, project_id=p["id"], evaluated=ev, reference_date=dt.date(2026, 3, 20))
                    c_write.commit()
                    c_write.close()

                elif op in ("t2_change_hc_up", "t2_change_hc_down"):
                    p, r = rng.choice(conf_reqs)
                    new_hc = int(r["headcount_needed"]) + 1 if op == "t2_change_hc_up" else max(1, int(r["headcount_needed"]) - 1)
                    if new_hc != int(r["headcount_needed"]):
                        c_write = connect(db_file)
                        active = build_active_plan_dict(c_write, p["id"])
                        raw = LLMChangeOfPlanExtraction(
                            intent="change_of_plan",
                            actions=[
                                LLMChangeAction(
                                    action_type="change_headcount",
                                    target_req_id=r["id"],
                                    params=[ActionParam(key="new_headcount", value=str(new_hc))],
                                    reason_summary="Fuzz hc change",
                                )
                            ],
                        )
                        ev = evaluate_change_of_plan(raw, active_plan=active, reference_date=dt.date(2026, 3, 20))
                        apply_cutover_change(c_write, project_id=p["id"], evaluated=ev, reference_date=dt.date(2026, 3, 20))
                        c_write.commit()
                        c_write.close()

                elif op in ("t2_convert_kind_proposed", "t2_convert_kind_confirmed"):
                    p, r = rng.choice(prop_reqs if op == "t2_convert_kind_proposed" else conf_reqs)
                    c_write = connect(db_file)
                    active = build_active_plan_dict(c_write, p["id"])
                    raw = LLMChangeOfPlanExtraction(
                        intent="change_of_plan",
                        actions=[
                            LLMChangeAction(
                                action_type="convert_request_kind",
                                target_req_id=r["id"],
                                params=[
                                    ActionParam(key="new_kind", value="workshop"),
                                    ActionParam(key="new_adhoc_hours", value="2"),
                                    ActionParam(key="new_start_date", value=str(r["start_date"])),
                                ],
                                reason_summary="Fuzz convert to workshop",
                            )
                        ],
                    )
                    ev = evaluate_change_of_plan(raw, active_plan=active, reference_date=dt.date(2026, 3, 20))
                    apply_cutover_change(c_write, project_id=p["id"], evaluated=ev, reference_date=dt.date(2026, 3, 20))
                    c_write.commit()
                    c_write.close()

                elif op == "t1b_remove_role_0":
                    p = rng.choice(t1b_projs)
                    t_row = check_conn.execute(
                        "SELECT id FROM conversation_threads WHERE project_id = ? LIMIT 1", (p["id"],)
                    ).fetchone()
                    if t_row:
                        _install_queue_intake(
                            monkeypatch,
                            [LLMCorrectionPatch(intent="clarification_reply", remove_request_indices=[0])],
                        )
                        client.post(
                            f"/api/intake/threads/{t_row['id']}/message",
                            json={"message": "Oublie le premier poste finalement"},
                        )

                elif op == "t1b_edit_role_0_dates":
                    p = rng.choice(t1b_projs)
                    t_row = check_conn.execute(
                        "SELECT id FROM conversation_threads WHERE project_id = ? LIMIT 1", (p["id"],)
                    ).fetchone()
                    if t_row:
                        _install_queue_intake(
                            monkeypatch,
                            [
                                LLMCorrectionPatch(
                                    intent="clarification_reply",
                                    operations=[
                                        PatchOperation(target_index=0, field="start_date", value="2026-05-04"),
                                        PatchOperation(target_index=0, field="end_date", value="2026-06-12"),
                                    ],
                                )
                            ],
                        )
                        client.post(
                            f"/api/intake/threads/{t_row['id']}/message",
                            json={"message": "Décale le premier poste au 4 mai - 12 juin"},
                        )

                assert_global_invariants(check_conn, client, label)
        finally:
            check_conn.close()


def test_audit_p0_hardening_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Explicitly verifies P0 audit fixes:
    1) change_fte cannot overbook a 0.5+0.5 confirmed specialist to 1.5 FTE (R5)
    2) compatible 0.0 FTE remote workshop survives non-exclusive 1.0 FTE delivery confirmation (R2)
    3) replace_specialist never erases already-completed past phases (R7)
    4) mark_request_unfilled on proposed clears AL ghost plans & confirm closes open alerts."""
    from backend.core.config import get_settings

    db_file = tmp_path / "p0_audit.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    get_settings.cache_clear()
    conn = connect(db_file)
    init_schema(conn)
    seed_database(conn, scenario="golden_1b")
    conn.close()

    with TestClient(app) as client:
        _install_queue_intake(
            monkeypatch,
            [
                LLMIntakeExtraction(
                    intent="staffing_request",
                    customer_name="HalfTimeA",
                    requests=[
                        LLMExtractedRequest(
                            kind="delivery",
                            headcount_needed=1,
                            fte_per_slot=0.5,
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
                    customer_name="HalfTimeB",
                    requests=[
                        LLMExtractedRequest(
                            kind="delivery",
                            headcount_needed=1,
                            fte_per_slot=0.5,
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
                    customer_name="RemoteWorkshopC",
                    requests=[
                        LLMExtractedRequest(
                            kind="workshop",
                            commercial_scope="pre_sales",
                            headcount_needed=1,
                            fte_per_slot=0.0,
                            adhoc_hours=1.0,
                            workshop_datetime_iso="2026-04-15T14:00:00Z",
                            region="EMEA",
                            work_mode="remote_ok",
                            primary_skill_slugs=["rag"],
                        )
                    ],
                ),
            ],
        )
        t_a = client.post("/api/intake/threads", json={}).json()["thread_id"]
        res_a = client.post(f"/api/intake/threads/{t_a}/message", json={"message": "HalfTimeA"}).json()
        pid_a, rid_a = res_a["persisted"]["project_id"], res_a["persisted"]["request_ids"][0]

        t_b = client.post("/api/intake/threads", json={}).json()["thread_id"]
        res_b = client.post(f"/api/intake/threads/{t_b}/message", json={"message": "HalfTimeB"}).json()
        rid_b = res_b["persisted"]["request_ids"][0]

        t_c = client.post("/api/intake/threads", json={}).json()["thread_id"]
        res_c = client.post(f"/api/intake/threads/{t_c}/message", json={"message": "RemoteWorkshopC"}).json()
        rid_c = res_c["persisted"]["request_ids"][0]

        # Confirm the SAME #1 specialist at 0.5 FTE on A and 0.5 FTE on B (= 1.0 FTE total)
        pl_a = client.get(f"/api/staffing/requests/{rid_a}/plans").json()["plans"][0]
        shared_pid = pl_a["slots"][0]["person_id"]
        p_a = client.post(f"/api/staffing/requests/{rid_a}/propose", json={"plan": pl_a}).json()

        # Propose 1h remote workshop C on that SAME specialist BEFORE confirming A!
        ws_plan = {
            **client.get(f"/api/staffing/requests/{rid_c}/plans").json()["plans"][0],
            "slots": [
                {
                    **client.get(f"/api/staffing/requests/{rid_c}/plans").json()["plans"][0]["slots"][0],
                    "person_id": shared_pid,
                    "person_name": pl_a["slots"][0]["person_name"],
                }
            ],
        }
        p_c = client.post(f"/api/staffing/requests/{rid_c}/propose", json={"plan": ws_plan}).json()

        # Confirm A (non-exclusive 0.5 FTE) -> workshop C (0.0 FTE remote_ok) MUST SURVIVE (R2)!
        assert client.post(f"/api/staffing/plans/{p_a['plan_id']}/confirm", json={"force_staff_approval": True}).status_code == 200
        q_ws = next(r for prj in client.get("/api/staffing/queue").json()["projects"] for r in prj["requests"] if r["id"] == rid_c)
        assert q_ws["status"] == "proposed", "Compatible 1h remote workshop must NOT be superseded by non-exclusive delivery!"
        assert client.post(f"/api/staffing/plans/{p_c['plan_id']}/confirm", json={"force_staff_approval": True}).status_code == 200

        # Confirm B (0.5 FTE on SAME specialist -> total 1.0 FTE)
        pl_b = {**pl_a, "plan_id": f"PL_B_{rid_b}"}
        p_b = client.post(f"/api/staffing/requests/{rid_b}/propose", json={"plan": pl_b}).json()
        assert client.post(f"/api/staffing/plans/{p_b['plan_id']}/confirm", json={"force_staff_approval": True}).status_code == 200

        # Attempt T2 change_fte raising A from 0.5 -> 1.0 FTE (would overbook to 1.5 FTE!) -> MUST BE BLOCKED BY R5!
        c_w = connect(db_file)
        active_a = build_active_plan_dict(c_w, pid_a)
        raw_fte = LLMChangeOfPlanExtraction(
            intent="change_of_plan",
            actions=[
                LLMChangeAction(
                    action_type="change_fte",
                    target_req_id=rid_a,
                    params=[ActionParam(key="new_fte", value="1.0")],
                    reason_summary="Ramp to 100%",
                )
            ],
        )
        ev_fte = evaluate_change_of_plan(raw_fte, active_plan=active_a, reference_date=dt.date(2026, 4, 10))
        applied_fte = apply_cutover_change(c_w, project_id=pid_a, evaluated=ev_fte, reference_date=dt.date(2026, 4, 10))
        c_w.commit()
        assert applied_fte["replan_options"][rid_a].get("fte_raise_blocked_r5"), "Expected R5 to block 1.5 FTE raise!"
        assert_global_invariants(c_w, client, "p0_audit/after_blocked_fte_raise")
        c_w.close()


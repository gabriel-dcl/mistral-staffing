"""Cross-domain staffing regressions with a fresh, deterministic SQLite database per case."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.core.config import get_settings
from backend.core.db import connect, init_schema
from backend.core.events import event_bus
from backend.core.exceptions import ConflictError
from backend.domains.analytics.kpis import get_contract_staffing_kpis
from backend.domains.staffing.coverage import evaluate_request_coverage
from backend.domains.staffing.cutover.schemas import (
    EvaluatedChangeAction,
    EvaluatedChangeOfPlanResult,
)
from backend.domains.staffing.cutover.service import (
    apply_cutover_change,
    assign_slot_replacement,
    get_partial_replacement_candidates,
)
from backend.domains.staffing.matcher import match_candidates_for_request
from backend.domains.staffing.orchestrator import execute_sm_propose_top1
from backend.domains.staffing.plan_b import (
    generate_staffing_plans,
    load_preview_request,
    plan_preview_token,
)
from backend.domains.staffing.plans import propose_plan_for_request, withdraw_plan
from backend.domains.staffing.request_patch_service import patch_staffing_request
from backend.domains.talent.capacity import compute_person_window_availability


@pytest.fixture()
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[sqlite3.Connection]:
    path = tmp_path / "staffing.db"
    monkeypatch.setenv("DATABASE_PATH", str(path))
    get_settings.cache_clear()
    # Suppress the process-wide Slack bridge even if it is installed in another suite.
    monkeypatch.setattr(event_bus, "publish", lambda *_args, **_kwargs: None)
    conn = connect(path)
    try:
        init_schema(conn)
        for skill in ("python", "rag"):
            conn.execute(
                "INSERT INTO skills(id,slug,display_name,category) VALUES (?,?,?,'AI')",
                (skill, skill, skill),
            )
        for name in ("Alex", "Blair", "Charlie"):
            conn.execute(
                """INSERT INTO people(id,full_name,email,role_title,seniority,region,city,timezone_offset_utc,bio_experience)
                   VALUES (?,?,?,'Applied AI Engineer','senior','EMEA','Paris',1,'Python RAG')""",
                (name, name, f"{name}@example.test"),
            )
            conn.executemany(
                "INSERT INTO person_skills(person_id,skill_id,proficiency) VALUES (?,?,5)",
                [(name, "python"), (name, "rag")],
            )
        yield conn
    finally:
        conn.close()
        get_settings.cache_clear()


def _engagement(
    db: sqlite3.Connection, key: str = "A", *, fte: float = 0.5,
    start: str = "2026-03-02", end: str = "2026-03-31", status: str = "confirmed",
) -> None:
    db.execute(
        """INSERT INTO projects(id,customer_name,title,account_lead_name,commercial_stage,
                               contract_value_usd,contract_start_date,contract_end_date)
           VALUES (?,?,'Delivery','Lead','active',120000,?,?)""",
        (key, f"Customer-{key}", start, end),
    )
    db.execute(
        """INSERT INTO staffing_requests(id,project_id,kind,commercial_scope,status,fte_per_slot,
                                         start_date,end_date,region,work_mode,skills_summary)
           VALUES (?,?,'delivery','customer_contract',?,?,?,?,'EMEA','remote_ok','python')""",
        (f"R-{key}", key, status, fte, start, end),
    )
    db.execute("INSERT INTO request_skills(request_id,skill_id) VALUES (?,'python')", (f"R-{key}",))
    if status in ("confirmed", "proposed"):
        db.execute(
            """INSERT INTO allocations(id,request_id,person_id,start_date,end_date,allocated_fte,status,staff_approval_status)
               VALUES (?,?,'Alex',?,?,?,?,'approved')""",
            (f"ALLOC-{key}", f"R-{key}", start, end, fte, status),
        )


def _change(db: sqlite3.Connection, *actions: EvaluatedChangeAction) -> dict[str, Any]:
    return apply_cutover_change(
        db, project_id="A", reference_date=dt.date(2026, 3, 10),
        evaluated=EvaluatedChangeOfPlanResult(
            intent="change_of_plan", overall_status="ready_for_replan", actions=list(actions),
            timing_regime="mid_flight_cutover", cutover_date="2026-03-16",
        ),
    )


def _replace(*, absent: bool = True) -> EvaluatedChangeAction:
    return EvaluatedChangeAction(
        action_type="replace_specialist", target_req_id="R-A", target_person_name="Alex",
        mark_specialist_unavailable=absent, reason_summary="sick" if absent else "client fit",
    )


def _segments(db: sqlite3.Connection, key: str) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in db.execute(
        """SELECT status,start_date,end_date,allocated_fte FROM allocations
           WHERE request_id=? AND person_id='Alex' ORDER BY start_date""",
        (f"R-{key}",),
    )]


def test_fte_block_is_atomic_even_if_another_slot_could_increase(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _engagement(db)
    _engagement(db, "B")
    db.execute("UPDATE staffing_requests SET headcount_needed=2 WHERE id='R-A'")
    db.execute(
        """INSERT INTO allocations(id,request_id,slot_index,person_id,start_date,end_date,allocated_fte,status)
           VALUES ('OTHER','R-A',2,'Blair','2026-03-02','2026-03-31',0.5,'confirmed')"""
    )
    events = []
    monkeypatch.setattr(event_bus, "publish", lambda name, payload: events.append(name))
    result = _change(db, EvaluatedChangeAction(action_type="change_fte", target_req_id="R-A", new_fte=1))
    assert result["status"] == "blocked" and result["applied"] is False
    assert result["replan_options"]["R-A"]["fte_raise_blocked_r5"] == ["ALLOC-A"]
    assert result["completed_allocation_ids"] == result["released_allocation_ids"] == []
    assert db.execute("SELECT COUNT(*) FROM allocations WHERE allocated_fte=0.5 AND status='confirmed'").fetchone()[0] == 3
    assert db.execute("SELECT fte_per_slot FROM staffing_requests WHERE id='R-A'").fetchone()[0] == 0.5
    assert db.execute("SELECT event_type FROM activity_log").fetchone()[0] == "CUTOVER_BLOCKED"
    assert "change_of_plan_applied" not in events


def test_mixed_change_reports_per_action_outcomes_in_input_order(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _engagement(db)
    _engagement(db, "B")
    published = []
    monkeypatch.setattr(event_bus, "publish", lambda name, payload: published.append((name, payload)))
    result = _change(
        db,
        EvaluatedChangeAction(action_type="change_fte", target_req_id="R-A", new_fte=1),
        EvaluatedChangeAction(action_type="change_contract_value", new_contract_value_usd=175000),
    )
    assert result["applied"] is True and result["status"] == "partial"
    assert result["action_results"] == [
        {"action_type": "change_fte", "status": "blocked", "reason": "capacity"},
        {"action_type": "change_contract_value", "status": "applied"},
    ]
    assert published[0][0] == "change_of_plan_applied" and published[0][1]["status"] == "partial"
    assert db.execute("SELECT contract_value_usd FROM projects WHERE id='A'").fetchone()[0] == 175000
    assert _segments(db, "A") == [("confirmed", "2026-03-02", "2026-03-31", 0.5)]


def test_absence_splits_both_clients_without_exposing_or_losing_the_second_engagement(db: sqlite3.Connection) -> None:
    _engagement(db)
    _engagement(db, "B", end="2026-04-30")
    _engagement(db, "C", start="2026-03-23", end="2026-03-27", status="proposed")
    _engagement(db, "D", start="2026-04-01", end="2026-04-30", status="proposed")
    result = _change(db, _replace())
    assert result["completed_allocation_ids"] == ["ALLOC-A"]
    assert len(result["released_allocation_ids"]) == 1
    assert set(result["replan_options"]) == {"R-A"}
    assert "ALLOC-B" not in json.dumps(result) and "R-B" not in json.dumps(result)
    frozen = [("completed", "2026-03-02", "2026-03-15", 0.5), ("released", "2026-03-16", "2026-03-31", 0.5)]
    assert _segments(db, "A") == frozen
    assert _segments(db, "B") == frozen + [("confirmed", "2026-04-01", "2026-04-30", 0.5)]
    assert _segments(db, "C")[0][0] == "cancelled"
    assert _segments(db, "D")[0][0] == "proposed"
    assert dict(db.execute("SELECT id,status FROM staffing_requests")) == {
        "R-A": "partial", "R-B": "partial", "R-C": "ready", "R-D": "proposed",
    }
    assert [tuple(row) for row in db.execute("SELECT person_id,start_date,end_date,fte_unavailable,reason FROM time_off")] == [
        ("Alex", "2026-03-16", "2026-03-31", 1.0, "sick"),
    ]
    for rid in ("R-A", "R-B"):
        gap, = evaluate_request_coverage(db, rid).gaps
        assert (gap.start_date, gap.end_date, gap.missing_fte) == ("2026-03-16", "2026-03-31", 0.5)
    assert compute_person_window_availability(db, "Alex", "2026-03-16", "2026-03-31").max_booked_fte == 1
    assert compute_person_window_availability(db, "Alex", "2026-04-01", "2026-04-30").min_free_fte == 0.5


def test_client_fit_swap_is_local_and_never_reserves_time_off(db: sqlite3.Connection) -> None:
    _engagement(db)
    _engagement(db, "B")
    before = _segments(db, "B")
    _change(db, _replace(absent=False))
    assert db.execute("SELECT COUNT(*) FROM time_off").fetchone()[0] == 0
    assert _segments(db, "B") == before
    assert _segments(db, "A")[-1][0] == "released"


def test_relay_absence_stops_at_outgoing_end_and_reuses_existing_time_off(db: sqlite3.Connection) -> None:
    _engagement(db)
    db.execute("UPDATE allocations SET role_in_slot='relay_outgoing',end_date='2026-03-20'")
    db.execute(
        """INSERT INTO allocations(id,request_id,person_id,start_date,end_date,allocated_fte,status,role_in_slot)
           VALUES ('IN','R-A','Blair','2026-03-19','2026-03-31',0.5,'confirmed','relay_incoming')"""
    )
    db.execute(
        """INSERT INTO time_off(id,person_id,start_date,end_date,fte_unavailable,reason)
           VALUES ('PTO','Alex','2026-03-17','2026-03-18',0.5,'training')"""
    )
    result = _change(db, _replace())
    assert result["replan_options"]["R-A"]["end_date"] == "2026-03-18"
    assert db.execute("SELECT MAX(end_date) FROM time_off").fetchone()[0] == "2026-03-20"
    availability = compute_person_window_availability(db, "Alex", "2026-03-16", "2026-03-20")
    assert availability.max_booked_fte == 1.0 and availability.avg_free_fte == 0
    assert evaluate_request_coverage(db, "R-A").gaps[0].end_date == "2026-03-18"


def test_absence_rolls_back_every_client_if_second_split_fails(db: sqlite3.Connection) -> None:
    _engagement(db)
    _engagement(db, "B")
    db.execute(
        """CREATE TRIGGER stop_split BEFORE UPDATE ON allocations WHEN OLD.id='ALLOC-B'
           BEGIN SELECT RAISE(ABORT, 'blocked write'); END"""
    )
    db.commit()
    with pytest.raises(sqlite3.IntegrityError, match="blocked write"), db:
        _change(db, _replace())
    assert db.execute("SELECT COUNT(*) FROM time_off").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM allocations WHERE status='confirmed'").fetchone()[0] == 2


def test_contract_to_presales_keeps_worked_days_and_original_commercial_terms(db: sqlite3.Connection) -> None:
    _engagement(db, fte=1, end="2026-04-30")
    before = get_contract_staffing_kpis(db, month="2026-03")
    _change(db, EvaluatedChangeAction(
        action_type="convert_request_kind", target_req_id="R-A", cutover_date="2026-03-18",
        new_kind="workshop", new_workshop_datetime_iso="2026-03-25T10:00:00Z",
    ))
    march = get_contract_staffing_kpis(db, month="2026-03")
    assert march["staffed_fte_on_contracts"] == pytest.approx(round(12 / 22, 2))
    assert march["staffed_headcount_on_contracts"] == 1
    assert march["monthly_prorated_contract_value_usd"] == before["monthly_prorated_contract_value_usd"]
    assert get_contract_staffing_kpis(db, month="2026-04")["staffed_fte_on_contracts"] == 0
    assert db.execute("SELECT contract_end_date FROM projects WHERE id='A'").fetchone()[0] is None
    # A later conversion of this same request cannot relabel its first segment.
    _change(db, EvaluatedChangeAction(
        action_type="convert_request_kind", target_req_id="R-A", new_kind="delivery",
        new_start_date="2026-05-01", new_end_date="2026-05-29",
    ))
    assert get_contract_staffing_kpis(db, month="2026-03") == march


def test_presales_to_contract_never_invoices_previous_work(db: sqlite3.Connection) -> None:
    _engagement(db)
    db.execute("UPDATE staffing_requests SET kind='scoping',commercial_scope='pre_sales'")
    _change(db, EvaluatedChangeAction(
        action_type="convert_request_kind", target_req_id="R-A", new_kind="delivery",
        new_start_date="2026-04-01", new_end_date="2026-04-30",
    ))
    march = get_contract_staffing_kpis(db, month="2026-03")
    assert march["staffed_fte_on_contracts"] == march["total_contract_value_usd"] == 0


def test_legacy_allocation_migration_is_repeatable_and_keeps_rows(db: sqlite3.Connection) -> None:
    _engagement(db)
    for column in ("completed_contract_start", "completed_contract_end", "completed_commercial_scope"):
        db.execute(f"ALTER TABLE allocations DROP COLUMN {column}")
    init_schema(db)
    init_schema(db)
    row = db.execute("SELECT * FROM allocations WHERE id='ALLOC-A'").fetchone()
    assert row["completed_commercial_scope"] is row["completed_contract_start"] is row["completed_contract_end"] is None
    assert get_contract_staffing_kpis(db, month="2026-03")["staffed_fte_on_contracts"] == 0.5


def test_direct_replacement_is_an_audited_override_with_no_implied_consent(db: sqlite3.Connection) -> None:
    _engagement(db)
    _change(db, _replace())
    # A manager can proceed without a reply, but cannot undo an explicit refusal.
    db.execute(
        """INSERT INTO allocations(id,request_id,person_id,start_date,end_date,allocated_fte,status,staff_approval_status)
           VALUES ('DECLINE','R-A','Charlie','2026-03-16','2026-03-31',0.5,'cancelled','declined_with_constraint')"""
    )
    with pytest.raises(ConflictError, match="already declined"):
        assign_slot_replacement(
            db, request_id="R-A", slot_index=1, person_id="Charlie",
            start_date="2026-03-16", end_date="2026-03-31", allocated_fte=0.5,
        )
    assert db.execute("SELECT COUNT(*) FROM activity_log WHERE event_type='SM_FORCED_CONFIRM_OVERRIDE'").fetchone()[0] == 0
    result = assign_slot_replacement(
        db, request_id="R-A", slot_index=1, person_id="Blair",
        start_date="2026-03-16", end_date="2026-03-31", allocated_fte=0.5,
    )
    assert result["request_status"] == "confirmed"
    assert result["staff_approval_status"] == "pending"
    assert result["al_approval_status"] == "bypassed_by_sm"
    aid = result["allocation_id"]
    row = db.execute("SELECT * FROM allocations WHERE id=?", (aid,)).fetchone()
    assert row["staff_approval_status"] == "pending"
    assert row["cutover_from_allocation_id"] == "ALLOC-A"
    assert row["role_in_slot"] == "relay_incoming" and row["is_handover_overlap"] == 0
    audit = db.execute(
        "SELECT * FROM activity_log WHERE entity_id=? AND event_type='SM_FORCED_CONFIRM_OVERRIDE'", (aid,)
    ).fetchone()
    assert audit["actor_role"] == "staffing_manager"
    payload = json.loads(audit["payload_json"])
    assert payload["overridden_pending_allocation_ids"] == [aid]
    assert payload["forced_staff_approval"] and payload["forced_al_approval"]


def test_midflight_skill_pivot_returns_only_the_uncovered_window(db: sqlite3.Connection) -> None:
    _engagement(db)
    changed = _change(db, EvaluatedChangeAction(
        action_type="change_skills", target_req_id="R-A", replaced_skills=["rag"],
    ))
    option = changed["replan_options"]["R-A"]
    assert option["mode"] == "midflight_slot_replacement" and option["plans"] == []
    assert option["cutover_date"] == "2026-03-16" and option["end_date"] == "2026-03-31"
    assert generate_staffing_plans(db, "R-A")["plans"] == []
    assert option["replacement_candidates"] == get_partial_replacement_candidates(db, "R-A")["candidates"]
    selected = option["replacement_candidates"][0]["person_id"]
    assert selected != "Alex"
    result = assign_slot_replacement(
        db, request_id="R-A", slot_index=1, person_id=selected, start_date=option["cutover_date"],
        end_date=option["end_date"], allocated_fte=option["allocated_fte"],
    )
    assert result["request_status"] == "confirmed"
    assert _segments(db, "A")[0] == ("completed", "2026-03-02", "2026-03-15", 0.5)


def test_missing_region_does_not_match_until_completed(db: sqlite3.Connection) -> None:
    _engagement(db, status="ready")
    patch_staffing_request(db, "R-A", {"region": None})
    result = generate_staffing_plans(db, "R-A")
    assert result["status"] == "needs_info" and result["missing_blocking_fields"] == ["region"]
    assert result["plans"] == result["candidates"] == []
    assert result["is_unfilled"] is False
    assert match_candidates_for_request(db, "R-A") == []
    assert patch_staffing_request(db, "R-A", {"region": "EMEA"})["status"] == "ready"
    assert generate_staffing_plans(db, "R-A")["plans"][0]["strategy"] == "nominal"


def test_rename_keeps_job_weights_and_pending_proposal(db: sqlite3.Connection) -> None:
    _engagement(db, status="ready")
    expansion = {"expanded_from_jobs": ["applied_ai_engineer"], "explicit_primary_skills": ["rag"]}
    db.execute("UPDATE staffing_requests SET skills_summary='python, rag',search_expansion_json=?", (json.dumps(expansion),))
    db.execute("UPDATE request_skills SET weight=0.65 WHERE skill_id='python'")
    db.execute("INSERT INTO request_skills(request_id,skill_id,weight) VALUES ('R-A','rag',1.5)")
    plan = generate_staffing_plans(db, "R-A")["plans"][0]
    proposed = propose_plan_for_request(db, request_id="R-A", plan_dict=plan)
    patch_staffing_request(db, "R-A", {"customer_name": "Renamed"})
    assert dict(db.execute("SELECT skill_id,weight FROM request_skills")) == {"python": 0.65, "rag": 1.5}
    assert json.loads(db.execute("SELECT search_expansion_json FROM staffing_requests").fetchone()[0]) == expansion
    assert db.execute("SELECT status FROM staffing_requests").fetchone()[0] == "proposed"
    assert db.execute("SELECT status FROM allocations WHERE plan_id=?", (proposed["plan_id"],)).fetchone()[0] == "proposed"


def _preview(db: sqlite3.Connection) -> tuple[str, dict[str, Any]]:
    req = load_preview_request(db, "R-A")
    assert req is not None
    plan = generate_staffing_plans(db, "R-A")["plans"][0]
    assert plan["strategy"] == "nominal"
    return plan_preview_token(req, plan), plan


def test_stale_slack_preview_cannot_replace_a_web_proposal_or_revive_after_withdrawal(db: sqlite3.Connection) -> None:
    _engagement(db, status="ready")
    token, plan = _preview(db)
    sent = propose_plan_for_request(db, request_id="R-A", plan_dict=plan)
    db.commit()
    result, info = execute_sm_propose_top1("R-A", preview_token=token)
    assert result is None and info["stale_preview"]
    assert db.execute("SELECT status FROM allocations WHERE plan_id=?", (sent["plan_id"],)).fetchone()[0] == "proposed"
    withdraw_plan(db, plan_id=sent["plan_id"])
    db.commit()
    assert execute_sm_propose_top1("R-A", preview_token=token)[1]["stale_preview"]
    assert db.execute("SELECT COUNT(*) FROM staffing_plans").fetchone()[0] == 1


def test_slack_click_binds_the_actual_team_and_is_single_use(db: sqlite3.Connection) -> None:
    _engagement(db, status="ready")
    token, plan = _preview(db)
    first_person = plan["slots"][0]["person_id"]
    db.execute(
        """INSERT INTO time_off(id,person_id,start_date,end_date,reason)
           VALUES ('NEW-PTO',?,'2026-03-02','2026-03-31','pto')""",
        (first_person,),
    )
    db.commit()
    updated_token, updated_plan = _preview(db)
    assert updated_plan["slots"][0]["person_id"] != first_person
    for stale in ("", token):
        result, info = execute_sm_propose_top1("R-A", preview_token=stale)
        assert result is None and info["stale_preview"]
    assert db.execute("SELECT COUNT(*) FROM staffing_plans").fetchone()[0] == 0
    proposal, _ = execute_sm_propose_top1("R-A", preview_token=updated_token)
    assert proposal is not None
    assert execute_sm_propose_top1("R-A", preview_token=updated_token)[1]["stale_preview"]
    assert db.execute("SELECT COUNT(*) FROM staffing_plans").fetchone()[0] == 1
    assert db.execute("SELECT person_id FROM allocations").fetchone()[0] == updated_plan["slots"][0]["person_id"]


def test_remote_workshop_replacement_respects_hours_and_time_off(db: sqlite3.Connection) -> None:
    _engagement(db, start="2026-03-19", end="2026-03-19", fte=0)
    db.execute(
        """UPDATE staffing_requests SET kind='workshop', status='partial', headcount_needed=2,
           adhoc_hours=2, workshop_datetime_utc='2026-03-19T13:00:00Z' WHERE id='R-A'"""
    )
    db.execute("UPDATE allocations SET adhoc_hours=2")
    db.execute(
        """INSERT INTO time_off(id,person_id,start_date,end_date,reason)
           VALUES ('PTO','Blair','2026-03-19','2026-03-19','pto')"""
    )
    gap = get_partial_replacement_candidates(db, "R-A")
    assert gap["slot_index"] == 2 and gap["allocated_fte"] == 0
    assert [candidate["person_id"] for candidate in gap["candidates"]] == ["Charlie"]
    with pytest.raises(ConflictError, match="PTO"):
        assign_slot_replacement(
            db, request_id="R-A", slot_index=2, person_id="Blair",
            start_date="2026-03-19", end_date="2026-03-19", allocated_fte=0,
        )
    result = assign_slot_replacement(
        db, request_id="R-A", slot_index=2, person_id="Charlie",
        start_date="2026-03-19", end_date="2026-03-19", allocated_fte=0,
    )
    assert result["request_status"] == "confirmed"
    assert tuple(db.execute("SELECT allocated_fte, adhoc_hours FROM allocations WHERE slot_index=2").fetchone()) == (0, 2)


def test_same_name_never_releases_the_wrong_person(db: sqlite3.Connection) -> None:
    _engagement(db)
    db.execute("UPDATE people SET full_name='Alex' WHERE id='Blair'")
    db.execute("UPDATE staffing_requests SET headcount_needed=2")
    db.execute(
        """INSERT INTO allocations(id,request_id,slot_index,person_id,start_date,end_date,allocated_fte,status)
           VALUES ('AB','R-A',2,'Blair','2026-03-02','2026-03-31',0.5,'confirmed')"""
    )
    with pytest.raises(ConflictError, match="Multiple specialists"):
        _change(db, _replace())
    assert db.execute("SELECT COUNT(*) FROM time_off").fetchone()[0] == 0
    specific = _replace()
    specific.target_person_id = "Blair"
    _change(db, specific)
    assert db.execute("SELECT person_id FROM time_off").fetchone()[0] == "Blair"
    assert _segments(db, "A") == [("confirmed", "2026-03-02", "2026-03-31", 0.5)]


def test_each_gap_in_a_compound_replacement_keeps_its_own_date(db: sqlite3.Connection) -> None:
    _engagement(db)
    db.execute("UPDATE staffing_requests SET headcount_needed=2")
    db.execute(
        """INSERT INTO allocations(id,request_id,slot_index,person_id,start_date,end_date,allocated_fte,status)
           VALUES ('AB','R-A',2,'Blair','2026-03-02','2026-03-31',0.5,'confirmed')"""
    )
    second = _replace()
    second.target_person_name = "Blair"
    second.cutover_date = "2026-03-23"
    change = _change(db, _replace(), second)
    gaps = change["replan_options"]["R-A"]["replacements"]
    assert [(g["slot_index"], g["cutover_date"]) for g in gaps] == [(1, "2026-03-16"), (2, "2026-03-23")]
    assert all(g["replacement_candidates"] for g in gaps)


def test_raise_checks_both_projected_slots_for_the_same_person(db: sqlite3.Connection) -> None:
    _engagement(db, fte=0.25)
    db.execute("UPDATE staffing_requests SET headcount_needed=2")
    db.execute(
        """INSERT INTO allocations(id,request_id,slot_index,person_id,start_date,end_date,allocated_fte,status)
           VALUES ('SECOND','R-A',2,'Alex','2026-03-02','2026-03-31',0.25,'confirmed')"""
    )
    changed = _change(db, EvaluatedChangeAction(action_type="change_fte", target_req_id="R-A", new_fte=0.6))
    assert changed["status"] == "blocked"
    assert db.execute("SELECT SUM(allocated_fte) FROM allocations WHERE status='confirmed'").fetchone()[0] == 0.5


def test_blocked_raise_keeps_parallel_proposal_and_its_approvals(db: sqlite3.Connection) -> None:
    _engagement(db)
    _engagement(db, "B")
    plan = generate_staffing_plans(db, "R-A")["plans"][0]
    proposed = propose_plan_for_request(db, request_id="R-A", plan_dict=plan)
    db.execute("UPDATE allocations SET staff_approval_status='approved' WHERE plan_id=?", (proposed["plan_id"],))
    result = _change(db, EvaluatedChangeAction(action_type="change_fte", target_req_id="R-A", new_fte=1))
    assert result["applied"] is False
    assert db.execute("SELECT status FROM staffing_requests WHERE id='R-A'").fetchone()[0] == "proposed"
    assert tuple(db.execute(
        "SELECT status,staff_approval_status FROM allocations WHERE plan_id=?", (proposed["plan_id"],)
    ).fetchone()) == ("proposed", "approved")
    assert db.execute(
        "SELECT al_approval_status FROM staffing_plans WHERE id=?", (proposed["plan_id"],)
    ).fetchone()[0] == "draft"

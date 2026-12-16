"""Full-Loop Slack Socket Mode & Dry-Run Simulator E2E Tests (4 Roles, Block Kit, R9 Safety).

Exercises the exact same handlers, Block Kit builders, EventBus outbound bridge, and HTTP
simulator endpoints used in live Socket Mode — zero external network calls required.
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
from backend.core.seed import seed_database
from backend.domains.analytics.qa_agent import LeadershipQAResult, LeadershipQATrace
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
from backend.domains.slack.bridge import slack_bridge
from backend.domains.slack.handlers import clear_seen_events
from backend.domains.slack.transport import RecordingDryRunTransport, set_slack_transport
from backend.domains.staffing.cutover.agent import ChangeOfPlanAgent, ChangeOfPlanRunTrace
from backend.domains.staffing.cutover.rules import evaluate_change_of_plan
from backend.domains.staffing.cutover.schemas import (
    ActionParam,
    LLMChangeAction,
    LLMChangeOfPlanExtraction,
)
from backend.main import app


@pytest.fixture()
def slack_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, Path, RecordingDryRunTransport], None, None]:
    db_file = tmp_path / "e2e_slack.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SLACK_BOT_TOKEN", "")
    monkeypatch.setenv("SLACK_APP_TOKEN", "")
    monkeypatch.setenv("SLACK_REQUESTS_CHANNEL", "")
    monkeypatch.setenv("SLACK_SM_CHANNEL", "")
    monkeypatch.setenv("SLACK_LEADERSHIP_CHANNEL", "")
    monkeypatch.setenv("SLACK_DEMO_MIRROR_CHANNEL", "")
    get_settings.cache_clear()

    conn = connect(db_file)
    seed_database(conn, scenario="golden_1b", include_showcase_queue=False)
    conn.close()

    clear_seen_events()
    slack_bridge.reset_dedup()
    tx = RecordingDryRunTransport()
    set_slack_transport(tx)

    monkeypatch.setattr(
        "backend.domains.intake.router.compose_natural_thread_reply",
        lambda **kwargs: (str(kwargs.get("fallback_text") or "OK"), 1.0),
    )
    # Prevent background Mistral API brief calls during offline tests
    monkeypatch.setattr("backend.domains.staffing.orchestrator.maybe_generate_briefs_bg", lambda _pid: None)

    with TestClient(app) as client:
        yield client, db_file, tx

    get_settings.cache_clear()


def _install_scripted_intake(monkeypatch: pytest.MonkeyPatch, steps: list[Any]) -> None:
    queue = list(steps)

    def _fake_init(self: Any, **kwargs: Any) -> None:
        self.default_model = "mistral-large-latest"

    def _fake_run(
        self: Any,
        user_message: str,
        *,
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
            prompt_tokens=80,
            completion_tokens=30,
            cost_usd=0.0,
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
        ev = evaluate_change_of_plan(raw, active_plan=active_plan, reference_date=reference_date or dt.date(2026, 3, 20))
        return ChangeOfPlanRunTrace(
            model="mistral-large-latest",
            prompt_version="v1",
            schema_valid=True,
            evaluated=ev,
            raw_extraction=raw,
            input_prompt=user_message,
            raw_llm_json=raw.model_dump_json(),
            latency_ms=5.0,
            prompt_tokens=90,
            completion_tokens=40,
            cost_usd=0.0,
        )

    monkeypatch.setattr(ChangeOfPlanAgent, "__init__", _fake_init)
    monkeypatch.setattr(ChangeOfPlanAgent, "run", _fake_run)


def test_slack_status_and_full_4role_split_screen_lifecycle(
    slack_env: tuple[TestClient, Path, RecordingDryRunTransport],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Full split-screen flow:
    1. AL posts incomplete request in Slack #staffing-requests -> T1 reply in Slack thread & visible in Web UI
    2. AL clarifies in SAME Slack thread -> T1b moves request to `ready`
    3. SM proposes plan in Web UI -> EventBus auto-sends Specialist Check-in Block Kit DM
    4. Specialist declines via Slack Modal -> DM updated in-place, plan superseded
    5. SM proposes replacement -> Specialist accepts via Slack button -> auto-posts R9-safe AL Approval card in AL thread
    6. AL clicks Approve button -> auto-confirms staffing, posts confirmation recap + Briefs delivered to Slack
    7. AL replies in SAME Slack thread with a Change of Plan -> routes to T2 & updates Slack + DB
    """
    client, db_file, tx = slack_env
    st = client.get("/api/slack/status").json()
    assert st["mode"] == "dry_run_simulator"
    assert st["slack_enabled"] is False

    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="SlackBNP",
                contract_value_usd=300000.0,
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        headcount_needed=1,
                        fte_per_slot=1.0,
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag", "python"],
                    )
                ],
            ),
            LLMCorrectionPatch(
                intent="clarification_reply",
                operations=[
                    PatchOperation(target_index=0, field="start_date", value="2026-04-06"),
                    PatchOperation(target_index=0, field="end_date", value="2026-05-29"),
                ],
            ),
        ],
    )

    # 1. AL posts initial request in Slack #staffing-requests
    m1 = client.post(
        "/api/slack/simulate/message",
        json={
            "channel_id": "C-STAFF-REQ",
            "message_ts": "1710000001.000100",
            "text": "<@UBOT> Besoin d'un Applied AI RAG pour SlackBNP EMEA remote",
            "user_name": "Gabriel Moreau",
        },
    ).json()
    assert m1["route"] == "t1_intake"
    pid = m1["project_id"]
    tid = m1["thread_id"]
    assert pid is not None
    assert m1["slack_message"]["channel"] == "C-STAFF-REQ"
    assert m1["slack_message"]["thread_ts"] == "1710000001.000100"

    # Web UI immediately sees the Slack-originated thread!
    web_thread = client.get(f"/api/intake/threads/{tid}").json()
    assert web_thread["channel_type"] == "slack"
    assert web_thread["external_channel_id"] == "C-STAFF-REQ"
    assert len(web_thread["messages"]) == 2

    # 2. AL clarifies dates in the SAME Slack thread -> T1b -> ready!
    m2 = client.post(
        "/api/slack/simulate/message",
        json={
            "channel_id": "C-STAFF-REQ",
            "thread_ts": "1710000001.000100",
            "message_ts": "1710000002.000200",
            "text": "Du 6 avril au 29 mai 2026",
            "user_name": "Gabriel Moreau",
        },
    ).json()
    assert m2["route"] == "t1b_intake_patch"
    rid = m2["persisted"]["request_ids"][0]

    # 3. EventBus bridge auto-sends SM triage card with Top #1 1-click button + Cockpit deep-link!
    sm_ready_cards = [
        m
        for m in tx.list_outbox()
        if m.get("metadata", {}).get("kind") == "sm_ready_request"
        and m.get("metadata", {}).get("request_id") == rid
    ]
    assert len(sm_ready_cards) == 1
    sm_card = sm_ready_cards[0]
    sm_blob = json.dumps(sm_card["blocks"])
    assert f"/?role=sm&project={pid}&request={rid}" in sm_blob
    button = next(
        el for block in sm_card["blocks"] for el in block.get("elements", [])
        if el.get("action_id") == "sm_propose_top1"
    )
    assert button["value"].startswith(f"{rid}:")

    # SM clicks 1-click Top #1 button in Slack -> proposes plan & auto-sends Specialist Check-in DM!
    top1_res = client.post(
        "/api/slack/simulate/action",
        json={
            "action_id": "sm_propose_top1",
            "value": button["value"],
            "channel_id": sm_card["channel"],
            "message_ts": sm_card["ts"],
        },
    ).json()
    assert top1_res["action"] == "sm_propose_top1"
    assert top1_res["slack_update"]["op"] == "update_message"
    alloc1 = top1_res["result"]["allocation_ids"][0]

    outbox = client.get("/api/slack/outbox").json()["messages"]
    checkin_cards = [m for m in outbox if m.get("metadata", {}).get("kind") == "staff_checkin"]
    assert len(checkin_cards) == 1
    card1 = checkin_cards[0]
    # Strict R9 isolation: specialist DMs must NEVER leak into the AL project channel!
    assert card1["channel"] == "#demo-specialist-dms"
    assert card1["channel"] != "C-STAFF-REQ"
    action_ids = [
        el["action_id"]
        for b in card1["blocks"]
        if b.get("type") == "actions"
        for el in b.get("elements", [])
    ]
    assert action_ids == ["staff_checkin_accept", "staff_checkin_decline"]

    # 4. Specialist clicks Decline button with trigger_id -> opens Slack Modal, then submits reason!
    open_modal_res = client.post(
        "/api/slack/simulate/action",
        json={
            "action_id": "staff_checkin_decline",
            "value": alloc1,
            "channel_id": card1["channel"],
            "message_ts": card1["ts"],
            "trigger_id": "TRIG-999",
        },
    ).json()
    assert open_modal_res["action"] == "modal_opened"
    modal_meta = open_modal_res["slack_modal"]["view"]["private_metadata"]

    decline_res = client.post(
        "/api/slack/simulate/view",
        json={
            "callback_id": "modal_staff_decline_submit",
            "private_metadata": modal_meta,
            "reason": "Déjà en atelier client toute la semaine du 6 avril",
        },
    ).json()
    assert decline_res["action"] == "staff_declined_with_constraint"
    assert decline_res["slack_update"]["op"] == "update_message"
    assert any(
        m.get("metadata", {}).get("kind") == "sm_action_required"
        and m.get("metadata", {}).get("event_kind") == "staff_declined"
        for m in tx.list_outbox()
    )

    # 5. SM proposes replacement -> Specialist clicks Accept -> auto-posts R9-safe AL Approval card in AL's thread!
    plans2 = client.get(f"/api/staffing/requests/{rid}/plans").json()["plans"]
    prop2 = client.post(f"/api/staffing/requests/{rid}/propose", json={"plan": plans2[0]}).json()
    alloc2 = prop2["allocation_ids"][0]
    plan2_id = prop2["plan_id"]

    card2 = next(
        m
        for m in tx.list_outbox()
        if m.get("metadata", {}).get("kind") == "staff_checkin"
        and m.get("metadata", {}).get("allocation_id") == alloc2
    )

    acc_res = client.post(
        "/api/slack/simulate/action",
        json={
            "action_id": "staff_checkin_accept",
            "value": alloc2,
            "channel_id": card2["channel"],
            "message_ts": card2["ts"],
        },
    ).json()
    assert acc_res["result"]["promoted_to_al"] is True

    al_cards = [
        m
        for m in tx.list_outbox()
        if m.get("metadata", {}).get("kind") == "al_approval"
        and m.get("metadata", {}).get("plan_id") == plan2_id
    ]
    assert len(al_cards) == 1
    al_card = al_cards[0]
    # Delivered right into the AL's original Slack thread!
    assert al_card["channel"] == "C-STAFF-REQ"
    assert al_card["thread_ts"] == "1710000001.000100"
    # Strict R9 check: zero internal leakage strings in AL Block Kit payload
    al_blob = json.dumps(al_card["blocks"]).lower()
    assert "customer y" not in al_blob and "overbook" not in al_blob and "collision" not in al_blob

    # 6. AL clicks Approve button -> auto-confirms staffing + posts confirmation recap in AL Slack thread!
    al_ok = client.post(
        "/api/slack/simulate/action",
        json={
            "action_id": "al_plan_approve",
            "value": plan2_id,
            "channel_id": al_card["channel"],
            "message_ts": al_card["ts"],
        },
    ).json()
    assert al_ok["result"]["auto_confirmed"] is True

    conf_cards = [m for m in tx.list_outbox() if m.get("metadata", {}).get("kind") == "plan_confirmed"]
    assert len(conf_cards) == 1
    assert conf_cards[0]["thread_ts"] == "1710000001.000100"

    # Trigger brief persistence with stubbed BriefAgent -> auto-delivers Client Brief & Staff Brief into Slack!
    class _StubBriefAgent(BriefAgent):
        def __init__(self) -> None:
            pass

        def run(self, *, brief_type: Any, context: dict[str, Any], output_language: Any = "fr", **kwargs: Any) -> BriefRunTrace:
            return BriefRunTrace(
                model="stub",
                prompt_version="v1",
                schema_valid=True,
                raw_output=None,
                evaluated=EvaluatedBriefResult(
                    brief_type=brief_type,
                    output_language=output_language,
                    status="generated",
                    subject="Brief",
                    body=f"Brief {brief_type} for {context.get('customer_name')}",
                ),
                input_prompt="",
                raw_llm_json="{}",
                latency_ms=1.0,
                prompt_tokens=10,
                completion_tokens=10,
                cost_usd=0.0,
            )

    generate_and_persist_project_briefs(pid, output_language="fr", agent=_StubBriefAgent())
    brief_kinds = {m.get("metadata", {}).get("kind") for m in tx.list_outbox()}
    assert "client_brief" in brief_kinds
    assert "staff_mission" in brief_kinds

    # 7. AL posts Change of Plan in the SAME Slack thread -> routes automatically to T2!
    _install_scripted_t2(
        monkeypatch,
        [
            LLMChangeOfPlanExtraction(
                intent="change_of_plan",
                actions=[
                    LLMChangeAction(
                        action_type="extend_end_date",
                        params=[
                            ActionParam(key="target_req_id", value=rid),
                            ActionParam(key="new_end_date", value="2026-06-30"),
                        ],
                    )
                ],
            )
        ],
    )
    m3 = client.post(
        "/api/slack/simulate/message",
        json={
            "channel_id": "C-STAFF-REQ",
            "thread_ts": "1710000001.000100",
            "message_ts": "1710000003.000300",
            "text": "On prolonge jusqu'au 30 juin !",
            "user_name": "Gabriel Moreau",
            "reference_date": "2026-04-15",
        },
    ).json()
    assert m3["route"] == "t2_change_of_plan"
    assert any(
        m.get("metadata", {}).get("kind") == "sm_action_required"
        and m.get("metadata", {}).get("event_kind") == "t2_cutover"
        for m in tx.list_outbox()
    )

    conn = connect(db_file)
    assert conn.execute("SELECT end_date FROM staffing_requests WHERE id = ?", (rid,)).fetchone()[0] == "2026-06-30"
    conn.close()


def test_slack_dedup_slash_commands_leadership_qa_and_alert_ack(
    slack_env: tuple[TestClient, Path, RecordingDryRunTransport],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Slack retry deduplication, `/staffing-qa` T5 KPI blocks, `/staffing` command, and Alert Ack."""
    client, db_file, tx = slack_env

    # Stub T5 Leadership QA Agent
    class _StubQA:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def run(self, question: str, *, conn: Any, **kwargs: Any) -> LeadershipQATrace:
            return LeadershipQATrace(
                model="mistral-large-latest",
                prompt_version="v1",
                schema_valid=True,
                result=LeadershipQAResult(
                    intent="kpi_answer",
                    answer_md=(
                        "Taux de staffing EMEA : **82%** sur 420 profils.\n\n"
                        "| Région | Actifs | Utilisation |\n"
                        "|--------|--------|-------------|\n"
                        "| EMEA | 189 | 69,8 % |\n"
                        "| APAC | 65 | 68,5 % |"
                    ),
                    cited_tools=["get_contract_staffing_kpis"],
                ),
                tool_calls=[{"name": "get_contract_staffing_kpis", "arguments": {"region": "EMEA"}}],
                input_prompt=question,
                raw_llm_json="{}",
                latency_ms=120.0,
                prompt_tokens=100,
                completion_tokens=40,
                cost_usd=0.0,
            )

    monkeypatch.setattr("backend.domains.slack.handlers.LeadershipQAAgent", _StubQA)

    # 1. `/staffing-qa` runs T5 Leadership QA and posts Block Kit KPI card
    qa_res = client.post(
        "/api/slack/simulate/command",
        json={
            "command": "/staffing-qa",
            "text": "Quel est notre taux de staffing EMEA ?",
            "channel_id": "C-LEADERSHIP",
            "user_name": "Claire Delacroix",
        },
    ).json()
    assert qa_res["route"] == "t5_leadership_qa"
    assert "82%" in qa_res["slack_message"]["text"]
    assert any(b.get("type") == "header" for b in qa_res["slack_message"]["blocks"])
    section_texts = [
        b["text"]["text"] for b in qa_res["slack_message"]["blocks"] if b.get("type") == "section"
    ]
    assert any(
        "*82%*" in t and "**" not in t and "|--------|" not in t and "• *EMEA* — Actifs : 189 · Utilisation : 69,8 %" in t
        for t in section_texts
    )

    # 2. Retry deduplication: same (channel_id, message_ts) sent twice is ignored on retry!
    dup1 = client.post(
        "/api/slack/simulate/message",
        json={
            "channel_id": "#leadership-staffing",
            "message_ts": "1710000099.000001",
            "text": "Demande non couverte EMEA ?",
            "user_name": "Claire Delacroix",
        },
    ).json()
    assert dup1["route"] == "t5_leadership_qa"
    dup2 = client.post(
        "/api/slack/simulate/message",
        json={
            "channel_id": "#leadership-staffing",
            "message_ts": "1710000099.000001",
            "text": "Demande non couverte EMEA ?",
            "user_name": "Claire Delacroix",
        },
    ).json()
    assert dup2["ignored"] is True
    assert dup2["reason"] == "duplicate_retry"

    # 3. Proactive Leadership alert -> outbound Slack alert card + Acknowledge button updates DB!
    _install_scripted_intake(
        monkeypatch,
        [
            LLMIntakeExtraction(
                intent="staffing_request",
                customer_name="AlertCo",
                requests=[
                    LLMExtractedRequest(
                        kind="delivery",
                        start_date="2026-04-06",
                        end_date="2026-05-29",
                        region="EMEA",
                        work_mode="remote_ok",
                        primary_skill_slugs=["rag"],
                    )
                ],
            )
        ],
    )
    cmd_res = client.post(
        "/api/slack/simulate/command",
        json={
            "command": "/staffing",
            "text": "1 Applied AI RAG pour AlertCo avril-mai EMEA",
            "channel_id": "C-STAFF-REQ",
            "user_name": "Gabriel Moreau",
        },
    ).json()
    rid = cmd_res["persisted"]["request_ids"][0]
    esc = client.post(
        f"/api/staffing/requests/{rid}/escalate-unfilled",
        json={"reason": "Pénurie RAG senior sur la fenêtre"},
    ).json()
    alert_id = esc["alert_id"]

    alert_cards = [
        m for m in tx.list_outbox() if m.get("metadata", {}).get("kind") == "leadership_alert" and m.get("metadata", {}).get("alert_id") == alert_id
    ]
    assert len(alert_cards) == 1
    ack_res = client.post(
        "/api/slack/simulate/action",
        json={
            "action_id": "leadership_alert_ack",
            "value": alert_id,
            "channel_id": alert_cards[0]["channel"],
            "message_ts": alert_cards[0]["ts"],
        },
    ).json()
    assert ack_res["action"] == "leadership_ack"

    conn = connect(db_file)
    assert conn.execute("SELECT status FROM leadership_alerts WHERE id = ?", (alert_id,)).fetchone()[0] == "acknowledged"
    conn.close()

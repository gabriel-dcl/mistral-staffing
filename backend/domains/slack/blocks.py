"""Declarative Slack Block Kit Builders for Mistral Staffing (R9-safe, <= 3000 chars/section)."""

from __future__ import annotations

import re
from typing import Any

# Action IDs shared between Block Kit builders and interactive handlers
ACTION_STAFF_ACCEPT = "staff_checkin_accept"
ACTION_STAFF_DECLINE = "staff_checkin_decline"
ACTION_AL_APPROVE = "al_plan_approve"
ACTION_AL_REJECT = "al_plan_reject"
ACTION_LEADERSHIP_ACK = "leadership_alert_ack"
ACTION_SM_PROPOSE_TOP1 = "sm_propose_top1"
ACTION_OPEN_COCKPIT_LINK = "open_cockpit_link"

MODAL_STAFF_DECLINE = "modal_staff_decline_submit"
MODAL_AL_REJECT = "modal_al_reject_submit"


_MD_HEADING_RE = re.compile(r"(?m)^#{1,6}\s+(.+)$")
_MD_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?\s*$")


def _split_md_table_row(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _convert_md_tables_to_slack_bullets(text: str) -> str:
    """Slack `mrkdwn` does not support Markdown pipe tables; render them as clean bullets."""
    lines = text.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        if (
            i + 1 < len(lines)
            and "|" in lines[i]
            and _MD_TABLE_SEP_RE.match(lines[i + 1])
        ):
            headers = _split_md_table_row(lines[i])
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                cells = _split_md_table_row(lines[i])
                if cells:
                    lead = f"*{cells[0]}*" if cells[0] else ""
                    pairs = [
                        f"{headers[idx]} : {val}" if idx < len(headers) and headers[idx] else val
                        for idx, val in enumerate(cells[1:], start=1)
                        if val
                    ]
                    if lead and pairs:
                        out.append(f"• {lead} — {' · '.join(pairs)}")
                    elif lead:
                        out.append(f"• {lead}")
                    elif pairs:
                        out.append(f"• {' · '.join(pairs)}")
                i += 1
            continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def _md_to_slack_mrkdwn(text: str) -> str:
    """Convert standard GitHub Markdown (`**bold**`, `### Heading`, pipe tables) into clean Slack `mrkdwn`."""
    if not text:
        return ""
    out = _convert_md_tables_to_slack_bullets(text)
    out = _MD_HEADING_RE.sub(r"*\1*", out)
    out = _MD_BOLD_RE.sub(r"*\1*", out)
    return out


def _truncate(text: str, limit: int = 2850) -> str:
    clean = (text or "").strip()
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _format_workload(kind: str, work_mode: str | None, fte: float, adhoc_hours: float) -> str:
    if kind == "workshop":
        hrs = adhoc_hours if adhoc_hours > 0 else 1.0
        hrs_str = f"{int(hrs)}h" if hrs == int(hrs) else f"{hrs:.1f}h"
        if work_mode == "hard_onsite":
            return f"Workshop {hrs_str} (sur site · {round(fte * 100)}% FTE)"
        return f"Workshop {hrs_str} (remote)"
    return f"{round(fte * 100)}% FTE"


def build_intake_status_blocks(
    *,
    reply_text: str,
    route: str,
    evaluated: dict[str, Any] | None = None,
    project_id: str | None = None,
    app_url: str = "http://127.0.0.1:5173",
) -> list[dict[str, Any]]:
    """Rich Block Kit reply for T1 / T1b intake & T2 change-of-plan threads."""
    blocks: list[dict[str, Any]] = [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": _truncate(_md_to_slack_mrkdwn(reply_text))},
        }
    ]
    reqs = (evaluated or {}).get("requests") or []
    if reqs and route in ("t1_intake", "t1b_intake_patch"):
        summary_lines: list[str] = []
        for idx, r in enumerate(reqs, start=1):
            kind = str(r.get("kind") or "delivery")
            hc = int(r.get("headcount_needed") or 1)
            fte = float(r.get("fte_per_slot") or 0.0)
            adhoc = float(r.get("adhoc_hours") or 0.0)
            wm = str(r.get("work_mode") or "remote_ok")
            wl = _format_workload(kind, wm, fte, adhoc)
            sd = r.get("start_date")
            ed = r.get("end_date")
            if sd and ed:
                dates = f"{sd} → {ed}"
            elif sd:
                dates = f"{sd} → fin à préciser"
            elif ed:
                dates = f"début à préciser → {ed}"
            else:
                dates = "dates à préciser"
            loc = str(r.get("region") or "région ?")
            if r.get("city"):
                loc += f" ({r['city']})"
            st = str(r.get("status") or "needs_info")
            st_icon = "🟢" if st == "ready" else "🟡"
            summary_lines.append(f"{st_icon} *Rôle {idx}* · `{kind}` · {hc}x · {wl} · {dates} · {loc} · `{st}`")
        blocks.append({"type": "divider"})
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": _truncate("\n".join(summary_lines))},
            }
        )
    elif route == "t2_change_of_plan" and evaluated:
        regime = evaluated.get("timing_regime") or "pre_kickoff"
        cut = evaluated.get("cutover_date") or "immédiat"
        acts = [str(a.get("action_type")) for a in (evaluated.get("actions") or []) if a.get("action_type")]
        if acts:
            blocks.append(
                {
                    "type": "context",
                    "elements": [
                        {
                            "type": "mrkdwn",
                            "text": f"🔄 *Change of Plan (T2)* · `{', '.join(acts)}` · Régime `{regime}` · Cutover `{cut}`",
                        }
                    ],
                }
            )

    if project_id:
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"Projet `{project_id}` · <{app_url}/?role=al|Ouvrir le Cockpit Mistral Staffing>",
                    }
                ],
            }
        )
    return blocks


def build_staff_checkin_blocks(
    *,
    allocation_id: str,
    person_name: str,
    customer_name: str,
    project_title: str,
    kind: str,
    work_mode: str | None,
    city: str | None,
    region: str | None,
    start_date: str,
    end_date: str,
    allocated_fte: float,
    adhoc_hours: float,
    role_in_slot: str,
    plan_title: str,
    app_url: str = "http://127.0.0.1:5173",
    demo_target_label: str | None = None,
) -> list[dict[str, Any]]:
    """Interactive Specialist Check-in DM card with 1-click Accept / Decline buttons."""
    header = f"👋 Check-in Staffing · {customer_name}"
    if demo_target_label:
        header = f"[DM → {demo_target_label}] {header}"
    wl = _format_workload(kind, work_mode, allocated_fte, adhoc_hours)
    loc = f"{region or 'EMEA'}" + (f" · {city}" if city else "") + f" (`{work_mode or 'remote_ok'}`)"
    role_tag = f" · _{role_in_slot}_" if role_in_slot and role_in_slot != "primary" else ""
    return [
        {"type": "header", "text": {"type": "plain_text", "text": _truncate(header, 145)}},
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"Salut *{person_name}* ! Sarah (Staffing Manager) te propose sur *{customer_name}* "
                    f"(_{project_title}_) — plan *{plan_title}*{role_tag}."
                ),
            },
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Période*\n{start_date} → {end_date}"},
                {"type": "mrkdwn", "text": f"*Charge*\n{wl}"},
                {"type": "mrkdwn", "text": f"*Type*\n`{kind}`"},
                {"type": "mrkdwn", "text": f"*Lieu / Mode*\n{loc}"},
            ],
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "style": "primary",
                    "text": {"type": "plain_text", "text": "✅ Confirmer ma dispo"},
                    "action_id": ACTION_STAFF_ACCEPT,
                    "value": allocation_id,
                },
                {
                    "type": "button",
                    "style": "danger",
                    "text": {"type": "plain_text", "text": "❌ Décliner / Contrainte"},
                    "action_id": ACTION_STAFF_DECLINE,
                    "value": allocation_id,
                },
            ],
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Allocation `{allocation_id}` · <{app_url.rstrip('/')}/?role=staff|Voir mon espace Spécialiste>",
                }
            ],
        },
    ]


def build_staff_checkin_resolved_blocks(
    *,
    allocation_id: str,
    person_name: str,
    customer_name: str,
    decision: str,
    feedback: str | None = None,
    promoted_to_al: bool = False,
) -> list[dict[str, Any]]:
    """In-place updated DM card once specialist has accepted or declined (buttons removed)."""
    if decision == "approved":
        tail = (
            "\n➡️ Toute l'équipe a validé : la proposition vient d'être transmise à l'Account Lead."
            if promoted_to_al
            else "\n⏳ En attente de la confirmation des autres membres du plan."
        )
        body = f"✅ *{person_name}* a confirmé sa disponibilité pour *{customer_name}*.{tail}"
    else:
        reason = f" — _« {feedback} »_" if feedback else ""
        body = (
            f"❌ *{person_name}* a décliné l'affectation sur *{customer_name}*{reason}.\n"
            "🔁 Le Staffing Manager est notifié pour proposer un remplaçant."
        )
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": _truncate(body)}},
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"Allocation `{allocation_id}` · Statut mis à jour"}],
        },
    ]


def build_al_approval_blocks(
    *,
    plan_id: str,
    plan_title: str,
    strategy: str,
    customer_name: str,
    kind: str,
    work_mode: str | None,
    slots: list[dict[str, Any]],
    app_url: str = "http://127.0.0.1:5173",
) -> list[dict[str, Any]]:
    """R9-safe Account Lead Approval card sent ONLY after all specialists confirm availability.

    Strictly omits internal trade-off notes, competing customers, or utilization pressures.
    """
    slot_lines: list[str] = []
    for s in slots:
        wl = _format_workload(
            kind,
            work_mode,
            float(s.get("allocated_fte") or 0.0),
            float(s.get("adhoc_hours") or 0.0),
        )
        role_lbl = str(s.get("role_in_slot") or "primary")
        role_suffix = f" ({role_lbl})" if role_lbl != "primary" else ""
        slot_lines.append(
            f"• *{s['full_name']}*{role_suffix} — {s['start_date']} → {s['end_date']} · {wl} ✅"
        )
    return [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": _truncate(f"🚀 Équipe disponible · {customer_name}", 145)},
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"L'équipe pressentie pour *{customer_name}* a confirmé sa disponibilité "
                    f"(*{plan_title}* · stratégie `{strategy}`) :\n" + "\n".join(slot_lines)
                ),
            },
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "style": "primary",
                    "text": {"type": "plain_text", "text": "✅ Approuver & Confirmer le staffing"},
                    "action_id": ACTION_AL_APPROVE,
                    "value": plan_id,
                },
                {
                    "type": "button",
                    "style": "danger",
                    "text": {"type": "plain_text", "text": "↩️ Demander un autre profil"},
                    "action_id": ACTION_AL_REJECT,
                    "value": plan_id,
                },
            ],
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Plan `{plan_id}` · Validation auto-confirme le staffing et génère le brief client · <{app_url.rstrip('/')}/?role=al&page=approvals|Ouvrir le Cockpit>",
                }
            ],
        },
    ]


def build_al_approval_resolved_blocks(
    *,
    plan_id: str,
    plan_title: str,
    customer_name: str,
    decision: str,
    reason: str | None = None,
    auto_confirmed: bool = False,
) -> list[dict[str, Any]]:
    """In-place updated AL approval card after approve/reject click."""
    if decision == "approved":
        suffix = " Le staffing est confirmé et le brief client est en cours de génération." if auto_confirmed else ""
        body = f"✅ Plan *{plan_title}* approuvé pour *{customer_name}*.{suffix}"
    else:
        why = f" — _« {reason} »_" if reason else ""
        body = (
            f"↩️ Plan *{plan_title}* refusé pour *{customer_name}*{why}.\n"
            "Le Staffing Manager a été alerté pour préparer une alternative."
        )
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": _truncate(body)}},
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"Plan `{plan_id}` · Décision enregistrée"}],
        },
    ]


def build_plan_confirmed_blocks(
    *,
    customer_name: str,
    plan_title: str,
    kind: str,
    work_mode: str | None,
    slots: list[dict[str, Any]],
    request_id: str,
    app_url: str = "http://127.0.0.1:5173",
) -> list[dict[str, Any]]:
    """Confirmation recap posted in AL Slack thread after auto-confirm."""
    lines = [
        f"• *{s['full_name']}* ({s['start_date']} → {s['end_date']}, "
        f"{_format_workload(kind, work_mode, float(s.get('allocated_fte') or 0.0), float(s.get('adhoc_hours') or 0.0))})"
        for s in slots
    ]
    return [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"🎉 *Staffing confirmé pour {customer_name}* — *{plan_title}*\n"
                    + "\n".join(lines)
                ),
            },
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Demande `{request_id}` · <{app_url.rstrip('/')}/?role=al&page=briefs|Ouvrir les Briefs & Calendrier .ics>",
                }
            ],
        },
    ]


def build_client_brief_blocks(
    *,
    customer_name: str,
    content_md: str,
    project_id: str,
    app_url: str = "http://127.0.0.1:5173",
) -> list[dict[str, Any]]:
    """R9 external-safe Client Brief card delivered to Account Lead ready to copy-paste."""
    return [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": _truncate(f"📄 Client Brief prêt · {customer_name}", 145)},
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": _truncate(_md_to_slack_mrkdwn(content_md))},
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"🔒 External-safe (R9 vérifié) · Projet `{project_id}` · Relire avant envoi client · <{app_url.rstrip('/')}/?role=al&page=briefs|Copier depuis le Cockpit>",
                }
            ],
        },
    ]


def build_staff_brief_blocks(
    *,
    person_name: str,
    customer_name: str,
    recipient_role: str,
    content_md: str,
    app_url: str = "http://127.0.0.1:5173",
    demo_target_label: str | None = None,
) -> list[dict[str, Any]]:
    """Mission or Handover Brief delivered to a confirmed Specialist."""
    label = "Brief de passation (Handover)" if recipient_role == "staff_handover" else "Brief de mission"
    header = f"📋 {label} · {customer_name}"
    if demo_target_label:
        header = f"[DM → {demo_target_label}] {header}"
    return [
        {"type": "header", "text": {"type": "plain_text", "text": _truncate(header, 145)}},
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": _truncate(f"Pour *{person_name}* :\n\n{_md_to_slack_mrkdwn(content_md)}")},
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Interne Mistral · <{app_url.rstrip('/')}/?role=staff|Télécharger .ics dans l'espace Spécialiste>",
                }
            ],
        },
    ]


def build_leadership_qa_blocks(
    *,
    question: str,
    result_dict: dict[str, Any],
    tool_calls: list[dict[str, Any]],
    model: str,
    latency_ms: float,
) -> list[dict[str, Any]]:
    """Executive KPI Q&A Block Kit response powered by T5 Function Calling."""
    answer = str(result_dict.get("answer_md") or result_dict.get("answer") or "Aucune donnée disponible.")
    tools_used = sorted({str(tc.get("name") or tc.get("tool") or "") for tc in tool_calls if tc})
    tools_str = ", ".join(f"`{t}`" for t in tools_used if t) or "`sql_kpi_tools`"
    return [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": "📊 Mistral Staffing — Leadership Q&A"},
        },
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"_Question :_ {_truncate(question, 240)}"}],
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": _truncate(_md_to_slack_mrkdwn(answer))},
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"SQL déterministe ({tools_str}) · `{model}` · {round(latency_ms)} ms",
                }
            ],
        },
    ]


def build_leadership_alert_blocks(
    *,
    alert_id: str,
    alert_type: str,
    severity: str,
    region: str | None,
    summary_md: str,
    app_url: str = "http://127.0.0.1:5173",
) -> list[dict[str, Any]]:
    """Proactive Leadership alert card with 1-click Acknowledge button."""
    icon = "🚨" if severity == "critical" else "⚠️"
    reg_tag = f" · {region}" if region else ""
    return [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": _truncate(f"{icon} Alerte Staffing ({alert_type}{reg_tag})", 145)},
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": _truncate(_md_to_slack_mrkdwn(summary_md))},
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "✓ Prendre en compte"},
                    "action_id": ACTION_LEADERSHIP_ACK,
                    "value": alert_id,
                }
            ],
        },
        {
            "type": "context",
            "elements": [
                {"type": "mrkdwn", "text": f"Alerte `{alert_id}` · <{app_url.rstrip('/')}/?role=lead|Ouvrir la vue Leadership>"}
            ],
        },
    ]


def build_reason_modal(
    *,
    callback_id: str,
    private_metadata: str,
    title: str,
    label: str,
    placeholder: str,
) -> dict[str, Any]:
    """Compact Slack modal to capture decline/rejection feedback cleanly."""
    return {
        "type": "modal",
        "callback_id": callback_id,
        "private_metadata": private_metadata,
        "title": {"type": "plain_text", "text": _truncate(title, 24)},
        "submit": {"type": "plain_text", "text": "Envoyer"},
        "close": {"type": "plain_text", "text": "Annuler"},
        "blocks": [
            {
                "type": "input",
                "block_id": "reason_block",
                "element": {
                    "type": "plain_text_input",
                    "action_id": "reason_input",
                    "multiline": True,
                    "placeholder": {"type": "plain_text", "text": _truncate(placeholder, 140)},
                },
                "label": {"type": "plain_text", "text": _truncate(label, 48)},
            }
        ],
    }


def _sm_cockpit_url(app_url: str, *, project_id: str, request_id: str | None = None) -> str:
    base = app_url.rstrip("/")
    if request_id:
        return f"{base}/?role=sm&project={project_id}&request={request_id}"
    return f"{base}/?role=sm&project={project_id}"


def build_sm_ready_request_blocks(
    *,
    request_id: str,
    project_id: str,
    customer_name: str,
    kind: str,
    headcount_needed: int,
    fte_per_slot: float,
    adhoc_hours: float,
    start_date: str | None,
    end_date: str | None,
    region: str | None,
    city: str | None,
    work_mode: str | None,
    skills_summary: str,
    top_plan: dict[str, Any] | None,
    preview_token: str | None = None,
    app_url: str = "http://127.0.0.1:5173",
    demo_prefix: bool = False,
) -> list[dict[str, Any]]:
    """Staffing Manager triage card when a request turns `ready` (Top #1 1-click + Cockpit deep link)."""
    title = f"📥 Demande prête à staffer · {customer_name}"
    if demo_prefix:
        title = f"[SM Ops] {title}"
    wl = _format_workload(kind, work_mode, fte_per_slot, adhoc_hours)
    dates = f"{start_date or '?'} → {end_date or '?'}"
    loc = f"{region or 'GLOBAL'}" + (f" · {city}" if city else "") + f" (`{work_mode or 'remote_ok'}`)"
    skills_line = _truncate(skills_summary or "à préciser", 180)

    cockpit_url = _sm_cockpit_url(app_url, project_id=project_id, request_id=request_id)
    actions: list[dict[str, Any]] = []
    match_preview = "⚠️ Aucun match complet 100% — arbitrage Plan B recommandé dans le Cockpit."
    if top_plan:
        strategy = str(top_plan.get("strategy") or "nominal")
        raw_fit = float(top_plan.get("fit_score") or 0.0)
        score = round(raw_fit * 100) if raw_fit <= 1.0 else round(raw_fit)
        names = ", ".join(
            dict.fromkeys(str(s.get("person_name") or "") for s in (top_plan.get("slots") or []) if s.get("person_name"))
        )
        match_preview = f"🎯 *Top match (#1)* : *{names or top_plan.get('title', 'Plan #1')}* (`{strategy}` · fit {score}%)"
        if strategy == "nominal" and preview_token:
            btn_lbl = f"⚡ Proposer Top #1 ({names})" if names and len(names) <= 28 else "⚡ Proposer Top #1"
            actions.append(
                {
                    "type": "button",
                    "style": "primary",
                    "text": {"type": "plain_text", "text": _truncate(btn_lbl, 72)},
                    "action_id": ACTION_SM_PROPOSE_TOP1,
                    "value": f"{request_id}:{preview_token}",
                }
            )
    actions.append(
        {
            "type": "button",
            "text": {"type": "plain_text", "text": "🔗 Ouvrir le Cockpit SM"},
            "action_id": ACTION_OPEN_COCKPIT_LINK,
            "url": cockpit_url,
        }
    )

    return [
        {"type": "header", "text": {"type": "plain_text", "text": _truncate(title, 145)}},
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Besoin*\n`{kind}` · {headcount_needed}x · {wl}"},
                {"type": "mrkdwn", "text": f"*Période*\n{dates}"},
                {"type": "mrkdwn", "text": f"*Zone / Mode*\n{loc}"},
                {"type": "mrkdwn", "text": f"*Compétences*\n{skills_line}"},
            ],
        },
        {"type": "section", "text": {"type": "mrkdwn", "text": _truncate(match_preview)}},
        {"type": "actions", "elements": actions},
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"Demande `{request_id}` · Projet `{project_id}`"}],
        },
    ]


def build_sm_ready_resolved_blocks(
    *,
    request_id: str,
    project_id: str,
    customer_name: str,
    plan_title: str,
    team_names: list[str],
    app_url: str = "http://127.0.0.1:5173",
) -> list[dict[str, Any]]:
    """In-place updated SM triage card after 1-click Top #1 proposal."""
    cockpit_url = _sm_cockpit_url(app_url, project_id=project_id, request_id=request_id)
    team = ", ".join(team_names) if team_names else "l'équipe"
    return [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"✅ *Plan « {plan_title} » proposé* pour *{customer_name}* ({team}).\n"
                    "Le DM Check-in vient d'être envoyé au(x) spécialiste(s)."
                ),
            },
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "🔗 Suivre dans le Cockpit SM"},
                    "action_id": ACTION_OPEN_COCKPIT_LINK,
                    "url": cockpit_url,
                }
            ],
        },
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"Demande `{request_id}` · Proposé via Slack 1-clic"}],
        },
    ]


def build_sm_action_required_blocks(
    *,
    event_kind: str,
    customer_name: str,
    project_id: str,
    request_id: str | None,
    headline: str,
    details: str,
    cta_label: str = "🔗 Ouvrir le Cockpit SM",
    app_url: str = "http://127.0.0.1:5173",
    demo_prefix: bool = False,
) -> list[dict[str, Any]]:
    """Staffing Manager alert card for specialist decline, AL rejection, or T2 change-of-plan cutover."""
    title = f"[SM Ops] {headline}" if demo_prefix else headline
    cockpit_url = _sm_cockpit_url(app_url, project_id=project_id, request_id=request_id)
    return [
        {"type": "header", "text": {"type": "plain_text", "text": _truncate(title, 145)}},
        {"type": "section", "text": {"type": "mrkdwn", "text": _truncate(details)}},
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "style": "primary",
                    "text": {"type": "plain_text", "text": _truncate(cta_label, 72)},
                    "action_id": ACTION_OPEN_COCKPIT_LINK,
                    "url": cockpit_url,
                }
            ],
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Action SM (`{event_kind}`) · {customer_name} · Projet `{project_id}`"
                    + (f" · Demande `{request_id}`" if request_id else ""),
                }
            ],
        },
    ]

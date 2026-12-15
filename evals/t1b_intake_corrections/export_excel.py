"""Export `evals/t1b_intake_corrections/dataset.json` to a clean, color-coded Excel sheet for human review."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

HERE = Path(__file__).parent
DATASET_PATH = HERE / "dataset.json"
XLSX_PATH = HERE / "corrections_review.xlsx"

TIER_LABELS = {
    "1_ultra_simple": ("1. Ultra Simple", "D1FAE5"),
    "2_realistic": ("2. Cas Cohérents", "DBEAFE"),
    "3_edge_and_chained": ("3. Cas Limites & Multi-Tours", "FEF3C7"),
    "4_security_and_forbidden": ("4. Sécurité / Interdit", "FEE2E2"),
    "5_natural_qa": ("5. Dialogue Naturel (Q&A Read-Only)", "EDE9FE"),
}


def _summarize_prior(prior: dict[str, Any] | None) -> str:
    if not prior:
        return "(Début de conversation — état généré automatiquement tour par tour)"
    lines = [f"Client: {prior.get('customer_name') or '?'}"]
    if prior.get("contract_value_usd") is not None:
        lines.append(f"Budget: ${int(prior['contract_value_usd']):,}")
    if prior.get("exclusive_focus"):
        lines.append("War-room exclusif: OUI")
    if prior.get("policy_or_contradiction_flags"):
        lines.append(f"Alertes actives: {', '.join(prior['policy_or_contradiction_flags'])}")
    for idx, r in enumerate(prior.get("requests", []), start=1):
        dates = f"{r.get('start_date') or '?'} -> {r.get('end_date') or '?'}"
        loc = f"{r.get('region') or '?'} / {r.get('work_mode') or '?'}"
        if r.get("city"):
            loc += f" ({r['city']})"
        skills = ", ".join(r.get("primary_skill_slugs") or [])
        extra = []
        if r.get("min_seniority"):
            extra.append(f"min={r['min_seniority']}")
        if r.get("required_languages"):
            langs = ", ".join(f"{x['language_code']}:{x['min_level']}" for x in r["required_languages"])
            extra.append(f"lang={langs}")
        if r.get("exclusive_focus"):
            extra.append("exclusive_focus=true")
        suffix = f" | {', '.join(extra)}" if extra else ""
        lines.append(
            f"  #{idx} [{r.get('kind')}] {r.get('headcount_needed')}x @ {r.get('fte_per_slot')} FTE | {dates} | {loc} | skills=[{skills}]{suffix}"
        )
    return "\n".join(lines)


def _format_recent_messages(msgs: list[dict[str, str]] | None) -> str:
    if not msgs:
        return "(Fenêtre construite automatiquement au fil des tours)"
    lines = []
    for m in msgs:
        speaker = "User" if m.get("role") == "user" else "Bot"
        lines.append(f"[{speaker}] {m.get('content', '')}")
    return "\n\n".join(lines)


def _format_user_turns(case: dict[str, Any]) -> str:
    if "turns" in case:
        return "\n\n".join(f"Tour {t['turn']} : {t['user_message']}" for t in case["turns"])
    return str(case.get("user_message", ""))


def _format_expected(case: dict[str, Any]) -> str:
    if "turns" in case:
        blocks = []
        for t in case["turns"]:
            blocks.append(f"Tour {t['turn']} :\n" + json.dumps(t["expected"], indent=2, ensure_ascii=False))
        return "\n\n".join(blocks)
    return json.dumps(case.get("expected", {}), indent=2, ensure_ascii=False)


def export_xlsx() -> Path:
    cases = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    wb = Workbook()
    ws = wb.active
    ws.title = "T1b_Corrections_Hybrid"

    headers = [
        "ID",
        "Catégorie",
        "Type de correction",
        "Description",
        "État officiel en base (prior_state)",
        "Historique récent du fil (recent_thread_messages)",
        "Nouveau message utilisateur",
        "Résultat attendu (JSON assertions)",
    ]
    ws.append(headers)

    header_fill = PatternFill("solid", fgColor="1E293B")
    header_font = Font(bold=True, color="FFFFFF", size=11)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(vertical="center", horizontal="left", wrap_text=True)

    for case in cases:
        tier_key = case.get("tier", "")
        tier_label, tier_hex = TIER_LABELS.get(tier_key, (tier_key, "F1F5F9"))
        row_values = [
            case["id"],
            tier_label,
            case.get("dimensions", {}).get("correction_type", ""),
            case.get("description", ""),
            _summarize_prior(case.get("prior_state")),
            _format_recent_messages(case.get("recent_thread_messages")),
            _format_user_turns(case),
            _format_expected(case),
        ]
        ws.append(row_values)
        r_idx = ws.max_row
        tier_fill = PatternFill("solid", fgColor=tier_hex)
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(row=r_idx, column=col_idx)
            c.number_format = "@"
            c.alignment = Alignment(vertical="top", wrap_text=True)
            if col_idx in (1, 2):
                c.fill = tier_fill
                c.font = Font(bold=(col_idx == 2), size=10)

    widths = [42, 26, 28, 42, 50, 48, 44, 46]
    for idx, w in enumerate(widths, start=1):
        col_letter = chr(ord("A") + idx - 1)
        ws.column_dimensions[col_letter].width = w

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    try:
        wb.save(XLSX_PATH)
        return XLSX_PATH
    except PermissionError:
        fallback = HERE / "corrections_review_hybrid.xlsx"
        wb.save(fallback)
        return fallback


if __name__ == "__main__":
    out = export_xlsx()
    print(f"Exported {out}")

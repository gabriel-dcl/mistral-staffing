"""Export `evals/t2_change_of_plan/dataset.json` to a color-coded Excel sheet for human review."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

HERE = Path(__file__).parent
DATASET_PATH = HERE / "dataset.json"
XLSX_PATH = HERE / "change_of_plan_review.xlsx"

TIER_LABELS = {
    "1_ultra_simple": ("1. Ultra Simple", "D1FAE5"),
    "2_realistic": ("2. Cas Cohérents", "DBEAFE"),
    "3_edge_and_compound": ("3. Cas Limites & Multi-Impacts", "FEF3C7"),
    "4_security_and_forbidden": ("4. Sécurité / Interdit", "FEE2E2"),
    "5_natural_qa": ("5. Dialogue Naturel (Q&A Read-Only)", "EDE9FE"),
}


def _summarize_plan(plan: dict[str, Any], ref_date: str) -> str:
    lines = [f"Aujourd'hui : {ref_date} | Client : {plan.get('customer_name')}"]
    if plan.get("contract_value_usd") is not None:
        lines.append(f"Budget : ${int(plan['contract_value_usd']):,}")
    if plan.get("is_plan_b"):
        lines.append("Plan actif : Plan B (relais / dégradé)")
    if plan.get("exclusive_focus"):
        lines.append("War-room exclusif : OUI")
    lines.append("Demandes actives :")
    for r in plan.get("requests", []):
        dates = r.get("workshop_datetime_iso") or f"{r.get('start_date')} -> {r.get('end_date')}"
        loc = f"{r.get('region')} / {r.get('work_mode')}" + (f" ({r['city']})" if r.get("city") else "")
        lines.append(f"  - {r['req_id']} [{r['kind']}] {r['headcount_needed']}x @ {r['fte_per_slot']} FTE | {dates} | {loc}")
    lines.append("Staffés actuels :")
    for a in plan.get("allocations", []):
        ho = " (relais/handover)" if a.get("is_handover") else ""
        lines.append(
            f"  - {a['alloc_id']} ({a['req_id']} slot {a['slot_index']}): {a['person_name']} | {a['start_date']} -> {a['end_date']} @ {a['allocated_fte']} FTE [{a['status']}]{ho}"
        )
    return "\n".join(lines)


def export_xlsx() -> Path:
    cases = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    wb = Workbook()
    ws = wb.active
    ws.title = "T2_Change_Of_Plan"

    headers = [
        "ID",
        "Catégorie",
        "Type de changement",
        "Description",
        "Planning actif en base (aujourd'hui + staffés)",
        "Message utilisateur (demande de changement)",
        "Résultat attendu (assertions)",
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
        ws.append(
            [
                case["id"],
                tier_label,
                case.get("dimensions", {}).get("change_category", ""),
                case.get("description", ""),
                _summarize_plan(case["active_plan"], case["reference_date"]),
                case["user_message"],
                json.dumps(case["expected"], indent=2, ensure_ascii=False),
            ]
        )
        r_idx = ws.max_row
        tier_fill = PatternFill("solid", fgColor=tier_hex)
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(row=r_idx, column=col_idx)
            c.number_format = "@"
            c.alignment = Alignment(vertical="top", wrap_text=True)
            if col_idx in (1, 2):
                c.fill = tier_fill
                c.font = Font(bold=(col_idx == 2), size=10)

    widths = [42, 26, 26, 44, 58, 46, 46]
    for idx, w in enumerate(widths, start=1):
        ws.column_dimensions[chr(ord("A") + idx - 1)].width = w

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    try:
        wb.save(XLSX_PATH)
        return XLSX_PATH
    except PermissionError:
        fallback = HERE / "change_of_plan_review_updated.xlsx"
        wb.save(fallback)
        return fallback


if __name__ == "__main__":
    out = export_xlsx()
    print(f"Exported {out}")

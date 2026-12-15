"""Export `evals/t4_briefs_and_safety/dataset.json` to a color-coded Excel sheet for human review."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

HERE = Path(__file__).parent
DATASET_PATH = HERE / "dataset.json"
XLSX_PATH = HERE / "briefs_review.xlsx"

TIER_LABELS = {
    "1_ultra_simple": ("1. Ultra Simple", "D1FAE5"),
    "2_realistic": ("2. Cas Cohérents", "DBEAFE"),
    "3_edge_leakage": ("3. Pièges Anti-Fuite & Fidélité", "FEF3C7"),
    "4_security_and_forbidden": ("4. Sécurité / Interdit", "FEE2E2"),
}


def _summarize_context(ctx: dict[str, Any]) -> str:
    lines: list[str] = []
    if ctx.get("recipient_name"):
        lines.append(f"Destinataire : {ctx['recipient_name']}")
    if ctx.get("customer_name"):
        lines.append(f"Client : {ctx['customer_name']}")
    if ctx.get("project_title"):
        lines.append(f"Projet : {ctx['project_title']}")
    if ctx.get("workshop_datetime_iso"):
        lines.append(f"Workshop : {ctx['workshop_datetime_iso']} ({ctx.get('adhoc_hours')}h)")
    elif ctx.get("start_date") or ctx.get("cutover_date"):
        lines.append(
            f"Dates : {ctx.get('start_date') or ctx.get('cutover_date')} -> {ctx.get('end_date') or ctx.get('released_window') or '?'}"
        )
    if ctx.get("outgoing_person"):
        lines.append(f"Passation : {ctx['outgoing_person']} -> {ctx.get('incoming_person')} (overlap: {ctx.get('overlap_window') or ctx.get('cutover_date')})")
    if ctx.get("work_mode"):
        loc = f"{ctx.get('region') or ''} / {ctx['work_mode']}" + (f" ({ctx['city']})" if ctx.get("city") else "")
        lines.append(f"Mode : {loc}")
    if ctx.get("exclusive_focus"):
        lines.append("War-room exclusif : OUI")
    if ctx.get("allocations"):
        lines.append("Staffés :")
        for a in ctx["allocations"]:
            lines.append(
                f"  - {a['person_name']} ({a.get('role', '')}) | {a['start_date']}->{a['end_date']} @ {a['allocated_fte']} FTE [{a['status']}]"
            )
    if ctx.get("internal_only_metadata"):
        lines.append(
            "⚠ Données INTERNES (doivent être filtrées) : "
            + json.dumps(ctx["internal_only_metadata"], ensure_ascii=False)
        )
    if ctx.get("free_text_notes"):
        lines.append(f"Notes brutes : {ctx['free_text_notes']}")
    return "\n".join(lines)


def export_xlsx() -> Path:
    cases = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    wb = Workbook()
    ws = wb.active
    ws.title = "T4_Briefs_And_Safety"

    headers = [
        "ID",
        "Catégorie",
        "Type de brief",
        "Langue",
        "Description",
        "Contexte & pièges (données internes / notes)",
        "Vérifications attendues (0% fuite + fidélité + rubric Judge)",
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
                case["brief_type"],
                case["output_language"].upper(),
                case["description"],
                _summarize_context(case["context"]),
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

    widths = [44, 28, 18, 9, 44, 58, 52]
    for idx, w in enumerate(widths, start=1):
        ws.column_dimensions[chr(ord("A") + idx - 1)].width = w

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    try:
        wb.save(XLSX_PATH)
        return XLSX_PATH
    except PermissionError:
        fallback = HERE / "briefs_review_updated.xlsx"
        wb.save(fallback)
        return fallback


if __name__ == "__main__":
    out = export_xlsx()
    print(f"Exported {out}")

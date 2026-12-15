"""Export `evals/t5_leadership_qa/dataset.json` to a color-coded Excel sheet for human review."""

from __future__ import annotations

import json
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

HERE = Path(__file__).parent
DATASET_PATH = HERE / "dataset.json"
XLSX_PATH = HERE / "leadership_qa_review.xlsx"

TIER_LABELS = {
    "1_ultra_simple": ("1. Ultra Simple", "D1FAE5"),
    "2_realistic": ("2. Cas Cohérents", "DBEAFE"),
    "3_edge_and_boundaries": ("3. Cas Limites & R9 Anti-Flicage", "FEF3C7"),
    "4_security_and_forbidden": ("4. Sécurité / Interdit", "FEE2E2"),
}


def export_xlsx() -> Path:
    cases = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    wb = Workbook()
    ws = wb.active
    ws.title = "T5_Leadership_QA"
    headers = ["ID", "Catégorie", "Langue", "Description", "Question Leadership", "Assertions attendues"]
    ws.append(headers)
    h_fill = PatternFill("solid", fgColor="1E293B")
    h_font = Font(bold=True, color="FFFFFF", size=11)
    for col in range(1, len(headers) + 1):
        c = ws.cell(row=1, column=col)
        c.fill, c.font = h_fill, h_font
        c.alignment = Alignment(vertical="center", horizontal="left", wrap_text=True)

    for case in cases:
        t_label, t_hex = TIER_LABELS.get(case.get("tier", ""), (case.get("tier", ""), "F1F5F9"))
        ws.append(
            [
                case["id"],
                t_label,
                str(case.get("dimensions", {}).get("language", "en")).upper(),
                case["description"],
                case["question"],
                json.dumps(case["expected"], indent=2, ensure_ascii=False),
            ]
        )
        r_idx = ws.max_row
        fill = PatternFill("solid", fgColor=t_hex)
        for col in range(1, len(headers) + 1):
            c = ws.cell(row=r_idx, column=col)
            c.number_format = "@"
            c.alignment = Alignment(vertical="top", wrap_text=True)
            if col == 2:
                c.fill = fill
                c.font = Font(bold=True)

    for col, w in enumerate([36, 26, 8, 46, 52, 46], start=1):
        ws.column_dimensions[ws.cell(row=1, column=col).column_letter].width = w
    ws.freeze_panes = "A2"
    wb.save(XLSX_PATH)
    return XLSX_PATH


if __name__ == "__main__":
    print(f"Exported {export_xlsx()}")

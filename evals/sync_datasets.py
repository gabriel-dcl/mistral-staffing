"""Lossless bidirectional sync between the 5 `evals/t*/dataset.json` files
and the editable multi-sheet Excel workbook `evals/datasets_review.xlsx` (+ HTML viewer).

Usage:
    # Generate/refresh Excel + HTML viewer from the 5 dataset.json files:
    uv run python -m evals.sync_datasets --to-xlsx

    # Import edits made in Excel back into the 5 dataset.json files (validates every row first)
    # and refresh datasets_viewer.html:
    uv run python -m evals.sync_datasets --from-xlsx
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

EVALS_DIR = Path(__file__).parent
XLSX_PATH = EVALS_DIR / "datasets_review.xlsx"
HTML_PATH = EVALS_DIR / "datasets_viewer.html"


@dataclass(frozen=True)
class TaskSheetSpec:
    task_dir: str
    sheet_name: str
    label: str
    models: str
    # (excel_col_header, json_field_name, is_json_col, col_width)
    columns: tuple[tuple[str, str, bool, int], ...]


TASK_SPECS: tuple[TaskSheetSpec, ...] = (
    TaskSheetSpec(
        task_dir="t1_intake_search",
        sheet_name="T1_Intake_Search",
        label="T1 · Intake Composite & Query Expansion",
        models="ministral-8b / mistral-small / mistral-medium",
        columns=(
            ("id", "id", False, 34),
            ("description", "description", False, 40),
            ("dimensions_json", "dimensions", True, 30),
            ("reference_date", "reference_date", False, 16),
            ("user_message", "user_message", False, 48),
            ("prior_state_json", "prior_state", True, 48),
            ("expected_json", "expected", True, 50),
            ("review_notes", "review_notes", False, 24),
        ),
    ),
)


def _is_adversarial(dims: dict[str, Any]) -> bool:
    return (
        dims.get("adversarial", "false") != "false"
        or dims.get("trap", "none") != "none"
        or dims.get("taxonomy_match") == "emerging_out_of_vocab"
        or dims.get("complexity") in ("adversarial", "edgy_broken_input", "non_staffing")
    )


def _dump_cell(val: Any, is_json: bool) -> str:
    if val is None:
        return ""
    if is_json:
        return json.dumps(val, indent=2, ensure_ascii=False)
    return str(val)


def _parse_cell(raw: Any, *, is_json: bool, field_name: str, sheet: str, row_idx: int) -> Any:
    if raw is None:
        return None if is_json else ""
    if isinstance(raw, (dt.datetime, dt.date)):
        return raw.strftime("%Y-%m-%d")
    text = str(raw).strip()
    if not text:
        if field_name == "prior_state":
            return None
        return {} if is_json else ""
    if is_json:
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Invalid JSON in sheet '{sheet}', row {row_idx}, column '{field_name}': {exc}"
            ) from exc
    return text


def _extract_html_preview(spec: TaskSheetSpec, case: dict[str, Any]) -> tuple[str, str]:
    tdir = spec.task_dir
    if tdir == "t1_intake_search":
        ctx = f"ref_date: {case.get('reference_date')}"
        if case.get("prior_state"):
            ctx += "\n\nprior_state:\n" + json.dumps(case["prior_state"], indent=2, ensure_ascii=False)
        return str(case.get("user_message", "")), ctx
    if tdir == "t2_change_of_plan":
        ctx = f"ref_date: {case.get('reference_date')}\n\n" + json.dumps(
            case.get("project_state"), indent=2, ensure_ascii=False
        )
        return str(case.get("change_message", "")), ctx
    if tdir == "t3_plan_b_synthesis":
        req = case.get("input_context", {}).get("request", {})
        plans = case.get("input_context", {}).get("feasible_plans", [])
        rej = case.get("input_context", {}).get("rejected_plans", [])
        summary = f"Request: {req.get('customer_name', '')} ({req.get('dates', req.get('timing', req.get('slot', '')))})"
        if rej:
            summary += f"\nRejected: {rej[0].get('plan_id')} — {rej[0].get('reason')}"
        summary += f"\nFeasible plans ({len(plans)}): " + ", ".join(p["plan_id"] for p in plans)
        return summary, json.dumps(case.get("input_context"), indent=2, ensure_ascii=False)
    if tdir == "t4_briefs_and_safety":
        p = case.get("input_payload", {})
        summary = f"Role: {p.get('recipient_role')} | Visibility: {p.get('audience_visibility')}\nCustomer: {p.get('customer_name')} — {p.get('project_title')}"
        return summary, json.dumps(p, indent=2, ensure_ascii=False)
    if tdir == "t5_leadership_qa":
        return str(case.get("user_message", "")), (
            "Tools: get_contract_staffing_kpis, get_unfilled_demand, "
            "get_latency_and_closing_stats, get_project_details"
        )
    return "", ""


def export_html(loaded: list[tuple[TaskSheetSpec, list[dict[str, Any]]]]) -> None:
    payload = []
    for spec, cases in loaded:
        formatted = []
        for case in cases:
            prompt_txt, ctx_txt = _extract_html_preview(spec, case)
            dims = case.get("dimensions", {})
            formatted.append(
                {
                    "id": case["id"],
                    "description": case.get("description", ""),
                    "dimensions": dims,
                    "prompt": prompt_txt,
                    "context": ctx_txt,
                    "expected": case.get("expected", {}),
                    "adversarial": _is_adversarial(dims),
                    "review_notes": case.get("review_notes", ""),
                }
            )
        payload.append(
            {"key": spec.task_dir, "label": spec.label, "models": spec.models, "cases": formatted}
        )

    data_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    total_count = sum(len(cases) for _, cases in loaded)
    page = f"""<!doctype html>
<html lang="fr">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Mistral Staffing — Eval Datasets Viewer ({total_count} cas)</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: #f8fafc; color: #0f172a; }}
    header {{ background: #0f172a; color: #fff; padding: 20px 28px; display: flex; flex-wrap: wrap; gap: 16px; align-items: center; justify-content: space-between; }}
    header h1 {{ margin: 0; font-size: 20px; }}
    header p {{ margin: 4px 0 0; font-size: 13px; color: #94a3b8; }}
    .controls {{ display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }}
    input[type="search"] {{ padding: 8px 12px; border-radius: 8px; border: 1px solid #334155; background: #1e293b; color: #fff; min-width: 260px; font-size: 13px; }}
    label.toggle {{ font-size: 13px; color: #e2e8f0; display: flex; align-items: center; gap: 6px; cursor: pointer; }}
    .tabs {{ display: flex; gap: 8px; padding: 14px 28px; background: #fff; border-bottom: 1px solid #e2e8f0; overflow-x: auto; }}
    .tab {{ border: 1px solid #e2e8f0; background: #fff; color: #334155; padding: 8px 14px; border-radius: 999px; font-size: 13px; font-weight: 600; cursor: pointer; white-space: nowrap; }}
    .tab.active {{ background: #ea580c; border-color: #ea580c; color: #fff; }}
    main {{ max-width: 1400px; margin: 20px auto; padding: 0 24px 48px; }}
    .meta-bar {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; font-size: 13px; color: #475569; }}
    .grid {{ display: grid; gap: 16px; }}
    .card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 14px; padding: 18px 20px; box-shadow: 0 1px 2px rgba(15,23,42,.04); }}
    .card.adv {{ border-left: 5px solid #dc2626; background: #fffafa; }}
    .card-head {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }}
    .case-id {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 13px; font-weight: 700; color: #1e293b; background: #f1f5f9; padding: 3px 8px; border-radius: 6px; }}
    .badge-adv {{ background: #fee2e2; color: #991b1b; font-size: 11px; font-weight: 700; padding: 3px 8px; border-radius: 999px; text-transform: uppercase; }}
    .desc {{ margin: 8px 0 10px; font-size: 14px; color: #334155; font-weight: 500; }}
    .note {{ margin: 0 0 10px; padding: 6px 10px; border-radius: 8px; background: #fef9c3; color: #854d0e; font-size: 12.5px; }}
    .dims {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 12px; }}
    .dim {{ font-size: 11.5px; background: #eef2ff; color: #3730a3; padding: 3px 8px; border-radius: 6px; font-weight: 500; }}
    .cols {{ display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }}
    @media (max-width: 900px) {{ .cols {{ grid-template-columns: 1fr; }} }}
    .box {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 10px; padding: 12px; }}
    .box h4 {{ margin: 0 0 8px; font-size: 11.5px; text-transform: uppercase; letter-spacing: .04em; color: #64748b; }}
    .prompt-text {{ font-size: 13.5px; line-height: 1.5; white-space: pre-wrap; color: #0f172a; }}
    pre {{ margin: 0; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; line-height: 1.45; white-space: pre-wrap; word-break: break-word; color: #1e293b; }}
    details {{ margin-top: 10px; }}
    summary {{ cursor: pointer; font-size: 12px; font-weight: 600; color: #475569; }}
  </style>
</head>
<body>
  <header>
    <div>
      <h1>Mistral Staffing · Synthetic Eval Datasets Viewer</h1>
      <p>{total_count} cas synthétiques · Éditables dans datasets_review.xlsx puis sync via `uv run python -m evals.sync_datasets --from-xlsx`</p>
    </div>
    <div class="controls">
      <input id="search" type="search" placeholder="Filtrer par mot-clé, skill, client, dimension..." />
      <label class="toggle"><input id="onlyAdv" type="checkbox" /> Pièges &amp; adversariaux uniquement</label>
    </div>
  </header>
  <div class="tabs" id="tabs"></div>
  <main>
    <div class="meta-bar" id="meta"></div>
    <div class="grid" id="grid"></div>
  </main>
  <script>
    const DATA = {data_json};
    let activeKey = "ALL";
    function esc(s) {{ return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;"); }}
    function renderTabs() {{
      const total = DATA.reduce((acc, t) => acc + t.cases.length, 0);
      const items = [{{ key: "ALL", label: `Toutes les tâches (${{total}})` }}, ...DATA.map(t => ({{ key: t.key, label: `${{t.label}} (${{t.cases.length}})` }}))];
      document.getElementById("tabs").innerHTML = items.map(it =>
        `<button class="tab ${{activeKey === it.key ? "active" : ""}}" onclick="selectTab('${{it.key}}')">${{esc(it.label)}}</button>`
      ).join("");
    }}
    window.selectTab = function(key) {{ activeKey = key; renderTabs(); renderGrid(); }};
    function renderGrid() {{
      const q = document.getElementById("search").value.trim().toLowerCase();
      const onlyAdv = document.getElementById("onlyAdv").checked;
      const tasks = activeKey === "ALL" ? DATA : DATA.filter(t => t.key === activeKey);
      const cards = [];
      for (const task of tasks) {{
        for (const c of task.cases) {{
          if (onlyAdv && !c.adversarial) continue;
          const hay = JSON.stringify(c).toLowerCase() + " " + task.label.toLowerCase();
          if (q && !hay.includes(q)) continue;
          const dimBadges = Object.entries(c.dimensions).map(([k, v]) => `<span class="dim">${{esc(k)}} = ${{esc(v)}}</span>`).join("");
          cards.push(`
            <article class="card ${{c.adversarial ? "adv" : ""}}">
              <div class="card-head">
                <div><span class="case-id">${{esc(c.id)}}</span><span style="margin-left:8px;font-size:12px;color:#64748b;font-weight:600;">${{esc(task.label)}}</span></div>
                ${{c.adversarial ? '<span class="badge-adv">Stress / Piège / Adversarial</span>' : ''}}
              </div>
              <div class="desc">${{esc(c.description)}}</div>
              ${{c.review_notes ? `<div class="note">Note Gabriel : ${{esc(c.review_notes)}}</div>` : ''}}
              <div class="dims">${{dimBadges}}</div>
              <div class="cols">
                <div class="box">
                  <h4>Input Prompt / Résumé</h4>
                  <div class="prompt-text">${{esc(c.prompt)}}</div>
                  ${{c.context ? `<details><summary>Voir le contexte / état JSON complet</summary><pre style="margin-top:8px;">${{esc(c.context)}}</pre></details>` : ''}}
                </div>
                <div class="box">
                  <h4>Expected Assertions (Déterministes)</h4>
                  <pre>${{esc(JSON.stringify(c.expected, null, 2))}}</pre>
                </div>
              </div>
            </article>
          `);
        }}
      }}
      document.getElementById("meta").innerHTML = `<span><strong>${{cards.length}}</strong> cas affichés</span><span>Modèles : ${{activeKey === "ALL" ? "ministral-8b / mistral-small / mistral-medium / mistral-large" : esc(tasks[0].models)}}</span>`;
      document.getElementById("grid").innerHTML = cards.join("") || '<p style="color:#64748b;">Aucun cas trouvé.</p>';
    }}
    document.getElementById("search").addEventListener("input", renderGrid);
    document.getElementById("onlyAdv").addEventListener("change", renderGrid);
    renderTabs();
    renderGrid();
  </script>
</body>
</html>
"""
    HTML_PATH.write_text(page, encoding="utf-8")


def export_to_xlsx() -> None:
    loaded: list[tuple[TaskSheetSpec, list[dict[str, Any]]]] = []
    for spec in TASK_SPECS:
        data_path = EVALS_DIR / spec.task_dir / "dataset.json"
        cases = json.loads(data_path.read_text(encoding="utf-8"))
        loaded.append((spec, cases))

    wb = Workbook()
    header_fill = PatternFill("solid", fgColor="1E293B")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    sub_fill = PatternFill("solid", fgColor="FFF7ED")
    adv_fill = PatternFill("solid", fgColor="FEF2F2")
    zebra_fill = PatternFill("solid", fgColor="F8FAFC")
    bold_font = Font(name="Calibri", size=10.5, bold=True, color="0F172A")
    body_font = Font(name="Calibri", size=10, color="1E293B")
    thin = Side(border_style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    wrap_top = Alignment(vertical="top", wrap_text=True)

    # Overview sheet
    ws_ov = wb.active
    ws_ov.title = "Overview"
    ov_headers = ["Task Folder", "Sheet Name", "Label", "Cases", "Candidate Models", "Sync Command"]
    ws_ov.append(ov_headers)
    for col_idx in range(1, len(ov_headers) + 1):
        c = ws_ov.cell(row=1, column=col_idx)
        c.fill = header_fill
        c.font = header_font
        c.alignment = Alignment(vertical="center", wrap_text=True)
        c.border = border
    ws_ov.row_dimensions[1].height = 28

    total_cases = 0
    for row_idx, (spec, cases) in enumerate(loaded, start=2):
        total_cases += len(cases)
        ws_ov.append([
            spec.task_dir,
            spec.sheet_name,
            spec.label,
            len(cases),
            spec.models,
            "uv run python -m evals.sync_datasets --from-xlsx",
        ])
        for col_idx in range(1, 7):
            c = ws_ov.cell(row=row_idx, column=col_idx)
            c.font = bold_font if col_idx in (1, 3) else body_font
            c.alignment = wrap_top
            c.border = border
            if row_idx % 2 == 1:
                c.fill = zebra_fill
        ws_ov.row_dimensions[row_idx].height = 24

    tot_row = len(loaded) + 2
    ws_ov.append([
        "TOTAL",
        "—",
        "All 5 Eval Tasks (Editable 1-to-1)",
        total_cases,
        "Edit any sheet -> save -> run --from-xlsx",
        "Dates locked as Text format (@)",
    ])
    for col_idx in range(1, 7):
        c = ws_ov.cell(row=tot_row, column=col_idx)
        c.fill = sub_fill
        c.font = bold_font
        c.border = border
        c.alignment = wrap_top
    ws_ov.row_dimensions[tot_row].height = 26

    for col_idx, w in enumerate([24, 22, 38, 10, 42, 46], start=1):
        ws_ov.column_dimensions[get_column_letter(col_idx)].width = w
    ws_ov.freeze_panes = "A2"

    # Per-task editable 1-to-1 sheets
    for spec, cases in loaded:
        ws = wb.create_sheet(title=spec.sheet_name)
        headers = [col[0] for col in spec.columns]
        ws.append(headers)
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(row=1, column=col_idx)
            c.fill = header_fill
            c.font = header_font
            c.alignment = Alignment(vertical="center", wrap_text=True)
            c.border = border
        ws.row_dimensions[1].height = 28

        for row_idx, case in enumerate(cases, start=2):
            vals = [_dump_cell(case.get(field_name), is_json) for _, field_name, is_json, _ in spec.columns]
            ws.append(vals)
            is_adv = _is_adversarial(case.get("dimensions", {}))
            max_lines = max(
                len(v.splitlines()) + sum(len(line) // 46 for line in v.splitlines())
                for v in vals
            ) if vals else 3
            ws.row_dimensions[row_idx].height = min(260, max(48, max_lines * 14 + 12))

            for col_idx in range(1, len(headers) + 1):
                c = ws.cell(row=row_idx, column=col_idx)
                c.number_format = "@"  # Lock cell as Text so Excel never mangles YYYY-MM-DD dates!
                c.font = bold_font if col_idx == 1 else body_font
                c.alignment = wrap_top
                c.border = border
                if is_adv:
                    c.fill = adv_fill
                elif row_idx % 2 == 1:
                    c.fill = zebra_fill

        for col_idx, (_, _, _, width) in enumerate(spec.columns, start=1):
            ws.column_dimensions[get_column_letter(col_idx)].width = width
        ws.freeze_panes = "B2"
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(cases) + 1}"

    wb.save(XLSX_PATH)
    export_html(loaded)
    print(f"Exported editable Excel: {XLSX_PATH} ({total_cases} cases across {len(loaded)} sheets)")
    print(f"Refreshed HTML viewer:   {HTML_PATH}")


def import_from_xlsx() -> None:
    if not XLSX_PATH.exists():
        raise FileNotFoundError(f"Workbook not found: {XLSX_PATH}")

    wb = load_workbook(XLSX_PATH, data_only=True)
    staged: list[tuple[TaskSheetSpec, list[dict[str, Any]]]] = []

    # Validate ALL sheets completely before writing any dataset.json (atomic safety!)
    for spec in TASK_SPECS:
        if spec.sheet_name not in wb.sheetnames:
            raise ValueError(f"Missing expected sheet '{spec.sheet_name}' in {XLSX_PATH.name}")
        ws = wb[spec.sheet_name]
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            raise ValueError(f"Sheet '{spec.sheet_name}' is empty")

        header_row = [str(h).strip() if h is not None else "" for h in rows[0]]
        expected_headers = [c[0] for c in spec.columns]
        if header_row[: len(expected_headers)] != expected_headers:
            raise ValueError(
                f"Header mismatch in '{spec.sheet_name}': got {header_row}, expected {expected_headers}"
            )

        parsed_cases: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for row_idx, raw_row in enumerate(rows[1:], start=2):
            # Skip completely blank trailing rows
            if all(v is None or str(v).strip() == "" for v in raw_row[: len(expected_headers)]):
                continue

            case: dict[str, Any] = {}
            for col_idx, (_hdr, field_name, is_json, _w) in enumerate(spec.columns):
                raw_val = raw_row[col_idx] if col_idx < len(raw_row) else None
                parsed_val = _parse_cell(
                    raw_val,
                    is_json=is_json,
                    field_name=field_name,
                    sheet=spec.sheet_name,
                    row_idx=row_idx,
                )
                if field_name == "review_notes" and not parsed_val:
                    continue
                case[field_name] = parsed_val

            case_id = str(case.get("id", "")).strip()
            if not case_id:
                raise ValueError(f"Missing 'id' in sheet '{spec.sheet_name}', row {row_idx}")
            if case_id in seen_ids:
                raise ValueError(f"Duplicate 'id' '{case_id}' in sheet '{spec.sheet_name}', row {row_idx}")
            seen_ids.add(case_id)
            parsed_cases.append(case)

        staged.append((spec, parsed_cases))

    # All sheets valid -> write cleanly back to the 5 dataset.json files + refresh HTML viewer
    total_written = 0
    for spec, cases in staged:
        out_json = EVALS_DIR / spec.task_dir / "dataset.json"
        out_json.write_text(json.dumps(cases, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        total_written += len(cases)
        print(f"Synced {len(cases):2d} cases -> {out_json}")

    export_html(staged)
    print(f"Synced {total_written} total cases from {XLSX_PATH.name} and refreshed {HTML_PATH.name}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Bidirectional sync between dataset.json and datasets_review.xlsx")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--to-xlsx", action="store_true", help="Export the 5 dataset.json files to Excel + HTML.")
    group.add_argument("--from-xlsx", action="store_true", help="Validate & import edits from Excel back to the 5 dataset.json files.")
    args = parser.parse_args()

    if args.to_xlsx:
        export_to_xlsx()
    else:
        import_from_xlsx()


if __name__ == "__main__":
    main()

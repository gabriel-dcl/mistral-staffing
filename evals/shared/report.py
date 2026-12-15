"""Terminal Rich table, Markdown/JSON Pareto report, and Open/Axial Coding Excel traces export."""

from __future__ import annotations

import contextlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from rich.console import Console
from rich.table import Table

from evals.shared.metrics import CaseEvalResult, RunMatrixRow

console = Console()


def print_matrix_table(rows: list[RunMatrixRow], title: str = "Mistral Staffing — Eval Benchmark Matrix") -> None:
    table = Table(title=title, show_lines=True)
    table.add_column("Task", style="bold cyan")
    table.add_column("Model", style="bold white")
    table.add_column("Prompt", style="magenta")
    table.add_column("Pass", justify="right")
    table.add_column("Schema", justify="right")
    table.add_column("p50 (ms)", justify="right")
    table.add_column("p95 (ms)", justify="right")
    table.add_column("Cost ($)", justify="right")
    table.add_column("Top Failures", style="yellow")

    for r in rows:
        pass_color = "green" if r.pass_rate >= 90 else ("yellow" if r.pass_rate >= 70 else "red")
        top_fail = ", ".join(f"{k}({v})" for k, v in list(r.failed_assertions_top.items())[:3]) or "-"
        table.add_row(
            r.task,
            r.model,
            r.prompt_version,
            f"[{pass_color}]{r.passed_cases}/{r.total_cases} ({r.pass_rate:.0f}%)[/{pass_color}]",
            f"{r.schema_pass_rate:.0f}%",
            f"{r.p50_latency_ms:.0f}",
            f"{r.p95_latency_ms:.0f}",
            f"${r.total_cost_usd:.4f}",
            top_fail,
        )
    console.print(table)


def _export_traces_excel(all_results: list[CaseEvalResult], xlsx_path: Path) -> None:
    """Export full untruncated traces to Excel for Hamel-style Open Coding -> Axial Coding."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Traces_Open_Coding"

    header_fill = PatternFill("solid", fgColor="1E293B")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    fail_fill = PatternFill("solid", fgColor="FEF2F2")
    pass_fill = PatternFill("solid", fgColor="F0FDF4")
    bold_font = Font(name="Calibri", size=10, bold=True, color="0F172A")
    body_font = Font(name="Calibri", size=10, color="1E293B")
    thin = Side(border_style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    wrap_top = Alignment(vertical="top", wrap_text=True)

    headers = [
        "case_id",
        "model",
        "prompt_version",
        "auto_pass",
        "latency_ms",
        "dimensions",
        "input_prompt",
        "full_model_output",
        "failed_assertions",
        "human_pass (TRUE/FALSE)",
        "open_coding_note",
        "axial_failure_mode",
    ]
    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        c = ws.cell(row=1, column=col_idx)
        c.fill = header_fill
        c.font = header_font
        c.alignment = Alignment(vertical="center", wrap_text=True)
        c.border = border
    ws.row_dimensions[1].height = 28

    for row_idx, r in enumerate(all_results, start=2):
        failed = [f"{a.name}: {a.details}" for a in r.assertions if not a.passed]
        pretty_out = r.raw_output or r.output_preview
        with contextlib.suppress(json.JSONDecodeError, TypeError):
            pretty_out = json.dumps(json.loads(pretty_out), indent=2, ensure_ascii=False)

        vals = [
            r.case_id,
            r.model,
            r.prompt_version,
            "PASS" if r.passed else "FAIL",
            round(r.latency_ms, 1),
            "\n".join(f"{k}={v}" for k, v in r.dimensions.items()),
            r.input_prompt,
            pretty_out,
            "\n".join(failed) if failed else "OK",
            "",
            "",
            "",
        ]
        ws.append(vals)
        ws.row_dimensions[row_idx].height = 140
        row_fill = pass_fill if r.passed else fail_fill
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(row=row_idx, column=col_idx)
            c.font = bold_font if col_idx in (1, 4) else body_font
            c.alignment = wrap_top
            c.border = border
            if col_idx <= 9:
                c.fill = row_fill

    widths = [32, 22, 10, 10, 12, 26, 46, 56, 40, 18, 34, 24]
    for col_idx, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = w
    ws.freeze_panes = "E2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(all_results) + 1}"
    wb.save(xlsx_path)


def save_eval_report(
    rows: list[RunMatrixRow],
    all_results: list[CaseEvalResult],
    output_dir: Path,
    run_meta: dict[str, Any],
) -> tuple[Path, Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"eval_run_{ts}.json"
    md_path = output_dir / f"eval_run_{ts}.md"
    xlsx_path = output_dir / f"traces_review_{ts}.xlsx"

    payload = {
        "meta": run_meta,
        "summary": [
            {
                "task": r.task,
                "model": r.model,
                "prompt_version": r.prompt_version,
                "passed": r.passed_cases,
                "total": r.total_cases,
                "pass_rate_pct": round(r.pass_rate, 1),
                "schema_pass_rate_pct": round(r.schema_pass_rate, 1),
                "p50_latency_ms": round(r.p50_latency_ms, 1),
                "p95_latency_ms": round(r.p95_latency_ms, 1),
                "total_cost_usd": round(r.total_cost_usd, 5),
                "failed_assertions": r.failed_assertions_top,
                "failure_by_dimension": r.failure_by_dimension,
            }
            for r in rows
        ],
        "cases": [c.to_dict() for c in all_results],
    }
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    md_lines = [
        f"# Mistral Staffing Eval Report — `{ts}`",
        "",
        f"- **Timestamp (UTC):** {run_meta.get('timestamp_utc')}",
        f"- **Mode:** `{run_meta.get('mode')}`",
        "",
        "## Model × Prompt Pareto Summary",
        "",
        "| Task | Model | Prompt | Pass Rate | Schema % | p50 (ms) | p95 (ms) | Cost ($) | Top Failures |",
        "|---|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for r in rows:
        top_fail = ", ".join(f"`{k}` ({v})" for k, v in list(r.failed_assertions_top.items())[:3]) or "—"
        md_lines.append(
            f"| `{r.task}` | `{r.model}` | `{r.prompt_version}` | "
            f"{r.passed_cases}/{r.total_cases} ({r.pass_rate:.0f}%) | "
            f"{r.schema_pass_rate:.0f}% | {r.p50_latency_ms:.0f} | {r.p95_latency_ms:.0f} | "
            f"${r.total_cost_usd:.4f} | {top_fail} |"
        )

    md_lines.extend(["", "## Error Analysis by Synthetic Dimension", ""])
    for r in rows:
        if r.failure_by_dimension:
            dims = ", ".join(f"`{k}`: {v}" for k, v in list(r.failure_by_dimension.items())[:5])
            md_lines.append(f"- **`{r.task}` / `{r.model}` / `{r.prompt_version}`**: {dims}")

    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    _export_traces_excel(all_results, xlsx_path)
    return json_path, md_path, xlsx_path

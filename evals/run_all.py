"""Unified CLI runner for Mistral Staffing Evals — executes actual production backend agents.

Examples:
    # Offline validation (no API key needed):
    uv run python -m evals.run_all --tasks t1 t1b t2 --dry-run

    # Live T2 Change-of-Plan benchmark across Mistral models:
    uv run python -m evals.run_all --tasks t2 --models ministral-8b-latest mistral-small-latest mistral-large-latest --prompts v1 --workers 4
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from rich.console import Console

from backend.domains.analytics.qa_agent import LEADERSHIP_PROMPTS, LeadershipQAAgent
from backend.domains.briefs.agent import BRIEF_PROMPTS, BriefAgent
from backend.domains.intake.agent import IntakeAgent
from backend.domains.intake.prompts import INTAKE_PROMPTS
from backend.domains.staffing.cutover.agent import CHANGE_OF_PLAN_PROMPTS, ChangeOfPlanAgent
from evals.blind_generalization import evaluate as blind_eval
from evals.shared.metrics import CaseEvalResult, RunMatrixRow, summarize_results
from evals.shared.report import print_matrix_table, save_eval_report
from evals.t1_intake_search import evaluate as t1_eval
from evals.t1b_intake_corrections import evaluate as t1b_eval
from evals.t2_change_of_plan import evaluate as t2_eval
from evals.t4_briefs_and_safety import evaluate as t4_eval
from evals.t5_leadership_qa import evaluate as t5_eval

console = Console()

TASK_REGISTRY: dict[str, tuple[str, Any, type[Any], list[str]]] = {
    "t1": ("t1_intake_search", t1_eval, IntakeAgent, list(INTAKE_PROMPTS.keys())),
    "t1b": ("t1b_intake_corrections", t1b_eval, IntakeAgent, list(INTAKE_PROMPTS.keys())),
    "t2": ("t2_change_of_plan", t2_eval, ChangeOfPlanAgent, list(CHANGE_OF_PLAN_PROMPTS.keys())),
    "t4": ("t4_briefs_and_safety", t4_eval, BriefAgent, list(BRIEF_PROMPTS.keys())),
    "t5": ("t5_leadership_qa", t5_eval, LeadershipQAAgent, list(LEADERSHIP_PROMPTS.keys())),
    "blind": ("blind_generalization", blind_eval, IntakeAgent, ["prod_default"]),
}

DEFAULT_MODELS = [
    "ministral-3b-latest",
    "ministral-8b-latest",
    "ministral-14b-latest",
    "mistral-small-latest",
    "mistral-medium-latest",
    "mistral-large-latest",
    "mistral-5-nano",
    "mistral-5-flash",
]


def parse_args() -> argparse.Namespace:
    all_prompt_choices = sorted(
        set(INTAKE_PROMPTS.keys())
        | set(CHANGE_OF_PLAN_PROMPTS.keys())
        | set(BRIEF_PROMPTS.keys())
        | set(LEADERSHIP_PROMPTS.keys())
        | {"prod_default"}
    )
    parser = argparse.ArgumentParser(description="Mistral Staffing LLM Evaluation Suite")
    parser.add_argument(
        "--tasks",
        nargs="+",
        choices=list(TASK_REGISTRY.keys()),
        default=["t1"],
        help="Evaluation suites to run (t1 = intake, t1b = multi-turn corrections, t2 = change of plan).",
    )
    parser.add_argument(
        "--models",
        nargs="+",
        default=DEFAULT_MODELS,
        help="Models to benchmark.",
    )
    parser.add_argument(
        "--prompts",
        nargs="+",
        choices=all_prompt_choices,
        default=None,
        help="Prompt versions to evaluate (defaults to all prompts registered for each task).",
    )
    parser.add_argument(
        "--reasoning-effort",
        choices=["none", "minimal", "low", "medium", "high", "max"],
        default=None,
        help="Optional Mistral v3 reasoning_effort override for hybrid reasoning models.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate datasets, production agents, and prompts offline without calling Mistral API.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Concurrent worker threads per model/prompt slice (default: 4).",
    )
    parser.add_argument(
        "--with-judge",
        action="store_true",
        help="Enable optional binary LLM-as-a-Judge quality rubric on T4 Briefs.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path(__file__).parent / "results",
        help="Directory for JSON, Markdown Pareto report, and Open/Axial Coding traces Excel.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    agent_cache: dict[type[Any], Any] = {}
    verified = False

    rows: list[RunMatrixRow] = []
    all_results: list[CaseEvalResult] = []

    console.rule("[bold orange3]Mistral Staffing — Production Agent Evals[/bold orange3]")
    console.print(
        f"Mode: [bold]{'DRY-RUN (offline)' if args.dry_run else 'LIVE MISTRAL API'}[/bold] | "
        f"Tasks: {args.tasks} | Models: {args.models} | Prompts: {args.prompts or 'task-default'} | "
        f"Reasoning: {args.reasoning_effort or 'default'}"
    )

    for task_key in args.tasks:
        task_name, task_mod, agent_cls, valid_prompts = TASK_REGISTRY[task_key]
        prompts_to_run = (
            [p for p in args.prompts if p in valid_prompts] if args.prompts else valid_prompts
        )
        if not prompts_to_run:
            raise ValueError(
                f"No valid prompts selected for task '{task_key}'. Valid choices: {valid_prompts}"
            )

        agent = None
        if not args.dry_run:
            if agent_cls not in agent_cache:
                agent_cache[agent_cls] = agent_cls()
            agent = agent_cache[agent_cls]
            if not verified:
                agent.verify_connection()
                verified = True

        for model in args.models:
            for prompt_ver in prompts_to_run:
                label_prompt = (
                    f"{prompt_ver} (r={args.reasoning_effort})" if args.reasoning_effort else prompt_ver
                )
                console.print(
                    f"-> Running [cyan]{task_name}[/cyan] | [white]{model}[/white] | [magenta]{label_prompt}[/magenta]..."
                )
                run_kwargs: dict[str, Any] = {
                    "agent": agent,
                    "model": model,
                    "prompt_version": prompt_ver,
                    "reasoning_effort": args.reasoning_effort,
                    "dry_run": args.dry_run,
                    "max_workers": args.workers,
                }
                if task_key == "t4":
                    run_kwargs["use_judge"] = args.with_judge
                res = task_mod.run_task(**run_kwargs)
                all_results.extend(res)
                rows.append(summarize_results(task_name, model, label_prompt, res))

    print_matrix_table(rows)
    if not args.dry_run:
        json_path, md_path, xlsx_path = save_eval_report(
            rows=rows,
            all_results=all_results,
            output_dir=args.output_dir,
            run_meta={
                "timestamp_utc": datetime.now(UTC).isoformat(),
                "mode": "live",
                "tasks": args.tasks,
                "models": args.models,
                "prompts": args.prompts or "task-default",
                "reasoning_effort": args.reasoning_effort,
            },
        )
        console.print(f"\n[green]Saved JSON report:[/green]         {json_path}")
        console.print(f"[green]Saved Markdown report:[/green]     {md_path}")
        console.print(f"[green]Saved Open-Coding Excel:[/green]   {xlsx_path}")
    else:
        totals = {k: len(TASK_REGISTRY[k][1].load_dataset()) for k in args.tasks}
        console.print(
            f"\n[green]Dry-run OK![/green] Validated [bold]{totals}[/bold] cases against production backend agents."
        )


if __name__ == "__main__":
    main()

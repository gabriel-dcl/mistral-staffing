# Evaluation Harness (`evals/`)

Trace-first LLM evaluation suite (**191 structured cases** across 6 suites + **56 live full-stack multi-role E2E journeys**) exercising the **exact production backend agents and deterministic rule engines** (`backend/domains/*`) with zero duplicated prompts or business logic.

For the full empirical journey — baseline v1 → FTS5 `search_skills` A/B across 6 Mistral models, constrained-decoding FSM key-ordering discovery, `Small 4` prompt-injection failure on `T2`, `T4` prompt-bleed/Streisand audit, Step-1 `RouterDecision` ADR, and prompt decontamination — see [`docs/eval-decisions.md`](../docs/eval-decisions.md).

---

## Methodology

1. **Zero code duplication**: Every evaluator imports the live production agent (`IntakeAgent`, `ChangeOfPlanAgent`, `BriefAgent`, `LeadershipQAAgent`) and deterministic validator (`rules.py`, `sanitizer.py`, `kpis.py`).
2. **Dimension-tuple coverage**: Each dataset covers orthogonal axes (multilingual EN/FR/DE/PT, multi-turn ambiguity, composite phases, edge constraints, prompt injections, discriminatory HR traps, and read-only Q&A).
3. **Anti-overfitting & blind held-out**: Benchmark company names and verbatim phrases were stripped from prompts and `SKILL_ALIASES`, then verified against **20 brand-new unseen cases** (`blind_generalization/`) spanning all 5 AI tasks with zero prompt tuning.
4. **Open & Axial Coding**: Every run outputs both a committed Markdown summary (`evals/results/eval_run_*.md`) and a local gitignored Excel trace workbook (`traces_review_*.xlsx`) containing full inputs, tool calls, raw LLM JSON, deterministic post-processing, and assertion diffs.

---

## Suites & Latest Live Scores (`2026-12-17`, `mistral-large-latest r=low` + `Small 4` Router)

| Suite | Directory | Cases | Prod Prompt | Latest Score | p50 | Latest Report |
|---|---|---:|---|---:|---:|---|
| **`blind`** | `blind_generalization/` | 20 | `prod_default` | **20/20 (100%, 0 leaks)** | `14.2s` | [`eval_run_20261217_082221.md`](results/eval_run_20261217_082221.md) |
| **`t1`** | `t1_intake_search/` | 54 | `v2` | **49/54 (90.7%)** *(prior 51/54)* | `18.8s` | [`eval_run_20261217_084120.md`](results/eval_run_20261217_084120.md) |
| **`t1b`** | `t1b_intake_corrections/` | 38 | `v2_patch` | **37/38 (97.4%)** | `5.8s` | [`eval_run_20261217_082255.md`](results/eval_run_20261217_082255.md) |
| **`t2`** | `t2_change_of_plan/` | 38 | `v1` | **38/38 (100%)** | `7.0s` | [`eval_run_20261217_083119.md`](results/eval_run_20261217_083119.md) |
| **`t4`** | `t4_briefs_and_safety/` | 24 | `v1` | **24/24 (100%, 0 leaks)** | `15.8s` | [`eval_run_20261217_083119.md`](results/eval_run_20261217_083119.md) |
| **`t5`** | `t5_leadership_qa/` | 17 | `v1` | **17/17 (100%)** | `9.1s` | [`eval_run_20261217_083119.md`](results/eval_run_20261217_083119.md) |
| **Live E2E** | `e2e_live_journeys.py` | 56 | Production stack | **56 multi-role journeys** | `~17–159s` | [`docs/eval-decisions.md`](../docs/eval-decisions.md#full-stack-end-to-end-verification-teststest_e2e_workflowspy--evalse2e_live_journeyspy) |

---

## Structure

```text
evals/
├── run_all.py                  # Unified CLI matrix runner (models × prompts × tasks × dry-run)
├── e2e_live_journeys.py        # 56 live multi-role FastAPI + SQLite + Mistral API journeys
├── shared/
│   ├── metrics.py              # Cost estimation, p50/p95 latency, aggregation
│   └── report.py               # Rich terminal tables, Markdown reports & local .xlsx trace export
├── t1_intake_search/           # dataset.json (54) + evaluate.py
├── t1b_intake_corrections/     # dataset.json (38) + evaluate.py
├── t2_change_of_plan/          # dataset.json (38) + evaluate.py
├── t4_briefs_and_safety/       # dataset.json (24) + evaluate.py
├── t5_leadership_qa/           # dataset.json (17) + evaluate.py
├── blind_generalization/       # dataset.json (20 unseen) + evaluate.py
└── results/                    # 58 milestone Markdown reports referenced by docs/eval-decisions.md
```

---

## CLI Recipes

### 1. Offline Dry-Run (Zero API Key — CI Smoke Check)
Validates dataset schemas, evaluator hooks, and production rule pipelines across all **191 cases**:
```bash
uv run python -m evals.run_all --tasks t1 t1b t2 t4 t5 blind --dry-run
```

### 2. Live Mistral API Suites (Requires `MISTRAL_API_KEY` in `.env`)
```bash
# Unseen 20-case blind generalization benchmark:
uv run python -m evals.run_all --tasks blind --models mistral-large-latest --prompts prod_default --reasoning-effort low --workers 4

# Run each dev suite with its exact production prompt configuration:
uv run python -m evals.run_all --tasks t1 --models mistral-large-latest --prompts v2 --reasoning-effort low --workers 4
uv run python -m evals.run_all --tasks t1b --models mistral-large-latest --prompts v2_patch --reasoning-effort low --workers 4
uv run python -m evals.run_all --tasks t2 t4 t5 --models mistral-large-latest --prompts v1 --reasoning-effort low --workers 4

# Multi-model A/B comparison (example: T1 v1 static taxonomy vs v2 FTS5 tool calling):
uv run python -m evals.run_all --tasks t1 --models mistral-small-latest mistral-large-latest --prompts v1 v2 --workers 4
```

### 3. Live Full-Stack Multi-Role E2E Journeys
Each journey boots an isolated temporary SQLite DB seeded with 420 specialists (and forces `SLACK_BOT_TOKEN=""` so live Slack workspaces are never spammed during test runs):
```bash
# Run all 56 journeys:
uv run python -m evals.e2e_live_journeys

# Run specific journeys:
uv run python -m evals.e2e_live_journeys --journeys e2e_05 e2e_11 e2e_52
```

---

## Output Artifacts

- **`evals/results/eval_run_<timestamp>.md`** / **`e2e_live_<timestamp>.md`**: Committed Markdown milestone summaries.
- **`evals/results/traces_review_<timestamp>.xlsx`** & **`*.json`**: Generated locally for deep trace inspection and excluded by `.gitignore`.

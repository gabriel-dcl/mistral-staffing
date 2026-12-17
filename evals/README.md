# Mistral Staffing — LLM Evaluation & Live E2E Harness

Trace-first evaluation suite (**191 structured eval cases** across 6 suites + **56 live full-stack multi-role E2E journeys**) exercising the **exact production backend domain code** (`backend/domains/*`) with zero duplicated prompts or business rules.

For the full empirical journey (controlled A/B ablations, FSM key-ordering discovery, prompt decontamination, Pareto model selection, and post-hardening scores), see [`docs/eval-decisions.md`](../docs/eval-decisions.md).

---

## Eval Suites (`171` Dev + `20` Blind Held-Out = `191` Cases)

| Suite | Directory | Cases | What It Evaluates |
|---|---|---:|---|
| **`t1`** | `t1_intake_search/` | 54 | Initial multilingual EN/FR/DE intake, `search_jobs` + `search_skills` FTS5 grounding, `R1–R3` completeness & `R8` pre-sales separation, prompt injection & discriminatory traps |
| **`t1b`** | `t1b_intake_corrections/` | 38 | Multi-turn atomic `PatchOperation` diffs, 3-turn chained dialogues, UI-over-Slack authority, `FDE → SA` job swaps, read-only Offer Q&A (`0` mutations) |
| **`t2`** | `t2_change_of_plan/` | 38 | Post-staffing changes of plan across all 14 `ActionParam` types, R7 cutover clamping, FTS5 skill pivots, `delivery ↔ workshop` conversions, read-only Plan Q&A, injection resistance |
| **`t4`** | `t4_briefs_and_safety/` | 24 | Cloisonned EN/FR drafts (`client_external`, `staff_mission`, `staff_handover`) with 3-layer R9 defense (Layer-1 whitelist, Layer-2 XML spotlighting, in-agent Layer-3 DLP scanner, `is_draft_only=True`) |
| **`t5`** | `t5_leadership_qa/` | 17 | 2-step structured SQL KPI routing (`LeadershipToolPlan`) over a live 420-profile SQLite DB, strict decimal-boundary numerical grounding, R9 anti-flicage refusals |
| **`blind`** | `blind_generalization/` | 20 | Unseen held-out generalization across all 5 AI tasks (9 unseen companies, unseen consultant names, EN/FR/DE, `anchor_date=today()`, zero prompt tuning) |
| **Live E2E** | `e2e_live_journeys.py` | 56 | Full-stack live Mistral API × FastAPI HTTP × 420-profile SQLite multi-role workflows (`AL ↔ SM ↔ Specialist ↔ Leadership`) |

---

## Running Evaluations

### 1. Offline Dry-Run (Zero API Key Required — CI Smoke Check)
```bash
uv run python -m evals.run_all --tasks t1 t1b t2 t4 t5 blind --dry-run
```

### 2. Live Mistral API Benchmarks (Requires `MISTRAL_API_KEY` in `.env`)
```bash
# Blind held-out generalization benchmark (20 unseen cases):
uv run python -m evals.run_all --tasks blind --models mistral-large-latest --prompts prod_default --reasoning-effort low --workers 4

# Core production suites (`T2`, `T4`, `T5` use prompt `v1`; `T1` uses `v2`; `T1b` uses `v2_patch`):
uv run python -m evals.run_all --tasks t1 --models mistral-large-latest --prompts v2 --reasoning-effort low --workers 4
uv run python -m evals.run_all --tasks t1b --models mistral-large-latest --prompts v2_patch --reasoning-effort low --workers 4
uv run python -m evals.run_all --tasks t2 t4 t5 --models mistral-large-latest --prompts v1 --reasoning-effort low --workers 4
```

### 3. Live Full-Stack Multi-Role E2E Journeys
```bash
# Run all 56 journeys (or filter a subset via --journeys):
uv run python -m evals.e2e_live_journeys
uv run python -m evals.e2e_live_journeys --journeys e2e_05 e2e_11 e2e_52
```

---

## Outputs (`evals/results/`)

Every run writes:
- `evals/results/eval_run_<timestamp>.md` (or `e2e_live_<timestamp>.md`) — committed milestone summary reports referenced by [`docs/eval-decisions.md`](../docs/eval-decisions.md).
- `evals/results/traces_review_<timestamp>.xlsx` & `*.json` — local gitignored full untruncated trace workbooks for Open/Axial Coding inspection.

# Mistral Staffing — AI-Native Staffing Workflow

AI-native staffing platform built for **Account Leads**, **Staffing Managers**, **Specialists (Staffés)**, and **Leadership** across 420 specialists and 4 regions (`EMEA`, `NA`, `APAC`, `LATAM`).

## Architecture & Highlights

- **Backend (`backend/`)**: Python **FastAPI** organized as **Pragmatic Domain Slices** (`core/`, `domains/{talent,intake,staffing,briefs,analytics,slack}/`, `adapters/`) + **SQLite / FTS5** (**19 normalized 3NF tables** incl. weighted `jobs` + `job_skills` bundles, **420 seeded specialists**, zero Docker required, Postgres-ready) + **Mistral AI SDK v3** (`mistralai>=3.12.0`).
- **Sequential Staff-First → Auto-Confirm Workflow**:
  - Staffing Manager proposes a plan → Specialists confirm availability first (1-click Web or Slack DM) → once all slots accept, Account Lead receives an R9 external-safe approval card → AL approval **auto-confirms** the staffing (R5 zero-overbooking verified) and automatically generates cloisonned **T4 Briefs** (`client_external`, `staff_mission`, `staff_handover`) + `.ics` / Google Calendar links.
- **Frontend (`frontend/` — Mistral Editorial Studio)**: **Vite + React + TypeScript + Tailwind CSS** with top-right persona switcher (`Account Lead`, `Staffing Manager`, `Specialists` with live pending-notification hints, `VP Leadership`), AL **Chat + Live-Filling Editable Form**, SM **4-tab Slide-Over Drawer** (Plans & Mini-Gantt, PATCH, T2 Cutover, Briefs R9) + Urgent Actions + Capacity Gantt + 420-profile Directory, Leadership KPIs/Alerts/T5 Q&A, real-time **SSE** synchronization, URL deep-links (`?role=sm&project=...&request=...`), and 1-click Demo Reset (`1B / 1A / 2B`).
- **Live Slack Socket Mode + Zero-Token Dry-Run Simulator (`backend/domains/slack/`)**:
  - Full 4-role split-screen loop with **zero ngrok**: `#staffing-requests` (AL intake T1/T1b/T2, R9 approval buttons, Client Briefs), `#staffing-ops` (SM ready triage cards, 1-click **Proposer Top #1**, Cockpit deep-links, decline/rejection/cutover alerts), `#demo-specialist-dms` (Specialist Check-in buttons + decline modal + Mission/Handover Briefs), and `#leadership-staffing` (`/staffing-qa` T5 KPI Q&A + proactive alerts).
  - Automatically falls back to `dry_run_simulator` (`/api/slack/simulate/*` & `/api/slack/outbox`) when Slack tokens are unset. See [`docs/slack-setup-guide.md`](docs/slack-setup-guide.md) & [`docs/slack-app-manifest.yaml`](docs/slack-app-manifest.yaml).

## Evaluation & Test Coverage

- **212 / 212 offline CI tests (`pytest -q`)**:
  - **134+ full-stack HTTP + 420-profile SQLite E2E & domain-invariant journeys** (`tests/test_e2e_workflows.py`, `tests/test_e2e_redteam_gaps.py`, `tests/test_p0_domain_invariants.py`, incl. unified `coverage.py`, R8 financial isolation, R9 API/SSE/Slack redaction, `BEGIN IMMEDIATE`, Layer-3 DLP & Unicode FTS5) + **Slack 4-role E2E suite** (`tests/test_slack_integration.py`).
  - **12 Golden Traces** (`1A–1F`, `2A–2C`, Plan B1/B2 `0.25 FTE` Senior Advisor/B3) + **420-step randomized State-Machine Fuzzer** (`tests/test_state_machine_fuzzer.py`) verifying **18 strict global invariants** (`INV-1..18`: R5/R7/R8/SSE, pre-sales isolation, slot coverage & zero double-counting).
- **191 AI Eval Cases (`171` dev + `20` strengthened blind held-out)** powered by our Unified Step 1 `Small 4` Topic & Casual Router + `Large 4 (r=low)` domain contracts (all 6 suites freshly verified post-decontamination & post-hardening):
  - **Blind Held-Out Generalization (`evals/blind_generalization/`, 20 brand-new unseen cases across T1/T1b/T2/T4+DLP/T5, real `anchor_date=today()` SQLite KPIs)**: **20/20 (100% live, 0% leakage, p50 15.7s)** — [`eval_run_20261216_212148.md`](evals/results/eval_run_20261216_212148.md).
  - **T1** Intake (**51/54 = 94.4%** post-decontamination, **-18% p50 latency `16.3s`**, **-15% cost** — [`eval_run_20261216_205241.md`](evals/results/eval_run_20261216_205241.md)), **T1b** Corrections & Offer Q&A (**37/38 = 97.4%** — [`eval_run_20261216_212429.md`](evals/results/eval_run_20261216_212429.md)), **T2** Change of Plan & Role Pivots (**38/38 = 100%** — [`eval_run_20261216_212444.md`](evals/results/eval_run_20261216_212444.md)), **T4** Cloisonned Briefs R9 + Layer-3 DLP (**24/24 = 100%, 0% leak** — [`eval_run_20261216_204807.md`](evals/results/eval_run_20261216_204807.md)), **T5** Leadership Q&A structured `LeadershipToolPlan` + prorated `Unfilled Demand` (**17/17 = 100%** — [`eval_run_20261216_214542.md`](evals/results/eval_run_20261216_214542.md)), plus **56 live multi-role E2E journeys** (`evals/e2e_live_journeys.py`).
- **Design & Architecture Docs (`docs/`)**:
  - [`docs/eval-decisions.md`](docs/eval-decisions.md) · [`docs/ai-pipeline-v3.html`](docs/ai-pipeline-v3.html) · [`docs/request-lifecycle-graph.html`](docs/request-lifecycle-graph.html) · [`docs/prompts-review.html`](docs/prompts-review.html) · [`docs/data-schema.md`](docs/data-schema.md) · [`docs/fake-cases.md`](docs/fake-cases.md) · [`docs/ai-and-integrations-contract.md`](docs/ai-and-integrations-contract.md) · [`docs/slack-setup-guide.md`](docs/slack-setup-guide.md).

## Quick Start

### 1. Environment
```bash
cp .env.example .env
# Add your MISTRAL_API_KEY in .env (optional: SLACK_BOT_TOKEN & SLACK_APP_TOKEN for live Socket Mode)
```

### 2. Backend & Tests (Python `uv`)
```bash
uv sync
# Optional: enable live Slack Socket Mode
uv sync --extra slack

# Run all 212 unit, golden-trace, fuzzer, Slack & HTTP E2E tests (no API key needed):
uv run pytest -q

# Validate all 191 eval cases (171 dev + 20 blind) offline:
uv run python -m evals.run_all --tasks t1 t1b t2 t4 t5 blind --dry-run

# Run live 20-case blind generalization benchmark on mistral-large-latest:
uv run python -m evals.run_all --tasks blind --models mistral-large-latest --prompts prod_default --reasoning-effort low --workers 4

# Start the FastAPI backend:
uv run uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

### 3. Frontend (Vite + React + TypeScript)
```bash
cd frontend
npm install
npm run dev
```

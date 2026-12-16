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

- **202 / 202 offline CI tests (`pytest -q`)**:
  - **125 full-stack HTTP + 420-profile SQLite E2E journeys** (`tests/test_e2e_workflows.py`, `tests/test_e2e_redteam_gaps.py`) + **Slack 4-role E2E suite** (`tests/test_slack_integration.py`).
  - **11 Golden Traces** (`1A–1F`, `2A–2C`, Plan B1/B2/B3) + **420-step randomized State-Machine Fuzzer** (`tests/test_state_machine_fuzzer.py`) verifying R5/R7/R8/SSE global invariants.
- **170 / 170 AI Eval Cases (`evals/`)** powered by our Unified Step 1 `Small 4` Topic & Casual Router + `Large 4 (r=low)` domain contracts:
  - **T1** Intake (54 cases), **T1b** Corrections & Offer Q&A (38 cases), **T2** Change of Plan & Role Pivots (**38/38 = 100% live** — see [`evals/results/eval_run_20261216_170754.md`](evals/results/eval_run_20261216_170754.md)), **T4** Cloisonned Briefs R9 (24 cases, 0% leakage), **T5** Leadership Q&A SQL Function Calling (16 cases), plus **56 live multi-role E2E journeys** (`evals/e2e_live_journeys.py`).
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

# Run all 202 unit, golden-trace, fuzzer, Slack & HTTP E2E tests (no API key needed):
uv run pytest -q

# Validate all 170 eval cases offline:
uv run python -m evals.run_all --tasks t1 t1b t2 t4 t5 --dry-run

# Run live T2 benchmark on mistral-large-latest:
uv run python -m evals.run_all --tasks t2 --models mistral-large-latest --prompts v1 --reasoning-effort low --workers 4

# Start the FastAPI backend:
uv run uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

### 3. Frontend (Vite + React + TypeScript)
```bash
cd frontend
npm install
npm run dev
```

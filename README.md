# Mistral Staffing — AI-Native Staffing Workflow

AI-native staffing tool built for **Account Leads**, **Staffing Managers**, **Specialists (Staffés)**, and **Leadership** across 400+ people and multiple regions.

## Architecture & Documentation

- **Backend (`backend/`)**: Python **FastAPI** organized as **Pragmatic Domain Slices** (`core/`, `domains/{talent,intake,staffing,briefs,analytics}/`, `adapters/`) + **SQLite / FTS5** (**19 normalized 3NF tables** incl. weighted `jobs` + `job_skills` translation bundles, **420 seeded specialists**, zero Docker required, Postgres-ready) + **Mistral AI SDK v3** (`mistralai>=3.12.0`).
- **Frontend (`frontend/`)**: **Vite + React + TypeScript + Tailwind CSS** (4 role views synchronized in real time via SSE + Web Thread Simulator + 1-click Demo Scenario Reset `1B / 1A / 2B`).
- **Optional Live Slack Integration**: Decoupled behind `ChannelAdapter` using **Slack Socket Mode** (zero ngrok/cloud needed; falls back cleanly to the built-in Web Thread Simulator when Slack tokens are unset).
- **Design & Evaluation Docs (`docs/`)**:
  - [`docs/eval-decisions.md`](docs/eval-decisions.md) — Empirical model × architecture benchmarks & ADRs (**165/165 = 100% live across all 5 LLM eval suites** powered by our Unified Step 1 `Small 4` Topic & Casual Router `chat.parse(RouterDecision)` + isolated `Large 4 r=low` domain contracts: **T1** 54-case intake = **100% (54/54)**, **T1b** 38-case patches & offer Q&A = **100% (38/38)**, **T2** 33-case Change of Plan, FTS5 skills & plan Q&A = **100% (33/33)**, **T4** 24-case Cloisonned Briefs = **100% (24/24)** / **0% leakage**, **T5** 16-case Leadership Q&A Function Calling = **100% (16/16)**; casual small talk in **~0.6s** with 0 regex; **T3** Plans B **100% deterministic Python/SQL** verified on all **9 Golden Traces**; plus **50/50 (100%) Live Full-Stack Multi-Role Chaos E2E Journeys** in FR/EN/DE/PT and **159/159 offline HTTP/unit CI tests**).
  - [`docs/ai-pipeline-v3.html`](docs/ai-pipeline-v3.html) & [`docs/request-lifecycle-graph.html`](docs/request-lifecycle-graph.html) & [`docs/prompts-review.html`](docs/prompts-review.html) — Interactive SVG pipeline & lifecycle visualizations + verbatim prompt inspector.
  - [`docs/data-schema.md`](docs/data-schema.md) — 19-table 3NF SQLite/Postgres data model (`skills`, weighted `jobs` + `job_skills`, `request_skills.weight`) + FTS5 indexes.
  - [`docs/fake-cases.md`](docs/fake-cases.md) — 9 Golden Traces (`1A–1F`, `2A–2C`) covering staffing, partial cover, Plans B, and cutover changes.
  - [`docs/ai-and-integrations-contract.md`](docs/ai-and-integrations-contract.md) — Mistral AI vs deterministic rules boundary & external tool adapters.

## Quick Start

### 1. Environment
```bash
cp .env.example .env
# Add your MISTRAL_API_KEY in .env
```

### 2. Backend & Evals (Python `uv`)
```bash
uv sync
# Run all 159 unit, golden-trace & full-stack HTTP E2E tests (~14s, no API key needed):
uv run pytest -q

# Run all 50 live full-stack multi-role E2E journeys against the real Mistral API:
uv run python -m evals.e2e_live_journeys

# Validate the eval harness & synthetic dataset offline (no API key needed):
uv run python -m evals.run_all --dry-run

# Run live Mistral A/B benchmarks across the 2026 model lineup:
uv run python -m evals.run_all --models mistral-small-latest ministral-8b-latest --prompts v1 v2 --workers 4

# Start the FastAPI backend:
uv run uvicorn backend.main:app --reload --port 8000
```

### 3. Frontend (Vite + React + TypeScript)
```bash
cd frontend
npm install
npm run dev
```

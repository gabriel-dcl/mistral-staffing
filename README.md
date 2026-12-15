# Mistral Staffing — AI-Native Staffing Workflow

AI-native staffing tool built for **Account Leads**, **Staffing Managers**, **Specialists (Staffés)**, and **Leadership** across 400+ people and multiple regions.

## Architecture & Documentation

- **Backend (`backend/`)**: Python **FastAPI** + **SQLite / FTS5** (17 normalized 3NF tables, zero Docker required, Postgres-ready) + **Mistral AI SDK v3** (`mistralai>=3.12.0`, routed empirically via `evals/`).
- **Frontend (`frontend/`)**: **Vite + React + TypeScript + Tailwind CSS** (4 role views synchronized in real time via SSE + standalone Web Thread Simulator).
- **Optional Live Slack Integration**: Decoupled behind `ChannelAdapter` using **Slack Socket Mode** (zero ngrok/cloud needed; falls back cleanly to the built-in Web Thread Simulator when Slack tokens are unset).
- **Design & Evaluation Docs (`docs/`)**:
  - [`docs/eval-decisions.md`](docs/eval-decisions.md) — Empirical model × architecture benchmarks & ADRs (**2-model fleet**: `Small 4` for **T1** Turn 1 intake = **97%** in **2.3s**; `Large 4 r=low` for **T1b** patches & offer Q&A = **100% (32/32)** in **6.7s**, **T2** Change of Plan & plan Q&A = **100% (31/31)** in **6.1s**, and **T4** Cloisonned Briefs = **100% (24/24)**, **0% leakage**, zero prompt bleed).
  - [`docs/data-schema.md`](docs/data-schema.md) — 17-table 3NF SQLite/Postgres data model + FTS5 indexes.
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
# Run unit tests:
uv run pytest -v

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

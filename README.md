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

- **Evaluation & Test Coverage**
  - **Offline CI (`252` Python `pytest` + `5` frontend unit tests)** covers full-stack HTTP and SQLite journeys with 420 profiles, coverage and staffing invariants, the four Slack roles, **12 Golden Traces**, a **420-step randomized State-Machine Fuzzer**, and isolated staffing/security regressions (`tests/test_p1_staffing_regressions.py`, `tests/test_round3_surgical_fixes.py`). The frontend suite in `frontend/tests/` checks edit payloads and change-of-plan messages.
  - **191 AI Eval Cases (`171` dev + `20` strengthened blind held-out)** powered by our Step-1 `Small 4` Topic & Casual Router + `Large 4 (r=low)` domain contracts (all 6 suites re-run live post-hardening & post-decontamination):
    - **Blind Held-Out Generalization (`evals/blind_generalization/`, 20 unseen cases across T1/T1b/T2/T4+DLP/T5, `anchor_date=today()`)**: **20/20 (100%, 0 observed leaks, p50 14.2s)** — [`eval_run_20261217_082221.md`](evals/results/eval_run_20261217_082221.md).
    - **T1** Intake `v2` (**49/54 = 90.7%** fresh post-compaction live run — [`eval_run_20261217_084120.md`](evals/results/eval_run_20261217_084120.md), prior **51/54 = 94.4%** [`eval_run_20261216_205241.md`](evals/results/eval_run_20261216_205241.md)), **T1b** Corrections & Offer Q&A (**37/38 = 97.4%**, p50 `5.8s` — [`eval_run_20261217_082255.md`](evals/results/eval_run_20261217_082255.md)), **T2** Change of Plan & Cutover (**38/38 = 100%**, p50 `7.0s` — [`eval_run_20261217_083119.md`](evals/results/eval_run_20261217_083119.md)), **T4** Cloisonned Briefs + Layer-3 DLP (**24/24 = 100%, 0 observed leaks**, p50 `15.8s` — [`eval_run_20261217_083119.md`](evals/results/eval_run_20261217_083119.md)), **T5** Leadership Q&A (**17/17 = 100%**, p50 `9.1s` — [`eval_run_20261217_083119.md`](evals/results/eval_run_20261217_083119.md)), plus **56 live multi-role E2E journeys** (`evals/e2e_live_journeys.py`).
- **Design & Architecture Docs (`docs/`)**:
  - [`docs/eval-decisions.md`](docs/eval-decisions.md) · [`docs/ai-pipeline-v3.html`](docs/ai-pipeline-v3.html) · [`docs/request-lifecycle-graph.html`](docs/request-lifecycle-graph.html) · [`docs/prompts-review.html`](docs/prompts-review.html) · [`docs/product-spec.html`](docs/product-spec.html) · [`docs/data-schema.md`](docs/data-schema.md) · [`docs/fake-cases.md`](docs/fake-cases.md) · [`docs/ai-and-integrations-contract.md`](docs/ai-and-integrations-contract.md) · [`docs/slack-setup-guide.md`](docs/slack-setup-guide.md) · [`evals/README.md`](evals/README.md).

## Architecture Trade-offs & Known Limitations

This repository is engineered as a production-shaped **single-node demo & evaluation harness**; key assumptions and trade-offs are explicit by design:

1. **SQLite WAL Single-Node vs Horizontal Multi-Worker Scale**: Using SQLite (`WAL` + `BEGIN IMMEDIATE` write locks + optimistic concurrency version checks across LLM inference) gives zero-Docker local reproducibility and sub-30ms matching for 420 specialists. Horizontal multi-instance production deployment would migrate the 19-table 3NF schema to PostgreSQL (`SELECT ... FOR UPDATE`) and replace the in-process `EventBus` with Redis Streams / PubSub.
2. **Demo Persona Switcher vs Production Authentication / RBAC**: The top-right persona selector (`Account Lead`, `Staffing Manager`, `Specialist`, `VP Leadership`) and `?role=` SSE filtering enable single-user 4-role demos. Production deployment requires SSO/OIDC JWT verification so role scoping is derived strictly from authenticated server-side claims rather than client query parameters.
3. **Defense-in-Depth DLP vs Formal Confidentiality Proof**: Layer 1 field whitelisting structurally prevents `internal_only_metadata` from entering brief prompts, and Layer 3 (`scan_brief_for_leaks`) catches structured leakage patterns (rates, competing active customers, medical/HR keywords, XML tags). However, regex/entity DLP cannot formally prove zero paraphrased leakage from untrusted free-text notes — which is why all generated briefs enforce `is_draft_only=True` for human review before external send.
4. **Latency vs Accuracy Model Routing**: Running `T1/T1b/T2/T4/T5` on `mistral-large-latest` (`reasoning_effort="low"`) prioritizes multilingual accuracy and prompt-injection resistance (~$25/mo at 400 specialists) at the cost of `6–16s` p50 extraction latency. Perceived latency is mitigated via sub-second `mistral-small-latest` Step-1 casual routing (`~0.6s`), live Slack `⏳` placeholders updated in place, and asynchronous background T4 brief generation.
5. **Known Un-Overfit Eval Residuals**: On post-decontamination dev benchmarks, `T1` has 3 residual misses (`51/54 = 94.4%`, e.g., inferring client industry from bare brand names belongs in CRM account metadata rather than FTS5 skill aliases) and `T1b` has 1 miss (`37/38 = 97.4%`, Step-1 router taking `pass_through` on a combined FTE+skill follow-up). Both are left intentionally un-gamed and documented in [`docs/eval-decisions.md`](docs/eval-decisions.md).
6. **Queue Read-Model SQL Batching at Large Scale**: `build_staffing_queue()` loads per-project/request plans, allocations, and briefs with straightforward per-row SQLite subqueries (`< 10 ms` locally on 420 specialists and typical active queues). Scaling to 5,000+ concurrent projects on PostgreSQL would batch those lookups with `WHERE project_id = ANY(...)` / window queries and cursor pagination.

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

# Run the offline Python suite without an API key
uv run pytest -q

# Run only the isolated staffing regressions
uv run pytest -q tests/test_p1_staffing_regressions.py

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
npm test
npm run dev
```

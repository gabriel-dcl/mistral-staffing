# Mistral Staffing

AI-native staffing workflow platform for **Account Leads**, **Staffing Managers**, **Specialists**, and **VP Leadership** — built across **420 specialists**, **4 regions** (`EMEA`, `NA`, `APAC`, `LATAM`), **Web**, and **Slack Socket Mode**.

> **Design thesis:** Mistral AI handles natural-language friction (multilingual intake, job-to-skill translation, mid-flight changes of plan, cloisonned briefs, and executive Q&A), while capacity math, overbooking checks, cutover history handling, and financial KPIs are executed exclusively in deterministic Python and SQLite/FTS5 rather than delegated to an LLM.

---

## System Architecture

```mermaid
flowchart LR
    subgraph Surfaces["User Surfaces (Web + Slack Socket Mode)"]
        AL["Account Lead\nIntake Chat · Live Form · Approvals"]
        SM["Staffing Manager\nTriage · Plans A/B · Cutover · Gantt"]
        SP["Specialists (420)\nCheck-in · Schedule · Briefs"]
        VP["VP Leadership\nKPIs · Alerts · Q&A"]
    end

    subgraph AI["Mistral AI Layer (2-Model Fleet)"]
        R1["Step 1 Router & UX Sidecar\nmistral-small-latest\nchat.parse(RouterDecision)"]
        L4["Domain Agents (T1 / T1b / T2 / T4 / T5)\nmistral-5-flash (r=low)\nStructured Pydantic Outputs"]
    end

    subgraph Core["Deterministic Core (FastAPI + SQLite WAL / FTS5)"]
        RULES["Rules & Engines (R1–R9)\nPlan B (0 LLM) · Cutover R7 · Coverage · DLP"]
        DB[("SQLite 3NF + FTS5\n19 tables · 420 specialists")]
        BUS["Post-Commit EventBus\nRole-Scoped SSE · Slack Bridge"]
    end

    Surfaces <-->|"REST + SSE (?role=)"| Core
    AL -->|"Free text"| R1
    R1 -->|"FTS5 search_jobs / search_skills"| DB
    R1 -->|"Pass-through / Catalog hits"| L4
    VP -->|"KPI Q&A"| L4
    L4 -->|"Strict Pydantic schemas"| RULES
    RULES <-->|"BEGIN IMMEDIATE"| DB
    DB --> BUS
    BUS --> Surfaces
```

---

## Repository Map

| Directory | Role | Deep-Dive Doc |
|---|---|---|
| [`backend/`](backend/) | FastAPI backend (*Pragmatic Domain Slices*), Mistral AI SDK v3 agents, deterministic Plan B & R7 cutover engines, 19-table SQLite/FTS5 DB, Slack Socket Mode + Dry-Run Simulator | [`backend/README.md`](backend/README.md) |
| [`frontend/`](frontend/) | React 18 + Vite + TypeScript + Tailwind CSS v4 studio for all 4 personas, live-filling form + offer status card, 4-tab SM slide-over drawer, Capacity Gantt, real-time SSE sync | [`frontend/README.md`](frontend/README.md) |
| [`evals/`](evals/) | Trace-first LLM evaluation harness (**191 structured cases** across 6 suites incl. 20 unseen blind held-out + **56 live full-stack E2E journeys**) | [`evals/README.md`](evals/README.md) |
| [`tests/`](tests/) | **254 offline CI tests** (`pytest`): HTTP/SQLite E2E workflows, 12 Golden Traces, 420-step State-Machine Fuzzer, domain/R9/DLP/Slack invariants, AST boundary/SQL/prompt guards | [`docs/eval-decisions.md`](docs/eval-decisions.md) |
| [`docs/`](docs/) | Architecture ADRs, eval history, SQL schema, golden traces, interactive HTML pipeline/lifecycle/prompt diagrams, Slack manifest & setup guide | See **Documentation** below |

---

## Core End-to-End Workflow (Staff-First → Auto-Confirm)

1. **Multilingual Intake (`T1` / `T1b`)**: Account Lead describes a need in Web chat or Slack `#staffing-requests`. Step-1 `mistral-small-latest` runs FTS5 `search_jobs` + `search_skills` (or replies in ~0.6s to casual chatter), and `mistral-5-flash (r=low)` populates the synchronized project form while enforcing blocking completeness checks (`R1–R3`).
2. **Deterministic Matching & Plans A / B (`T3` — 0 LLM)**: Staffing Manager opens the request in the cockpit (or clicks **Proposer Top #1** in Slack `#staffing-ops`). Pure Python/SQL enumerates Plan A (direct), Plan B1 (relay with sliding overlap), Plan B2 (0.25 FTE Senior Advisor), Plan B3 (date shift), Plan B4 (cross-region ≥ 3h TZ overlap), detects `R5` soft-hold collisions, or flags genuine `UNFILLED` shortages.
3. **Sequential Approval & Auto-Confirm**: Proposed specialists confirm availability first (Web inbox or Slack `#demo-specialist-dms`). Once every slot accepts, the Account Lead receives an R9 external-safe approval card (`Suivi de l'offre` card, `Plans à valider`, or Slack thread). Account Lead approval **auto-confirms** the staffing with transactional `R5` zero-overbooking verification and triggers asynchronous **T4 Briefs** (`client_external`, `staff_mission`, `staff_handover`) + `.ics` / Google Calendar exports.
4. **Mid-Flight Changes & Cutover (`T2` / `R7`)**: Schedule shifts, FTE changes, headcount adjustments, skill pivots, `delivery ↔ workshop` conversions, cancellations, and specialist absences freeze realized history (`completed`), release future capacity (`released`), and trigger pre-kickoff upgrade scans (`Variant 1D`) without double-counting historical KPIs.
5. **Leadership Analytics & Governance (`T5` / `R8–R9`)**: VP Leadership tracks contract headcount, utilization, ACV per FTE, ranked unfilled demand by region/skill, systemic latency, and proactive shortage alerts — plus a grounded SQL Q&A interface with strict R9 anti-surveillance refusals.

---

## AI Fleet & Verified Evaluation Coverage

All core domain extraction, brief drafting, and KPI Q&A tasks run on a disciplined **2-model Mistral fleet** (`mistral-small-latest` + `mistral-5-flash` with `reasoning_effort="low"`, overridable via `MISTRAL_DOMAIN_MODEL`), delivering **`1.8–4.2s` p50 latency** and cutting production LLM spend **~12.5×** vs `mistral-large-latest` (**~$2/month** estimated for a 400-person organization) with **100% schema validity and 0 security/DLP leaks**.

| Layer / Suite | Scope | Latest Verified Result (`mistral-5-flash`, `r=low`) | Artifact |
|---|---|---:|---|
| **Offline Python CI (`pytest`)** | 12 Golden Traces, 420-step State-Machine Fuzzer, R1–R9/DLP/SSE/Slack invariants, AST boundary/SQL/prompt guards | **257/257 (100%)** | `uv run pytest -q` |
| **Offline Frontend Tests** | Patch payload hygiene, offer status tracker, cutover outcomes | **6/6 (100%)** | `npm --prefix frontend test` |
| **Blind Held-Out (`blind`)** | 20 unseen cases across T1/T1b/T2/T4+DLP/T5 (9 unseen companies, EN/FR/DE, `anchor_date=today()`) | **20/20 (100%, 0 leaks)** · `2.8s` p50 | [`eval_run_20261217_192522.md`](evals/results/eval_run_20261217_192522.md) |
| **Intake `v2` (`t1`)** | 54 EN/FR/DE business intake & security cases (post-decontamination) | **49/54 (90.7%)** · `4.2s` p50 | [`eval_run_20261217_192801.md`](evals/results/eval_run_20261217_192801.md) |
| **Corrections & Q&A (`t1b`)** | 38 multi-turn atomic patch & offer Q&A cases | **35/38 (92.1%)** · `2.3s` p50 | [`eval_run_20261217_192740.md`](evals/results/eval_run_20261217_192740.md) |
| **Change of Plan (`t2`)** | 38 post-staffing cutover, role pivot, Q&A & injection cases | **37/38 (97.4%)** · `1.8s` p50 | [`eval_run_20261217_192805.md`](evals/results/eval_run_20261217_192805.md) |
| **Cloisonned Briefs (`t4`)** | 24 EN/FR brief cases with 3-layer R9 defense + live Layer-3 DLP | **23/24 (95.8%, 0 leaks)** · `2.3s` p50 | [`eval_run_20261217_192805.md`](evals/results/eval_run_20261217_192805.md) |
| **Leadership Q&A (`t5`)** | 17 SQL-grounded KPI & anti-surveillance cases (strict decimal boundaries) | **16/17 (94.1%)*** · `1.9s` p50 | [`eval_run_20261217_192805.md`](evals/results/eval_run_20261217_192805.md) |
| **Live Full-Stack E2E** | Multi-role HTTP + SQLite + real Mistral API journeys (`evals/e2e_live_journeys.py`) | **Verified live** | [`docs/eval-decisions.md`](docs/eval-decisions.md) |

*\*`t5_02` formatted `2.00` instead of `2.0` against a strict substring check (true SQL-grounded accuracy: 17/17 = 100%). Full `mistral-5-flash` vs `mistral-5-nano` vs `mistral-large-latest` Pareto comparison in [`docs/eval-decisions.md`](docs/eval-decisions.md).*

---

## Quick Start (Zero Docker)

### 1. Configure Environment
```bash
cp .env.example .env
# Set MISTRAL_API_KEY in .env
# Optional: set SLACK_BOT_TOKEN, SLACK_APP_TOKEN & channel IDs for live Slack Socket Mode
# (automatically falls back to dry_run_simulator when unset)
```

### 2. Start Backend (`http://127.0.0.1:8000`)
```bash
uv sync
# Optional: enable live Slack Socket Mode
uv sync --extra slack

uv run uvicorn backend.main:app --host 127.0.0.1 --port 8000
```
On first boot, SQLite (`data/staffing.db`) is automatically initialized and deterministically seeded with **420 specialists**, **56 canonical skills**, **9 weighted jobs**, and **Golden Scenario 1B**.

### 3. Start Frontend (`http://127.0.0.1:5173`)
```bash
cd frontend
npm install
npm run dev
```
Open `http://127.0.0.1:5173`. Use the top-right account menu (or `⌘K`) to switch across **Account Lead**, **Staffing Manager**, **Specialists** (with live pending-option shortcuts), and **VP Leadership**, or reset between scenarios (`1B Relais`, `1A Nominal`, `2B War-Room`).

*(Single-server production mode: running `npm run build` produces `frontend/dist/`, which FastAPI automatically serves at `http://127.0.0.1:8000/`.)*

### 4. Run Tests & Evaluations
```bash
# Offline Python CI (254 tests, no API key required):
uv run pytest -q

# Offline Frontend unit tests (6 tests):
npm --prefix frontend test

# Offline validation of all 191 eval cases (no API key required):
uv run python -m evals.run_all --tasks t1 t1b t2 t4 t5 blind --dry-run

# Live 20-case blind generalization benchmark:
uv run python -m evals.run_all --tasks blind --models mistral-5-flash --prompts prod_default --reasoning-effort low --workers 4
```

---

## Architecture Trade-offs & Known Limitations

This repository is engineered as a production-shaped **single-node demo & evaluation harness**; key assumptions and trade-offs are explicit by design:

1. **SQLite WAL Single-Node vs Horizontal Multi-Worker Scale**: Using SQLite (`WAL` + `BEGIN IMMEDIATE` write locks + optimistic concurrency version checks across LLM inference) gives zero-Docker local reproducibility and sub-30ms matching for 420 specialists. Multi-instance production deployment would migrate the 19-table 3NF schema to PostgreSQL (`SELECT ... FOR UPDATE`) and replace the in-process `EventBus` with Redis Streams / PubSub.
2. **Demo Persona Switcher vs Production Auth / RBAC**: The top-right persona selector and `?role=` SSE filtering enable single-user 4-role demos. Production deployment requires SSO/OIDC JWT verification so role scoping is derived strictly from authenticated server-side claims rather than client query parameters.
3. **Defense-in-Depth DLP vs Formal Confidentiality Proof**: Layer-1 field whitelisting structurally prevents `internal_only_metadata` from entering brief prompts, and Layer-3 (`scan_brief_for_leaks`) catches structured leakage patterns (rates, competing active customers, medical/HR keywords, XML tags). Regex/entity DLP cannot formally prove zero paraphrased leakage from untrusted free-text notes — which is why all generated briefs enforce `is_draft_only=True` for human review before external send.
4. **Latency vs Accuracy Model Routing**: Running `T1/T1b/T2/T4/T5` on `mistral-5-flash` (`reasoning_effort="low"`, overridable via `MISTRAL_DOMAIN_MODEL=mistral-large-latest`) achieves **20/20 (100%)** on the blind generalization suite at **`1.8–4.2s` p50 latency** and **12.5× lower cost** than `mistral-large-latest` (`6–19s` p50). Perceived latency is further minimized via sub-second `mistral-small-latest` Step-1 casual routing (`~0.6s`), live Slack `⏳` placeholders updated in place, and asynchronous background T4 brief generation.
5. **Known Un-Overfit Eval Residuals**: On post-decontamination dev benchmarks, `T1` has 3–5 residual misses (`90.7–94.4%`, e.g., inferring client industry from bare brand names belongs in CRM account metadata rather than FTS5 skill aliases) and `T1b` has 1 miss (`37/38 = 97.4%`, Step-1 router taking `pass_through` on a combined FTE+skill follow-up). Both are left intentionally un-gamed and documented in [`docs/eval-decisions.md`](docs/eval-decisions.md).
6. **Queue Read-Model SQL Batching at Large Scale**: `build_staffing_queue()` loads per-project/request plans, allocations, and briefs with straightforward per-row SQLite subqueries (`< 10 ms` locally on 420 specialists). Scaling to 5,000+ concurrent projects on PostgreSQL would batch those lookups with `WHERE project_id = ANY(...)` / window queries and cursor pagination.

---

## Documentation

- **Component Guides:** [`backend/README.md`](backend/README.md) · [`frontend/README.md`](frontend/README.md) · [`evals/README.md`](evals/README.md)
- **Engineering & Eval Decisions:** [`docs/eval-decisions.md`](docs/eval-decisions.md) · [`docs/ai-and-integrations-contract.md`](docs/ai-and-integrations-contract.md) · [`docs/data-schema.md`](docs/data-schema.md) · [`docs/fake-cases.md`](docs/fake-cases.md)
- **Interactive Visual Specs (open in browser):** [`docs/ai-pipeline-v3.html`](docs/ai-pipeline-v3.html) · [`docs/request-lifecycle-graph.html`](docs/request-lifecycle-graph.html) · [`docs/data-schema.html`](docs/data-schema.html) · [`docs/prompts-review.html`](docs/prompts-review.html)
- **Slack Setup:** [`docs/slack-setup-guide.md`](docs/slack-setup-guide.md) · [`docs/slack-app-manifest.yaml`](docs/slack-app-manifest.yaml)

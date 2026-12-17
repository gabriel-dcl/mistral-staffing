# Backend Architecture (`backend/`)

FastAPI + SQLite/FTS5 + Mistral AI SDK v3 (`mistralai>=3.12.0`) backend structured as **Pragmatic Domain Slices** with strict separation between LLM inference and deterministic business rules (`R1–R9`).

---

## 1. Architecture Style & Module Boundaries

The codebase is organized by business domain rather than horizontal layers, with a thin shared `core/` kernel and an explicit `adapters/` boundary for external channels. Three architectural invariants are **strictly enforced by AST tests in `tests/`**:
1. **Zero cross-module `_private` imports** inside `backend/`.
2. **Zero raw SQL inside FastAPI `router.py` files** — all HTTP routers delegate DB access to pure-function `repository.py` modules (`(conn, ...)`), keeping routers strictly HTTP-only without Java-style boilerplate classes.
3. **Isolated system prompts** — all 4 AI domains (`intake`, `staffing/cutover`, `briefs`, `analytics`) store their versioned prompts in dedicated `prompts.py` modules (exported verbatim to [`docs/prompts-review.html`](../docs/prompts-review.html)).

```text
backend/
├── adapters/            # External channel boundary (live Slack Socket Mode vs dry-run simulator)
├── core/                # Shared kernel (config, SQLite WAL pool, schema/seed, taxonomy, LLM client, EventBus)
└── domains/
    ├── intake/          # Step-1 FTS5 router, T1 intake, T1b atomic patches, R1–R3 rules, UX responder
    ├── staffing/        # Unified coverage, deterministic matching, Plans B (0 LLM), shared orchestrator
    │   ├── plans/       # Plan proposal, specialist check-in, AL approval & R5 confirmation lifecycle
    │   └── cutover/     # T2 post-staffing change of plan, R7 cutover actions & 1E absence replacement
    ├── talent/          # 420-specialist directory, check-in inbox & working-day capacity calendar math
    ├── briefs/          # T4 cloisonned brief writer (3-layer R9 + DLP) & RFC 5545 .ics export
    ├── analytics/       # T5 Leadership KPIs (R8/R9), shortage alerts, 2-step SQL Q&A & SSE stream
    └── slack/           # Live Slack Socket Mode worker, Block Kit builders, inbound handlers & outbox simulator
```

**Domain module convention:** Each domain follows a flat `router.py` (HTTP-only) → services/rules → `repository.py` (SQL functions) layout; AI domains keep versioned system prompts in dedicated `prompts.py` files.

---

## 2. AI vs Deterministic Boundary (2-Model Mistral Fleet)

Mistral **never** writes raw SQL, never computes availability or working days, and never mutates SQLite directly. Every LLM output passes through a strict Pydantic `chat.parse()` contract and a deterministic Python validator before touching the database.

| Stage | Model & Contract | Deterministic Safeguard |
|---|---|---|
| **Step 1 Router** (`intake/thread_router.py`) | `mistral-small-latest` · `chat.parse(RouterDecision)` (`pure_casual_chat` \| `staffing_catalog_search` \| `staffing_pass_through`) | Executes FTS5 `search_jobs` + `search_skills` in Python; mitigates the tool-calling bias observed with free-form `chat.complete` (`~0.6s` on casual chat). |
| **T1 Intake** (`intake/agent.py`) | `mistral-large-latest (r=low)` · `chat.parse(LLMIntakeExtraction)` | Rejects non-canonical slugs, expands `jobs → job_skills` into weighted skills, enforces `R1–R3` completeness & `R8` pre-sales scope. |
| **T1b Corrections & Q&A** (`intake/agent.py`) | `mistral-large-latest (r=low)` · `chat.parse(LLMCorrectionPatch)` | Order-independent `list[PatchOperation]` (avoids constrained-decoding FSM key-ordering drops); read-only Q&A blocked from mutations. |
| **T3 Matching & Plans B** (`staffing/plan_b.py`) | **0 LLM (deterministic Python/SQL)** | Exact working-day math, `<= 1.0 FTE` overbooking check, sliding handover overlaps, `skill_score >= 40.0` floor (`< 30ms`). |
| **T2 Change of Plan** (`staffing/cutover/agent.py`) | `mistral-large-latest (r=low)` · `chat.parse(LLMChangeOfPlanExtraction)` | FSM-proof `ActionParam` `[{key, value}]`; strict `intent == "change_of_plan"` write guard; R7 `max(today, effective_date)` clamping. |
| **T4 Cloisonned Briefs** (`briefs/agent.py`) | `mistral-large-latest (r=low)` · `chat.parse(LLMBriefOutput)` | **3-layer R9 defense**: Layer-1 field whitelist (`sanitizer.py`), Layer-2 case-insensitive XML spotlighting, Layer-3 post-LLM DLP scanner (`scan_brief_for_leaks`), mandatory `is_draft_only=True`. |
| **T5 Leadership Q&A** (`analytics/qa_agent.py`) | `mistral-large-latest (r=low)` · 2-step `chat.parse(LeadershipToolPlan)` → `LeadershipQAResult` | Short-lived read-only SQLite connection opened **only** during SQL tool execution (never held across LLM calls); strict R9 anti-surveillance refusals. |
| **UX Responder** (`intake/responder.py`) | `mistral-small-latest` · Chat Completion (`~0.45s`) | Deterministic Python guard appending any missing blocking fields omitted by the LLM reply. |

---

## 3. Data Persistence, Concurrency & Real-Time Events

- **Schema (`core/schema.sql`)**: **19 normalized 3NF tables** across 5 clusters (Shared Taxonomies, Talent & Time Off, Commercial Demand, Plans & Allocations, Briefs/Threads/Audit/Alerts) + `people_fts` SQLite FTS5 virtual table. ER diagram and design notes live in [`docs/data-schema.md`](../docs/data-schema.md).
- **Write Serialization & Optimistic Concurrency**:
  - SQLite runs in `WAL` mode with `busy_timeout = 5000` and `PRAGMA foreign_keys = ON`.
  - All state-changing staffing mutations acquire `BEGIN IMMEDIATE` via `db_session(immediate=True)` (`staffing/orchestrator.py`).
  - Long-running LLM flows (`intake/service.py`, `cutover/service.py`) release the DB connection during Mistral inference and check optimistic row version stamps (`updated_at`) before committing, rejecting stale concurrent writes with HTTP `409 Conflict`.
- **Post-Commit Transactional `EventBus` (`core/events.py`)**:
  - Events published inside `db_session()` are buffered in a `ContextVar` and flushed **only after SQLite commits** (preventing rolled-back transactions from publishing events to SSE or Slack).
  - `/api/events/stream?role={al|sm|staff|lead}` sanitizes every SSE payload per role (`_sanitize_sse_payload_for_role`): Account Leads never receive `staff_feedback`, `collisions`, `winner_customer`, or `replan_options`.

---

## 4. Core Business Invariants (`R1–R9`)

| Rule | Invariant Enforced in Deterministic Code |
|---|---|
| **R1** | Composite deals split cleanly into linked `staffing_requests` (`scoping` → `delivery` via `preceded_by_request_id`) under one `project`. |
| **R2** | Remote 1h workshops use `adhoc_hours` (`0.0 FTE`); `hard_onsite` workshops enforce a `0.5 FTE` half-day presence block and respect `exclusive_focus`. |
| **R3** | Requests stay `needs_info` until all blocking fields (dates/window, region, work mode, city if onsite, skills) are satisfied — preventing silent bypass of missing criteria. |
| **R4** | Capacity respects `time_off`, `open_to_adhoc`, `max_adhoc_hours_per_week`, and `exclusive_focus` war-room locks. |
| **R5** | **Overbooking guard (`<= 1.0 FTE`)**: confirming a plan atomically validates capacity, supersedes conflicting `proposed` soft-holds on other projects, and logs `COLLISION_SUPERSEDED`. |
| **R6** | Plan B generator enumerates direct (`nominal`), `relay` (max 2 people, ≥ 2 wks, overlap ≥ 2 working days), `senior_advisor` (`0.25 FTE`), `date_shift`, and `cross_region` (≥ 3h TZ overlap). |
| **R7** | Mid-flight cutovers never delete confirmed history: past work freezes as `completed`, future capacity releases as `released`, and pre-kickoff shifts trigger `upgrade_rescan`. |
| **R8** | Leadership contract KPIs (`staffed_headcount_on_contracts`, `staffed_fte`, `contract_value_per_fte`) strictly isolate `customer_contract` from `pre_sales` and freeze historical terms on mid-flight conversions. |
| **R9** | Strict audience isolation across API read models (`read_models.py`), SSE streams (`events.py`), Slack channels (`bridge.py`), T4 briefs (`sanitizer.py`), and T5 anti-surveillance KPIs (`kpis.py`). |

---

## 5. REST & SSE API Surface

Interactive OpenAPI documentation (all schemas and endpoints) is served live at `http://127.0.0.1:8000/docs`.

| Route Prefix | Responsibility |
|---|---|
| `/api/health`, `/api/taxonomy/*` | Service health check, canonical skill & job catalogs |
| `/api/intake/*` | Direct `T1` parse & multi-turn Account Lead thread conversations (`T1` / `T1b` / `T2`) |
| `/api/staffing/*`, `/api/change-of-plan/*` | Queue projection, manual PATCH, Plans A/B, propose/approve/confirm/withdraw, `T2` cutover & 1E replacements |
| `/api/talent/*` | 420-specialist directory, check-in inbox & unavailability declarations |
| `/api/briefs/*` | Single/batch `T4` cloisonned brief generation & RFC 5545 `.ics` export |
| `/api/analytics/*`, `/api/events/stream`, `/api/demo/reset` | Leadership KPIs, `T5` grounded Q&A, alert directives, role-scoped SSE stream & scenario reset |
| `/api/slack/*` | Live Socket Mode status, dry-run outbox inspection & event simulation |

---

## 6. Running & Testing the Backend

```bash
# Install dependencies (add `--extra slack` for live Slack Socket Mode)
uv sync

# Start API server (auto-seeds SQLite DB on first boot)
uv run uvicorn backend.main:app --host 127.0.0.1 --port 8000

# Run full offline CI suite (254 tests, zero API key needed)
uv run pytest -q

# Lint all Python code
uv run ruff check backend tests evals scripts

# Regenerate verbatim prompt audit page (docs/prompts-review.html)
uv run python scripts/export_prompts_html.py
```

For Slack Socket Mode setup (4-channel loop without ngrok), see [`docs/slack-setup-guide.md`](../docs/slack-setup-guide.md).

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
├── main.py                      # FastAPI entrypoint, lifespan (DB seed + Slack worker), router wiring, SPA mount
├── adapters/
│   └── channel.py               # Channel abstraction (live Slack Socket Mode vs dry_run_simulator fallback)
├── core/
│   ├── config.py                # Pydantic Settings (.env loading: Mistral API, DB path, Slack tokens)
│   ├── db.py                    # SQLite WAL connection pool, db_session(immediate=...), idempotent migrations
│   ├── events.py                # Post-commit transactional EventBus + role-scoped SSE redaction (R9)
│   ├── exceptions.py            # Typed domain errors (NotFoundError, ConflictError, ValidationError)
│   ├── llm.py                   # Mistral SDK v3 client wrapper, retry/timeout, usage & latency tracking
│   ├── schema.sql               # 19-table 3NF ANSI SQL + FTS5 schema (Postgres-ready)
│   ├── seed.py                  # Deterministic 420-specialist seeder + demo scenarios (1B, 1A, 2B)
│   ├── taxonomy.py              # 56 canonical skills, 9 weighted job bundles, ISO languages
│   └── utils.py                 # Shared helpers
└── domains/
    ├── intake/                  # T1 initial intake, T1b atomic patches, Step-1 router, UX responder
    │   ├── thread_router.py     # Step-1 Small 4 chat.parse(RouterDecision) + FTS5 catalog search
    │   ├── skill_search.py      # In-memory SQLite FTS5 SkillCatalogIndex & JobCatalogIndex (Unicode folded)
    │   ├── agent.py             # Large 4 (r=low) structured extraction (T1 v2) & atomic patcher (T1b v2_patch)
    │   ├── prompts.py           # Versioned T1, T1b, Step-1 Router & UX Responder system prompts
    │   ├── schemas.py           # Strict Pydantic contracts (LLMIntakeExtraction, PatchOperation, ...)
    │   ├── rules.py             # Deterministic R1–R3 completeness gate, R8 pre-sales tagging, city normalization
    │   ├── patch_engine.py      # Order-independent apply_correction_patch() & job-to-weighted-skill expansion
    │   ├── persistence.py       # Transactional DB upsert preserving confirmed requests in multi-phase projects
    │   ├── repository.py        # Pure-function SQL queries for intake threads
    │   ├── responder.py         # Small 4 natural EN/FR reply + Python R3 missing-field guard
    │   ├── service.py           # Conversation orchestration (T1 -> T1b -> T2 routing + optimistic concurrency)
    │   └── router.py            # /api/intake/* REST endpoints (HTTP-only, 0 SQL)
    ├── staffing/                # Matching, Plans B (0 LLM), Plan lifecycle, Cutover R7, Read models
    │   ├── coverage.py          # Single unified slot/window coverage & prorated unfilled-demand engine
    │   ├── matcher.py           # Deterministic 420-profile weighted skill + FTS5 bio + capacity ranker
    │   ├── plan_b.py            # 0-LLM Plan A / B1 Relay / B2 Advisor / B3 Shift / B4 Cross-Region / 1D Upgrade
    │   ├── orchestrator.py      # Shared Web + Slack BEGIN IMMEDIATE transactional orchestrator & async T4 briefs
    │   ├── plans/               # Modular plan lifecycle package (with backward-compatible plan_service.py facade)
    │   │   ├── proposal.py      # propose_plan_for_request, withdraw_plan, mark_request_unfilled_and_alert
    │   │   ├── approvals.py     # respond_staff_checkin (reactive decline loop), decide_plan_by_account_lead
    │   │   ├── confirmation.py  # validate_plan_allocations_capacity, confirm_plan (R5 + honest bypassed_by_sm)
    │   │   └── lifecycle_helpers.py # Supersession, R5 collision arbitration, alert auto-close, AL thread sync
    │   ├── cutover/             # T2 post-staffing change of plan & R7 cutover engine
    │   │   ├── agent.py         # Large 4 (r=low) 14-action ActionParam extractor + read-only Plan Q&A
    │   │   ├── prompts.py       # Versioned T2 Change-of-Plan system prompt
    │   │   ├── schemas.py       # FSM-proof [{key, value}] ActionParam schema
    │   │   ├── rules.py         # R7 cutover_date = max(today, effective_date), grounding, intent=="change_of_plan" guard
    │   │   ├── actions.py       # SQL execution for all 14 action types (dates, FTE, HC, skills, kind, cancel)
    │   │   ├── absence.py       # Mid-flight specialist unavailability (1E) -> completed/partial/replacement
    │   │   └── service.py       # End-to-end cutover transaction & R9-scoped response builder
    │   ├── read_models.py       # Queue & active-plan projections with strict R9 AL redaction
    │   ├── repository.py        # Pure-function staffing lookups
    │   ├── request_patch_service.py # Direct Web UI PATCH handler (preserves weights, invalidates stale plans)
    │   └── router.py            # /api/staffing/* & /api/change-of-plan/* endpoints (HTTP-only, 0 SQL)
    ├── talent/                  # Specialist directory, inbox, capacity calendar math
    │   ├── capacity.py          # Working-day calendar, 1.0 - PTO - SUM(confirmed), prorated FTE & overlaps
    │   ├── repository.py        # Pure-function pool, specialist inbox & taxonomy SQL queries
    │   └── router.py            # /api/talent/* & /api/taxonomy/* endpoints (HTTP-only, 0 SQL)
    ├── briefs/                  # T4 cloisonned brief writer (3-layer R9 + DLP) & RFC 5545 .ics export
    │   ├── sanitizer.py         # Layer-1 whitelist + case-insensitive XML spotlighting + Layer-3 DLP scanner
    │   ├── prompts.py           # Versioned T4 Brief Writer system prompt
    │   ├── agent.py             # Large 4 (r=low) LLMBriefOutput + in-agent Layer-3 DLP enforcement
    │   ├── repository.py        # Pure-function customer isolation lookup for Layer-3 DLP
    │   ├── service.py           # Parallel ThreadPoolExecutor brief generation (client/mission/handover, draft-only)
    │   ├── ics.py               # .ics download & Google Calendar link generator
    │   └── router.py            # /api/briefs/* endpoints (HTTP-only, 0 SQL)
    ├── analytics/               # T5 Leadership KPIs, alerts, grounded SQL Q&A, SSE stream, demo reset
    │   ├── kpis.py              # Pure SQL R8/R9 KPIs (contracts, ACV/FTE, prorated unfilled, systemic latency)
    │   ├── prompts.py           # Versioned T5 Tool-Router & Synthesis system prompts
    │   ├── qa_agent.py          # 2-step chat.parse(LeadershipToolPlan) -> read-only SQL tools -> synthesis
    │   ├── repository.py        # Pure-function leadership alerts queries & directive updates
    │   └── router.py            # /api/analytics/*, /api/events/stream, /api/demo/reset (HTTP-only, 0 SQL)
    └── slack/                   # Live Slack Socket Mode + Block Kit + zero-token Dry-Run Simulator
        ├── blocks.py            # Block Kit card builders (4 role channels)
        ├── bridge.py            # EventBus listener dispatching cards asynchronously to Slack channels
        ├── handlers.py          # Inbound message/button/modal/slash-command handlers calling shared orchestrator
        ├── socket_worker.py     # Outbound WebSocket Socket Mode lifecycle (0 ngrok)
        ├── transport.py         # Live WebClient vs in-memory outbox simulator
        └── router.py            # /api/slack/* status, outbox & simulation endpoints
```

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

- **Schema (`core/schema.sql`)**: **19 normalized 3NF tables** across 5 clusters (Shared Taxonomies, Talent & Time Off, Commercial Demand, Plans & Allocations, Briefs/Threads/Audit/Alerts) + `people_fts` SQLite FTS5 virtual table. Full DDL and design notes live in [`docs/data-schema.md`](../docs/data-schema.md).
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

## 5. REST & SSE API Reference (40 Endpoints)

| Domain | Endpoints |
|---|---|
| **Health & Taxonomy** | `GET /api/health` · `GET /api/taxonomy/skills` · `GET /api/taxonomy/jobs` |
| **Intake (`T1` / `T1b`)** | `POST /api/intake/parse` · `GET /api/intake/threads` · `POST /api/intake/threads` · `GET /api/intake/threads/{thread_id}` · `POST /api/intake/threads/{thread_id}/message` |
| **Staffing & Plans** | `GET /api/staffing/queue` · `PATCH /api/staffing/requests/{request_id}` · `GET /api/staffing/requests/{request_id}/plans` · `POST /api/staffing/requests/{request_id}/propose` · `POST /api/staffing/requests/{request_id}/escalate-unfilled` · `GET /api/staffing/requests/{request_id}/replacement-candidates` · `POST /api/staffing/assign-replacement` · `POST /api/staffing/plans/{plan_id}/al-decision` · `POST /api/staffing/plans/{plan_id}/confirm` · `POST /api/staffing/plans/{plan_id}/withdraw` · `POST /api/staffing/allocations/{allocation_id}/staff-checkin` |
| **Change of Plan (`T2`)** | `POST /api/change-of-plan/parse` · `POST /api/staffing/projects/{project_id}/apply-change` |
| **Talent (420 Pool)** | `GET /api/talent/people` · `GET /api/talent/people/{person_id}/inbox` · `POST /api/talent/people/{person_id}/unavailability` |
| **Briefs (`T4`) & `.ics`** | `POST /api/briefs/generate` · `GET /api/briefs/projects/{project_id}` · `POST /api/briefs/projects/{project_id}/generate-all` · `GET /api/briefs/allocations/{allocation_id}/ics` |
| **Analytics (`T5`) & Live** | `GET /api/analytics/dashboard` · `POST /api/analytics/qa` · `POST /api/analytics/alerts/{alert_id}/directive` · `GET /api/events/stream` · `POST /api/demo/reset` |
| **Slack (Live / Dry-Run)** | `GET /api/slack/status` · `GET /api/slack/outbox` · `POST /api/slack/outbox/clear` · `POST /api/slack/simulate/message` · `POST /api/slack/simulate/action` · `POST /api/slack/simulate/view` · `POST /api/slack/simulate/command` |

Interactive OpenAPI docs are served live at `http://127.0.0.1:8000/docs`.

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

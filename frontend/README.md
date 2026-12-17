# Frontend Architecture (`frontend/`)

React 18 + TypeScript + Vite 6 + Tailwind CSS v4 studio serving all **4 staffing personas** (`Account Lead`, `Staffing Manager`, `Specialist`, `VP Leadership`) with real-time role-scoped SSE synchronization, live-filling intake forms, and zero external state-management boilerplate.

---

## 1. Tech Stack

- **Framework:** React `18.3` + TypeScript `5.7` (strict mode)
- **Bundler & Dev Server:** Vite `6.1` (proxies `/api/*` → `http://127.0.0.1:8000` in dev)
- **Styling:** Tailwind CSS `4.0` (`@tailwindcss/vite`) + Lucide icons (`lucide-react`)
- **Testing:** Built-in `node --test` compiled via `tsconfig.tests.json` (zero extra test runner dependencies)

---

## 2. Directory & Component Architecture

The UI is split cleanly into a thin app shell (`App.tsx`), 4 persona studios, reusable UI primitives, a typed API client, and **pure TypeScript state modules** that are unit-tested independently from React.

```text
frontend/
├── vite.config.ts                     # Dev server (port 5173) + /api proxy to FastAPI (port 8000)
├── tsconfig.tests.json                # Compiles pure src/state/* modules for Node unit tests
├── tests/
│   └── staffing.test.mjs              # 6 offline unit tests (patch diffing, offer status, cutover outcomes)
└── src/
    ├── main.tsx                       # React entrypoint
    ├── App.tsx                        # Persona routing, URL deep-links, SSE listener, global ⌘K & Toast
    ├── types.ts                       # Shared TypeScript API contracts matching FastAPI responses
    ├── api/
    │   └── client.ts                  # Typed fetch wrapper for all /api/* endpoints
    ├── state/                         # Pure, framework-agnostic business/UI logic
    │   ├── personas.ts                # 4 role definitions, navigation trees, quick specialists, page titles
    │   ├── offerStatus.ts             # 5-step AL offer pipeline derivation (R9-safe, unit-tested)
    │   ├── requestEditor.ts           # Minimal-diff PATCH payload builder preserving skill weights (unit-tested)
    │   ├── cutoverOutcome.ts          # T2 cutover outcome classifier: applied / partial / blocked (unit-tested)
    │   └── urgent.ts                  # Staffing Manager urgent alert aggregator (declines, cutovers, R5 collisions)
    └── components/
        ├── layout/
        │   ├── Sidebar.tsx            # Role-contextual navigation, live badge counts, connection indicator
        │   └── TopBar.tsx             # Page header, ⌘K trigger, account switcher (with pending specialist hints) & Demo Reset
        ├── account-lead/
        │   ├── AccountLeadStudio.tsx  # Router across Demands, Approvals, and Client Briefs
        │   ├── IntakeThreadWorkspace.tsx # 3-column workspace: Discussions | Chat | Offer Status + Form
        │   ├── OfferStatusBanner.tsx  # Standalone 5-step status recap card above the request form
        │   ├── LiveRequestForm.tsx    # Live-filling & keyboard-editable request form (dirty-safe)
        │   ├── ApprovalsView.tsx      # Pending AL plan approvals with inline rejection feedback
        │   └── ClientBriefsView.tsx   # R9 external-safe client brief generator (FR/EN) & clipboard copy
        ├── staffing-manager/
        │   ├── StaffingManagerStudio.tsx # Triage queue with status/urgent filters & search
        │   ├── RequestDrawer.tsx      # Slide-over 4-tab drawer container (332 LOC)
        │   ├── request-drawer/        # Modular drawer tabs
        │   │   ├── PlansTab.tsx       # Plans A/B + Mini-Gantt, sequential vs parallel propose, 1E replacement
        │   │   ├── PatchTab.tsx       # Direct criteria editing (locked cleanly on confirmed/partial)
        │   │   ├── CutoverTab.tsx     # Natural-language T2 change-of-plan input & structured outcome summary
        │   │   ├── BriefsTab.tsx      # Full project briefs viewer & FR/EN generator
        │   │   ├── MissingFields.tsx  # Blocking missing-field banner for needs_info requests
        │   │   └── ganttUtils.ts      # Slot timeline geometry & role color mapping
        │   ├── UrgentActionsView.tsx  # Dedicated action queue (declines, rejections, collisions, date sync)
        │   ├── CapacityGanttView.tsx  # Multi-lane team timeline across active & proposed allocations
        │   └── TalentDirectoryView.tsx # Searchable 420-specialist directory with 1-click specialist switch
        ├── specialist/
        │   └── SpecialistStudio.tsx   # Check-in Inbox (accept/decline + .ics), Schedule + 1E absence form, Mission Briefs, Profile
        ├── leadership/
        │   └── LeadershipStudio.tsx   # Executive KPIs (contracts, ACV/FTE, ranked regional unfilled), Shortage Alerts, KPI Q&A
        └── ui/
            ├── CommandPalette.tsx     # Global ⌘K / Ctrl+K switcher across roles, views, and active requests
            ├── StatusPill.tsx         # Consistent status badges
            ├── Toast.tsx              # Non-blocking notification toast
            └── MistralLogo.tsx        # Brand mark
```

---

## 3. How State, Real-Time Sync & Editing Safety Work

### Role-Scoped Real-Time SSE (`App.tsx`)
- Opens `new EventSource('/api/events/stream?role=' + account)` and reconnects only when the active role changes.
- Bursts of backend events (e.g., auto-confirm + brief generation) are debounced (`200ms`) before triggering a single `refreshAll()`.
- Every `refreshAll()` increments a monotonic sequence counter (`refreshSeqRef`) so slow out-of-order HTTP responses never overwrite fresher state.
- When `account === "al"`, `api.getQueue({ includeInternalBriefs: false })` enforces R9 isolation end-to-end: Account Leads never receive internal specialist decline feedback, draft plans, or competing customer collisions.

### Non-Clobbering Live Form Editing
- **Account Lead (`LiveRequestForm.tsx`)**: Tracks `manualFields` locally while the user edits fields. Incoming SSE refreshes never overwrite unsaved edits on the active request; conversely, fields freshly updated by the chat flash briefly (`aiFlashedFields`) so changes are immediately visible.
- **Staffing Manager (`PatchTab.tsx` + `state/requestEditor.ts`)**: Snapshots an immutable `base` draft when editing begins and computes a minimal field-level diff via `buildStaffingPatch(base, draft)`. Renaming a customer or reordering skill chips never resubmits implicit job skills or resets backend skill weights.
- **Locked Confirmed/Partial Requests**: Direct PATCH editing is disabled on `confirmed` and `partial` requests and redirects cleanly to the `Changement de plan` (`CutoverTab.tsx`) tab so confirmed history is never corrupted.

### Standalone Offer Status Recap (`OfferStatusBanner.tsx` + `state/offerStatus.ts`)
- Displays a 5-step lifecycle card (`Qualification` → `Staffing` → `Équipe` → `Validation` → `Confirmé`) above `Fiche besoin` for the selected role.
- Respects R9 strictly: during sequential specialist check-in (`status === "proposed"` with `draft` plans stripped by the API), it surfaces *"Acceptation équipe en cours"* without exposing unconfirmed candidate names. Once `sent_to_al`, it surfaces inline **Approuver / Détails** actions; once `confirmed`, it displays the confirmed team.

### Deep-Linking & Demo Controls
- Supports direct URL deep-links used by Slack `#staffing-ops` cockpit buttons:
  - `?role=sm&project=PRJ-...&request=REQ-...` opens the Staffing Manager view with the target `RequestDrawer` already open.
  - `?role=al|sm|staff|lead&page=...` or `#sm` jumps directly to a persona and page.
- Top-right account switcher dynamically surfaces specialists who currently have pending proposals (1-click jump to their inbox) plus 1-click Demo Reset (`golden_1b`, `golden_1a`, `golden_2b`).

---

## 4. Development, Testing & Production Build

```bash
cd frontend
npm install

# Start Vite dev server on http://127.0.0.1:5173 (requires FastAPI backend on port 8000)
npm run dev

# Run offline TypeScript + Node unit tests (6 tests in tests/staffing.test.mjs)
npm test

# Type-check & build production bundle into frontend/dist/
# (automatically served by FastAPI at http://127.0.0.1:8000/)
npm run build
```

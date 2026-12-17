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
├── tests/                             # Offline Node unit tests for pure TypeScript state logic
└── src/
    ├── api/                           # Typed fetch client for FastAPI endpoints
    ├── state/                         # Pure, framework-agnostic UI/business logic (unit-tested outside React)
    └── components/
        ├── layout/                    # App shell navigation, persona switcher & live status header
        ├── account-lead/              # Intake chat, offer status recap, live form, approvals & client briefs
        ├── staffing-manager/          # Triage queue, urgent actions, capacity Gantt & talent directory
        │   └── request-drawer/        # Modular slide-over tabs (Plans A/B, PATCH editor, Cutover, Briefs)
        ├── specialist/                # Check-in inbox, personal schedule + 1E absence form & mission briefs
        ├── leadership/                # Executive KPIs, shortage alerts & grounded SQL Q&A
        └── ui/                        # Shared primitives (⌘K command palette, status badges, toasts)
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

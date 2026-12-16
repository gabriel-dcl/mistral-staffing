import { useCallback, useEffect, useState } from "react";
import {
  Users,
  MessageSquare,
  Briefcase,
  BarChart3,
  CheckCircle2,
  AlertCircle,
  RotateCcw,
  Radio,
} from "lucide-react";
import { apiJson, HealthInfo, ProjectQueueItem } from "./api";
import AccountLeadView from "./components/AccountLeadView";
import StaffingManagerView from "./components/StaffingManagerView";
import SpecialistInboxView from "./components/SpecialistInboxView";
import LeadershipView from "./components/LeadershipView";

type RoleTab = "account_lead" | "staffing_manager" | "specialist" | "leadership";

const TABS: { id: RoleTab; label: string; subtitle: string; icon: typeof Users }[] = [
  { id: "account_lead", label: "Account Lead", subtitle: "Thread Simulator, Plans B & Briefs", icon: MessageSquare },
  { id: "staffing_manager", label: "Staffing Manager", subtitle: "420+ Match, Plans B & Cutovers", icon: Users },
  { id: "specialist", label: "Specialist (Staffé)", subtitle: "Inbox, .ics & Unavailability", icon: Briefcase },
  { id: "leadership", label: "Leadership", subtitle: "Live KPIs (R8/R9) & T5 Q&A", icon: BarChart3 },
];

export default function App() {
  const [activeTab, setActiveTab] = useState<RoleTab>("account_lead");
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [projects, setProjects] = useState<ProjectQueueItem[]>([]);
  const [sseConnected, setSseConnected] = useState(false);
  const [refreshTick, setRefreshTick] = useState(0);
  const [resetCounter, setResetCounter] = useState(0);
  const [resetting, setResetting] = useState(false);
  const [resetError, setResetError] = useState<string | null>(null);

  const refreshAll = useCallback(() => {
    apiJson<HealthInfo>("/api/health").then(setHealth).catch(() => setHealth(null));
    apiJson<{ projects: ProjectQueueItem[] }>("/api/staffing/queue")
      .then((d) => setProjects(d.projects))
      .catch(() => {});
    setRefreshTick((t) => t + 1);
  }, []);

  useEffect(() => {
    refreshAll();
    const es = new EventSource("/api/events/stream");
    es.onopen = () => setSseConnected(true);
    es.onerror = () => setSseConnected(false);
    es.onmessage = (ev) => {
      try {
        const parsed = JSON.parse(ev.data);
        if (parsed.type && parsed.type !== "connected") {
          refreshAll();
        }
      } catch {
        /* ignore keep-alive */
      }
    };
    return () => es.close();
  }, [refreshAll]);

  const handleReset = async (scenario: "golden_1b" | "golden_1a" | "golden_2b") => {
    setResetting(true);
    setResetError(null);
    try {
      await apiJson("/api/demo/reset", {
        method: "POST",
        body: JSON.stringify({ scenario }),
      });
      setResetCounter((c) => c + 1);
      refreshAll();
    } catch (e) {
      setResetError(e instanceof Error ? e.message : String(e));
    } finally {
      setResetting(false);
    }
  };

  const smActionCount = projects
    .filter((p) => !["PRJ-ALPHA", "PRJ-BETA", "PRJ-GAMMA"].includes(p.id) && p.commercial_stage !== "cancelled")
    .flatMap((p) => p.requests)
    .reduce((acc, r) => {
      let n = 0;
      if ((r.status === "ready" || r.status === "unfilled") && (r.declined_allocations?.length ?? 0) > 0) n += 1;
      if (r.status === "partial") n += 1;
      if (r.status === "ready" && Boolean(r.latest_rejected_plan)) n += 1;
      if (r.status === "ready" && Boolean(r.collision_superseded_notice)) n += 1;
      if (Boolean(r.dates_out_of_sync)) n += 1;
      return acc + n;
    }, 0);

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <header className="border-b border-slate-200 bg-white px-6 py-3.5">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold tracking-tight text-slate-900">
              Mistral Staffing <span className="text-orange-600">AI</span>
            </h1>
            <p className="text-xs text-slate-500">
              420 specialists · SQLite/FTS5 deterministic engine · 2-model Mistral fleet (Small 4 + Large 4 r=low)
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 font-medium text-slate-700">
              {health?.status === "ok" ? (
                <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
              ) : (
                <AlertCircle className="h-3.5 w-3.5 text-amber-500" />
              )}
              {health?.database ? `${health.database.people} profiles` : "API Offline"}
            </span>
            <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 font-medium text-slate-700">
              <Radio className={`h-3 w-3 ${sseConnected ? "text-emerald-600" : "text-slate-400"}`} />
              {sseConnected ? "SSE Live" : "Syncing"}
            </span>

            {/* Instant 60ms Demo Scenario Reset Switcher */}
            <div className="flex items-center gap-1 rounded-lg border border-slate-200 bg-slate-50 p-0.5">
              <RotateCcw className={`ml-1.5 h-3 w-3 text-slate-500 ${resetting ? "animate-spin" : ""}`} />
              {(
                [
                  ["golden_1b", "1B Plans B"],
                  ["golden_1a", "1A Nominal"],
                  ["golden_2b", "2B War-Room"],
                ] as const
              ).map(([sc, label]) => (
                <button
                  key={sc}
                  type="button"
                  disabled={resetting}
                  onClick={() => handleReset(sc)}
                  className="rounded-md px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-white hover:text-orange-700"
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-7xl px-6 py-5">
        {resetError && (
          <div className="mb-4 rounded-xl border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-700">
            Reset failed: {resetError}
          </div>
        )}
        <nav className="mb-5 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {TABS.map((tab) => {
            const Icon = tab.icon;
            const isActive = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => setActiveTab(tab.id)}
                className={`flex items-start gap-3 rounded-xl border p-3.5 text-left transition ${
                  isActive
                    ? "border-orange-500 bg-orange-50/60 shadow-xs"
                    : "border-slate-200 bg-white hover:border-slate-300"
                }`}
              >
                <Icon className={`mt-0.5 h-5 w-5 ${isActive ? "text-orange-600" : "text-slate-400"}`} />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-sm font-semibold text-slate-900">{tab.label}</span>
                    {tab.id === "staffing_manager" && smActionCount > 0 && (
                      <span className="rounded-full bg-red-600 px-2 py-0.5 text-[10px] font-bold text-white shadow-xs">
                        {smActionCount} {smActionCount === 1 ? "action" : "actions"}
                      </span>
                    )}
                  </div>
                  <div className="text-xs text-slate-500">{tab.subtitle}</div>
                </div>
              </button>
            );
          })}
        </nav>

        {activeTab === "account_lead" && (
          <AccountLeadView projects={projects} onRefresh={refreshAll} refreshTick={refreshTick} resetCounter={resetCounter} />
        )}
        {activeTab === "staffing_manager" && (
          <StaffingManagerView projects={projects} onRefresh={refreshAll} refreshTick={refreshTick} resetCounter={resetCounter} />
        )}
        {activeTab === "specialist" && (
          <SpecialistInboxView onRefresh={refreshAll} refreshTick={refreshTick} resetCounter={resetCounter} />
        )}
        {activeTab === "leadership" && <LeadershipView refreshTick={refreshTick} resetCounter={resetCounter} />}
      </main>
    </div>
  );
}

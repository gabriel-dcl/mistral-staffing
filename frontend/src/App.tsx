import { useEffect, useState } from "react";
import { Users, MessageSquare, Briefcase, BarChart3, CheckCircle2, AlertCircle } from "lucide-react";

type RoleTab = "account_lead" | "staffing_manager" | "specialist" | "leadership";

interface HealthResponse {
  status: string;
  env: string;
  mistral_configured: boolean;
  slack_enabled: boolean;
}

const TABS: { id: RoleTab; label: string; subtitle: string; icon: typeof Users }[] = [
  { id: "account_lead", label: "Account Lead", subtitle: "Thread Simulator (Slack mirror)", icon: MessageSquare },
  { id: "staffing_manager", label: "Staffing Manager", subtitle: "Triage, Plans B & Cutovers", icon: Users },
  { id: "specialist", label: "Specialist (Staffé)", subtitle: "Options, Mission & Handover Briefs", icon: Briefcase },
  { id: "leadership", label: "Leadership", subtitle: "KPIs, Unfilled Demand & Q&A", icon: BarChart3 },
];

export default function App() {
  const [activeTab, setActiveTab] = useState<RoleTab>("staffing_manager");
  const [health, setHealth] = useState<HealthResponse | null>(null);

  useEffect(() => {
    fetch("/api/health")
      .then((res) => (res.ok ? res.json() : null))
      .then((data: HealthResponse | null) => setHealth(data))
      .catch(() => setHealth(null));
  }, []);

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <header className="border-b border-slate-200 bg-white px-6 py-4">
        <div className="mx-auto flex max-w-7xl items-center justify-between">
          <div>
            <h1 className="text-xl font-bold tracking-tight text-slate-900">
              Mistral Staffing <span className="text-orange-600">AI</span>
            </h1>
            <p className="text-xs text-slate-500">
              AI-native staffing workflow across 400+ specialists
            </p>
          </div>

          <div className="flex items-center gap-3 text-xs">
            <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-slate-50 px-3 py-1 font-medium text-slate-700">
              {health?.status === "ok" ? (
                <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
              ) : (
                <AlertCircle className="h-3.5 w-3.5 text-amber-500" />
              )}
              API: {health?.status === "ok" ? "Connected" : "Offline"}
            </span>
            <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-slate-50 px-3 py-1 font-medium text-slate-700">
              Channel: {health?.slack_enabled ? "Slack Socket Mode" : "Web Simulator"}
            </span>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-7xl px-6 py-6">
        <nav className="mb-6 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {TABS.map((tab) => {
            const Icon = tab.icon;
            const isActive = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => setActiveTab(tab.id)}
                className={`flex items-start gap-3 rounded-xl border p-4 text-left transition ${
                  isActive
                    ? "border-orange-500 bg-orange-50/60 shadow-sm"
                    : "border-slate-200 bg-white hover:border-slate-300"
                }`}
              >
                <Icon className={`mt-0.5 h-5 w-5 ${isActive ? "text-orange-600" : "text-slate-400"}`} />
                <div>
                  <div className="text-sm font-semibold text-slate-900">{tab.label}</div>
                  <div className="text-xs text-slate-500">{tab.subtitle}</div>
                </div>
              </button>
            );
          })}
        </nav>

        <section className="rounded-2xl border border-slate-200 bg-white p-8 shadow-xs">
          <h2 className="text-lg font-semibold text-slate-900">
            {TABS.find((t) => t.id === activeTab)?.label} Workspace
          </h2>
          <p className="mt-2 text-sm text-slate-600">
            Frontend scaffold ready. Next: run Mistral model &amp; prompt benchmarks in{" "}
            <code className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-xs">evals/</code>, then
            wire the deterministic SQLite/FTS5 staffing engine and live views.
          </p>
        </section>
      </main>
    </div>
  );
}

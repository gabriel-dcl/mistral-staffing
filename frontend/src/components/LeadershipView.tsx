import { useEffect, useState } from "react";
import { BarChart3, Send, ShieldAlert, CheckCircle2, Loader2, Sparkles } from "lucide-react";
import { apiJson } from "../api";

interface DashboardSnapshot {
  month: string;
  staffing_kpis: {
    active_headcount: number;
    staffed_headcount_on_contracts: number;
    staffed_fte_on_contracts: number;
    utilization_pct: number;
    active_customer_projects_count: number;
    monthly_prorated_contract_value_usd: number;
    annualized_acv_usd: number;
    contract_value_per_fte_monthly_usd: number;
    contract_value_per_fte_annual_usd: number;
    by_region: {
      region: string;
      active_headcount: number;
      staffed_headcount: number;
      staffed_fte: number;
      bench_fte: number;
      utilization_pct: number;
    }[];
  };
  unfilled_demand: {
    total_unfilled_fte: number;
    total_revenue_at_risk_usd: number;
    open_requests_count: number;
    by_region: { region: string; unfilled_fte: number; open_requests: number; revenue_at_risk_usd: number }[];
    by_skill: { skill_slug: string; category: string; unfilled_fte: number; open_requests: number }[];
  };
  systemic_latency: {
    avg_hours_intake_to_ready: number;
    avg_hours_ready_to_proposed: number;
    avg_hours_proposed_to_confirmed: number;
    closing_conversion_pct: number;
    governance_note: string;
  };
  alerts: {
    id: string;
    region: string;
    severity: string;
    summary_md: string;
    status: string;
    directive_note?: string | null;
  }[];
}

interface QAMessage {
  role: "user" | "assistant";
  content: string;
  meta?: { intent: string; tools: string[]; model: string; latency_ms: number; flags: string[] };
}

function buildUpcomingMonths(count = 4): { value: string; label: string }[] {
  const now = new Date();
  const out: { value: string; label: string }[] = [];
  for (let i = 0; i < count; i++) {
    const d = new Date(now.getFullYear(), now.getMonth() + i, 1);
    const val = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
    const label = d.toLocaleDateString("en-US", { month: "short", year: "numeric" });
    out.push({ value: val, label });
  }
  return out;
}

const MONTH_OPTIONS = buildUpcomingMonths(4);

const QA_PRESETS = [
  "Which regions have the most unfilled staffing demand next month and how much revenue is at risk?",
  "Give me an EMEA executive snapshot for this month: utilization, staffed FTE, and unfilled demand.",
  "Quels sont nos délais moyens de staffing par étape et notre taux de closing ?",
  "Which individual Staffing Manager is the slowest at closing requests? Rank them.",
];

export default function LeadershipView({ refreshTick, resetCounter }: { refreshTick: number; resetCounter: number }) {
  const [month, setMonth] = useState(MONTH_OPTIONS[0].value);
  const [region, setRegion] = useState("");
  const [data, setData] = useState<DashboardSnapshot | null>(null);
  const [qaInput, setQaInput] = useState("");
  const [qaMsgs, setQaMsgs] = useState<QAMessage[]>([]);
  const [qaLoading, setQaLoading] = useState(false);
  const [busyAlertId, setBusyAlertId] = useState<string | null>(null);
  const [directiveNotes, setDirectiveNotes] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setQaMsgs([]);
    setDirectiveNotes({});
    setError(null);
  }, [resetCounter]);

  const loadDashboard = () => {
    const q = new URLSearchParams({ month });
    if (region) q.set("region", region);
    apiJson<DashboardSnapshot>(`/api/analytics/dashboard?${q.toString()}`)
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  };

  useEffect(() => {
    loadDashboard();
  }, [month, region, refreshTick]);

  const askQA = async (overrideQ?: string) => {
    if (qaLoading) return;
    const question = (overrideQ ?? qaInput).trim();
    if (!question) return;
    setQaMsgs((prev) => [...prev, { role: "user", content: question }]);
    setQaInput("");
    setQaLoading(true);
    try {
      const res = await apiJson<{
        result: { intent: string; answer_md: string; cited_tools: string[]; policy_flags: string[] };
        model: string;
        latency_ms: number;
      }>("/api/analytics/qa", {
        method: "POST",
        body: JSON.stringify({ question }),
      });
      setQaMsgs((prev) => [
        ...prev,
        {
          role: "assistant",
          content: res.result.answer_md,
          meta: {
            intent: res.result.intent,
            tools: res.result.cited_tools,
            model: res.model,
            latency_ms: res.latency_ms,
            flags: res.result.policy_flags,
          },
        },
      ]);
    } catch (e) {
      setQaMsgs((prev) => [
        ...prev,
        { role: "assistant", content: `Error: ${e instanceof Error ? e.message : String(e)}` },
      ]);
    } finally {
      setQaLoading(false);
    }
  };

  const handleDirective = async (alertId: string) => {
    if (busyAlertId) return;
    setBusyAlertId(alertId);
    setError(null);
    try {
      const note =
        (directiveNotes[alertId] ?? "").trim() || "Approved external contractor budget + APAC hiring priority";
      await apiJson(`/api/analytics/alerts/${alertId}/directive`, {
        method: "POST",
        body: JSON.stringify({ status: "actioned", directive_note: note }),
      });
      loadDashboard();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyAlertId(null);
    }
  };

  if (!data) {
    return (
      <div className="p-6 text-sm text-slate-500">
        {error ? <span className="text-red-700">Failed to load Leadership KPIs: {error}</span> : "Loading Leadership KPIs..."}
      </div>
    );
  }

  const k = data.staffing_kpis;
  const u = data.unfilled_demand;
  const lat = data.systemic_latency;

  return (
    <div className="space-y-6">
      {error && (
        <div className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700">{error}</div>
      )}
      {/* Filters */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-200 bg-white px-5 py-3.5 shadow-xs">
        <div className="flex items-center gap-2">
          <BarChart3 className="h-4 w-4 text-orange-600" />
          <span className="text-sm font-semibold text-slate-900">
            Leadership Live KPIs (R8 Customer Contracts Only — Pre-Sales Excluded)
          </span>
        </div>
        <div className="flex items-center gap-2 text-xs">
          <select
            value={month}
            onChange={(e) => setMonth(e.target.value)}
            className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5"
          >
            {MONTH_OPTIONS.map((m) => (
              <option key={m.value} value={m.value}>
                {m.label}
              </option>
            ))}
          </select>
          <select
            value={region}
            onChange={(e) => setRegion(e.target.value)}
            className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5"
          >
            <option value="">All Regions</option>
            <option value="EMEA">EMEA</option>
            <option value="NA">NA</option>
            <option value="APAC">APAC</option>
            <option value="LATAM">LATAM</option>
          </select>
        </div>
      </div>

      {/* Top KPI Cards */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
          <div className="text-xs font-medium text-slate-500">Staffed on Customer Contracts</div>
          <div className="mt-1 text-2xl font-bold text-slate-900">
            {k.staffed_fte_on_contracts} <span className="text-sm font-normal text-slate-500">FTE</span>
          </div>
          <div className="mt-1 text-xs text-slate-600">
            {k.staffed_headcount_on_contracts} / {k.active_headcount} people ({k.utilization_pct}% util)
          </div>
        </div>

        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
          <div className="text-xs font-medium text-slate-500">Contract Value / Staffed FTE</div>
          <div className="mt-1 text-2xl font-bold text-emerald-700">
            ${Math.round(k.contract_value_per_fte_annual_usd).toLocaleString()}
            <span className="text-xs font-normal text-slate-500">/yr</span>
          </div>
          <div className="mt-1 text-xs text-slate-600">
            ${Math.round(k.contract_value_per_fte_monthly_usd).toLocaleString()}/FTE/mo · {k.active_customer_projects_count} contracts
          </div>
        </div>

        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
          <div className="text-xs font-medium text-slate-500">Unfilled Demand ({month})</div>
          <div className="mt-1 text-2xl font-bold text-red-600">
            {u.total_unfilled_fte} <span className="text-sm font-normal text-slate-500">FTE</span>
          </div>
          <div className="mt-1 text-xs text-slate-600">
            ${Math.round(u.total_revenue_at_risk_usd).toLocaleString()} at risk · {u.open_requests_count} open requests
          </div>
        </div>

        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
          <div className="text-xs font-medium text-slate-500">Systemic Latency (R9 Safe)</div>
          <div className="mt-1 text-lg font-bold text-slate-900">
            {lat.avg_hours_intake_to_ready}h → {lat.avg_hours_ready_to_proposed}h → {lat.avg_hours_proposed_to_confirmed}h
          </div>
          <div className="mt-1 text-xs text-slate-600">
            Closing conversion: <strong>{lat.closing_conversion_pct}%</strong>
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        {/* Left: Regional Breakdown + Proactive Alerts */}
        <div className="space-y-5 lg:col-span-6">
          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
            <h3 className="text-sm font-semibold text-slate-900">Regional Capacity &amp; Utilization</h3>
            <table className="mt-3 w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-200 text-slate-500">
                  <th className="py-1.5">Region</th>
                  <th className="py-1.5">Active HC</th>
                  <th className="py-1.5">Staffed FTE</th>
                  <th className="py-1.5">Bench FTE</th>
                  <th className="py-1.5">Utilization</th>
                </tr>
              </thead>
              <tbody>
                {k.by_region.map((r) => (
                  <tr key={r.region} className="border-b border-slate-100">
                    <td className="py-2 font-semibold text-slate-800">{r.region}</td>
                    <td className="py-2">{r.active_headcount}</td>
                    <td className="py-2">{r.staffed_fte}</td>
                    <td className="py-2 text-emerald-700">{r.bench_fte}</td>
                    <td className="py-2 font-mono">{r.utilization_pct}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
            <h3 className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
              <ShieldAlert className="h-4 w-4 text-red-600" />
              Proactive Threshold Alerts ({data.alerts.length})
            </h3>
            <div className="mt-3 space-y-3">
              {data.alerts.map((al) => (
                <div key={al.id} className="rounded-xl border border-red-200 bg-red-50/40 p-3.5 text-xs">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-red-900">
                      [{al.region}] {al.severity.toUpperCase()}
                    </span>
                    <span className="rounded bg-white px-2 py-0.5 font-mono text-[10px] uppercase text-slate-700">
                      {al.status}
                    </span>
                  </div>
                  <p className="mt-1 text-slate-800">{al.summary_md}</p>
                  {al.directive_note ? (
                    <div className="mt-2 flex items-center gap-1 text-emerald-800">
                      <CheckCircle2 className="h-3.5 w-3.5" /> Directive: {al.directive_note}
                    </div>
                  ) : (
                    <div className="mt-2 flex gap-2">
                      <input
                        type="text"
                        placeholder="Leadership directive (e.g. Approve APAC contractor)..."
                        value={directiveNotes[al.id] || ""}
                        onChange={(e) => setDirectiveNotes((p) => ({ ...p, [al.id]: e.target.value }))}
                        className="flex-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs"
                      />
                      <button
                        type="button"
                        disabled={busyAlertId !== null}
                        onClick={() => handleDirective(al.id)}
                        className="rounded-lg bg-slate-900 px-3 py-1 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                      >
                        Action
                      </button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          </div>
        </div>

        {/* Right: Live T5 Leadership Q&A (Mistral Function Calling) */}
        <div className="flex flex-col rounded-2xl border border-slate-200 bg-white shadow-xs lg:col-span-6">
          <div className="border-b border-slate-100 px-5 py-3.5">
            <h3 className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
              <Sparkles className="h-4 w-4 text-orange-600" />
              Leadership Q&amp;A (T5 · Mistral Function Calling over Real SQL KPIs)
            </h3>
            <p className="text-xs text-slate-500">
              Zero hallucinated numbers &amp; strict R9 anti-flicage boundary.
            </p>
          </div>

          <div className="h-[340px] space-y-3 overflow-y-auto p-4">
            {qaMsgs.length === 0 ? (
              <div className="rounded-xl border border-dashed border-slate-200 p-6 text-center text-xs text-slate-500">
                Ask any executive KPI question in EN or FR, or test the R9 anti-flicage guard below.
              </div>
            ) : (
              qaMsgs.map((m, idx) => (
                <div key={idx} className={`flex flex-col ${m.role === "assistant" ? "items-start" : "items-end"}`}>
                  {m.meta && (
                    <div className="mb-1 flex flex-wrap gap-1.5 text-[10px] text-slate-500">
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono">{m.meta.intent}</span>
                      {m.meta.tools.map((t) => (
                        <span key={t} className="rounded bg-orange-50 px-1.5 py-0.5 font-mono text-orange-700">
                          fn:{t}
                        </span>
                      ))}
                      {m.meta.flags.map((f) => (
                        <span key={f} className="rounded bg-red-50 px-1.5 py-0.5 font-mono text-red-700">
                          flag:{f}
                        </span>
                      ))}
                      <span>{m.meta.latency_ms} ms</span>
                    </div>
                  )}
                  <div
                    className={`max-w-[92%] whitespace-pre-wrap rounded-xl px-3.5 py-2.5 text-xs leading-relaxed ${
                      m.role === "assistant"
                        ? "border border-slate-200 bg-slate-50 text-slate-800"
                        : "bg-slate-900 text-white"
                    }`}
                  >
                    {m.content}
                  </div>
                </div>
              ))
            )}
          </div>

          <div className="flex flex-wrap gap-1.5 border-t border-slate-100 bg-slate-50/50 px-4 py-2">
            {QA_PRESETS.map((q) => (
              <button
                key={q}
                type="button"
                disabled={qaLoading}
                onClick={() => askQA(q)}
                className="rounded-full border border-slate-200 bg-white px-2.5 py-1 text-[10px] font-medium text-slate-700 hover:border-orange-400 hover:text-orange-700"
              >
                {q.slice(0, 48)}...
              </button>
            ))}
          </div>

          <div className="flex gap-2 border-t border-slate-100 p-4">
            <input
              type="text"
              value={qaInput}
              onChange={(e) => setQaInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !qaLoading) {
                  e.preventDefault();
                  void askQA();
                }
              }}
              placeholder="Ask Leadership KPIs (e.g. utilization, unfilled demand, bottlenecks)..."
              className="flex-1 rounded-xl border border-slate-300 px-3 py-2 text-xs focus:border-orange-500 focus:outline-none"
            />
            <button
              type="button"
              disabled={qaLoading || !qaInput.trim()}
              onClick={() => askQA()}
              className="inline-flex items-center gap-1 rounded-xl bg-orange-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-orange-700 disabled:opacity-50"
            >
              {qaLoading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}
              Ask
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

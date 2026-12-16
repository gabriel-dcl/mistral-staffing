import { useEffect, useState } from "react";
import { Loader2, Send, ShieldCheck } from "lucide-react";
import { api } from "../../api/client";
import type { LeadershipDashboardData, LeadershipQAResponse } from "../../types";
import { StatusPill } from "../ui/StatusPill";

interface LeadershipStudioProps {
  activePage: string;
  refreshTick: number;
  onRefreshAll: () => void;
  onToast: (text: string, kind?: "ok" | "error") => void;
}

const QA_PRESETS = [
  "Quelle région a le plus de demande non pourvue le mois prochain ?",
  "Quel est notre Contract Value par FTE (ACV) et taux d'utilisation en EMEA ?",
  "Classe les Staffing Managers du plus rapide au plus lent",
];

function offsetMonthIso(deltaMonths: number): string {
  const d = new Date();
  const target = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + deltaMonths, 1));
  return target.toISOString().slice(0, 7);
}

function fmtUsd(val: number): string {
  if (val >= 1_000_000) return `$${(val / 1_000_000).toFixed(2)}M`;
  if (val >= 1_000) return `$${Math.round(val / 1_000)}k`;
  return `$${Math.round(val)}`;
}

export function LeadershipStudio({
  activePage,
  refreshTick,
  onRefreshAll,
  onToast,
}: LeadershipStudioProps) {
  const currentMonth = offsetMonthIso(0);
  const nextMonth = offsetMonthIso(1);
  // Default to next month (M+1) so upcoming unfilled demand (e.g. NipponRetail $480k) aligns with open alerts!
  const [month, setMonth] = useState(() => offsetMonthIso(1));
  const [region, setRegion] = useState("ALL");
  const [dash, setDash] = useState<LeadershipDashboardData | null>(null);
  const [loading, setLoading] = useState(true);

  // Alert directives
  const [directiveNotes, setDirectiveNotes] = useState<Record<string, string>>({});
  const [busyAlertId, setBusyAlertId] = useState<string | null>(null);

  // T5 Q&A
  const [question, setQuestion] = useState("");
  const [asking, setAsking] = useState(false);
  const [qaHistory, setQaHistory] = useState<{ q: string; res: LeadershipQAResponse }[]>([]);

  useEffect(() => {
    setLoading(true);
    api
      .getDashboard(month, region)
      .then(setDash)
      .catch((err) => onToast(err instanceof Error ? err.message : "Erreur dashboard", "error"))
      .finally(() => setLoading(false));
  }, [month, region, refreshTick, onToast]);

  const handleActionAlert = async (alertId: string) => {
    const note = directiveNotes[alertId]?.trim() || "Directive Leadership : ouvrir recrutement / partenaire externe";
    setBusyAlertId(alertId);
    try {
      await api.actionAlertDirective(alertId, note, "actioned");
      onToast("Directive Leadership enregistrée !");
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur directive", "error");
    } finally {
      setBusyAlertId(null);
    }
  };

  const handleAsk = async (preset?: string) => {
    const q = (preset ?? question).trim();
    if (!q || asking) return;
    setAsking(true);
    setQuestion("");
    try {
      const res = await api.askLeadershipQA(q);
      setQaHistory((prev) => [...prev, { q, res }]);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur du copilote analytique", "error");
    } finally {
      setAsking(false);
    }
  };

  if (activePage === "qa") {
    return (
      <div className="max-w-4xl space-y-4">
        <div className="rounded-2xl border border-[#E6E2D8] bg-white p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="font-display text-[15.5px] font-bold text-[#141413]">
                Copilote Analytique Leadership
              </h3>
              <p className="text-[12px] text-[#6C6962]">
                Interrogation sécurisée de nos indicateurs SQL déterministes · refus automatique du
                suivi individuel.
              </p>
            </div>
            <span className="inline-flex items-center gap-1 rounded-full bg-[#ECFDF5] px-2.5 py-1 text-[11px] font-semibold text-[#047857]">
              <ShieldCheck className="h-3.5 w-3.5" />
              Anti-flicage actif
            </span>
          </div>

          <div className="mt-3 flex flex-wrap gap-1.5">
            {QA_PRESETS.map((p, idx) => (
              <button
                key={idx}
                type="button"
                disabled={asking}
                onClick={() => handleAsk(p)}
                className={`rounded-full border px-3 py-1 text-[11.5px] font-medium transition ${
                  idx === 2
                    ? "border-rose-200 bg-[#FFF1F2] text-[#BE123C] hover:bg-[#FFE4E6]"
                    : "border-[#E6E2D8] bg-[#FAF9F5] text-[#383733] hover:border-[#FA500F]"
                }`}
              >
                {idx === 2 ? "🛡 Garde-fou : " : "✦ "}
                {p}
              </button>
            ))}
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              handleAsk();
            }}
            className="mt-4 flex gap-2"
          >
            <input
              value={question}
              disabled={asking}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="Poser une question exécutive sur les KPIs, pénuries ou latence systémique..."
              className="flex-1 rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] px-3.5 py-2 text-[13px] outline-none focus:border-[#FA500F] focus:bg-white"
            />
            <button
              type="submit"
              disabled={asking || !question.trim()}
              className="inline-flex items-center gap-1.5 rounded-xl bg-[#141413] px-4 py-2 text-[12.5px] font-semibold text-white transition hover:bg-[#FA500F] disabled:opacity-50"
            >
              {asking ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
              Interroger le Copilote
            </button>
          </form>
        </div>

        <div className="space-y-3">
          {qaHistory.map((item, idx) => {
            const isRefusal =
              item.res.result.intent === "anti_flicage_refusal" ||
              item.res.result.policy_flags.includes("anti_flicage_r9");
            return (
              <article
                key={idx}
                className={`rounded-2xl border p-5 ${
                  isRefusal ? "border-rose-300 bg-[#FFF5F6]" : "border-[#E6E2D8] bg-white"
                }`}
              >
                <div className="text-[12.5px] font-bold text-[#141413]">Q : {item.q}</div>
                <div className="font-mono-num mt-1.5 flex flex-wrap items-center gap-2 text-[10.5px] text-[#6C6962]">
                  <span
                    className={`rounded-full px-2 py-0.5 font-semibold ${
                      isRefusal ? "bg-[#FFF1F2] text-[#BE123C]" : "bg-[#F3F1EA] text-[#383733]"
                    }`}
                  >
                    {item.res.result.intent}
                  </span>
                  {item.res.result.policy_flags.map((f) => (
                    <span
                      key={f}
                      className="rounded-full bg-[#FFE4E6] px-2 py-0.5 font-semibold text-[#9F1239]"
                    >
                      policy:{f}
                    </span>
                  ))}
                  {item.res.result.cited_tools.map((t) => (
                    <span key={t} className="rounded bg-[#FAF9F5] px-1.5 py-0.5 border border-[#E6E2D8]">
                      {t}()
                    </span>
                  ))}
                  <span>{Math.round(item.res.latency_ms)} ms</span>
                </div>
                <div className="mt-3 whitespace-pre-wrap text-[13.5px] leading-relaxed text-[#383733]">
                  {item.res.result.answer_md}
                </div>
              </article>
            );
          })}
        </div>
      </div>
    );
  }

  if (loading && !dash) {
    return (
      <div className="flex items-center gap-2 rounded-2xl border border-[#E6E2D8] bg-white p-6 text-[13px] text-[#6C6962]">
        <Loader2 className="h-4 w-4 animate-spin text-[#FA500F]" />
        Chargement des indicateurs capacitaires...
      </div>
    );
  }
  if (!dash) return null;

  if (activePage === "alerts") {
    return (
      <div className="max-w-4xl space-y-3">
        {dash.alerts.length === 0 ? (
          <div className="rounded-2xl border border-[#E6E2D8] bg-white p-8 text-center text-[13px] text-[#6C6962]">
            Aucune alerte pénurie ouverte.
          </div>
        ) : (
          dash.alerts.map((al) => {
            let snap: Record<string, unknown> = {};
            if (al.metrics_snapshot_json) {
              try {
                snap = JSON.parse(al.metrics_snapshot_json) as Record<string, unknown>;
              } catch {
                snap = {};
              }
            }
            const summaryText = al.summary_md || al.summary || "Alerte pénurie détectée.";
            const skillBadge =
              al.skill_slug || (typeof snap.skill === "string" ? snap.skill : null);
            const revAtRisk =
              al.revenue_at_risk_usd ??
              (typeof snap.revenue_at_risk_usd === "number"
                ? snap.revenue_at_risk_usd
                : typeof snap.contract_value_usd === "number"
                  ? snap.contract_value_usd
                  : null);
            return (
              <article
                key={al.id}
                className={`rounded-2xl border p-5 ${
                  al.status === "open"
                    ? "border-rose-200 bg-[#FFF5F6]"
                    : "border-[#E6E2D8] bg-white"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <StatusPill status={al.status} />
                    {al.region && (
                      <span className="font-mono-num rounded bg-white px-2 py-0.5 text-[11px] font-semibold text-[#383733] border border-[#E6E2D8]">
                        {al.region}
                      </span>
                    )}
                    {skillBadge && (
                      <span className="font-mono-num rounded bg-white px-2 py-0.5 text-[11px] text-[#6C6962] border border-[#E6E2D8]">
                        {skillBadge}
                      </span>
                    )}
                  </div>
                  {revAtRisk != null && revAtRisk > 0 && (
                    <span className="font-mono-num text-[12.5px] font-bold text-[#BE123C]">
                      {fmtUsd(revAtRisk)} à risque
                    </span>
                  )}
                </div>

                <p className="mt-2.5 text-[13.5px] font-medium text-[#141413]">{summaryText}</p>

                {al.directive_note && (
                  <div className="mt-2 rounded-lg bg-[#ECFDF5] px-3 py-2 text-[12px] text-[#047857]">
                    <strong>Directive :</strong> {al.directive_note}
                  </div>
                )}

                {al.status !== "actioned" && (
                  <div className="mt-3 flex flex-wrap gap-2">
                    <input
                      value={directiveNotes[al.id] || ""}
                      onChange={(e) =>
                        setDirectiveNotes((prev) => ({ ...prev, [al.id]: e.target.value }))
                      }
                      placeholder="Saisir directive (ex: Ouvrir recrutement externe / partenaire Tokyo)..."
                      className="flex-1 rounded-lg border border-[#E6E2D8] bg-white px-3 py-1.5 text-[12.5px] outline-none focus:border-[#FA500F]"
                    />
                    <button
                      type="button"
                      disabled={busyAlertId === al.id}
                      onClick={() => handleActionAlert(al.id)}
                      className="rounded-xl bg-[#FA500F] px-3.5 py-1.5 text-[12px] font-semibold text-white hover:bg-[#D93F06] disabled:opacity-50"
                    >
                      Actionner →
                    </button>
                  </div>
                )}
              </article>
            );
          })
        )}
      </div>
    );
  }

  // Default page: KPIs R8
  const kpi = dash.staffing_kpis;
  const unf = dash.unfilled_demand;
  const lat = dash.systemic_latency;

  return (
    <div className="space-y-5">
      {/* Month & Region Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-xl border border-[#E6E2D8] bg-[#F3F1EA] p-0.5">
            {[
              { label: "Ce mois", val: currentMonth },
              { label: "Mois prochain", val: nextMonth },
            ].map((opt) => (
              <button
                key={opt.val}
                type="button"
                onClick={() => setMonth(opt.val)}
                className={`rounded-lg px-2.5 py-1 text-[11.5px] font-semibold ${
                  month === opt.val ? "bg-white text-[#141413] shadow-xs" : "text-[#6C6962]"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
          <input
            type="month"
            value={month}
            onChange={(e) => setMonth(e.target.value)}
            className="font-mono-num rounded-xl border border-[#E6E2D8] bg-white px-3 py-1.5 text-[12.5px] font-semibold outline-none focus:border-[#FA500F]"
          />
          <div className="inline-flex rounded-xl border border-[#E6E2D8] bg-[#F3F1EA] p-0.5">
            {["ALL", "EMEA", "NA", "APAC", "LATAM"].map((rg) => (
              <button
                key={rg}
                type="button"
                onClick={() => setRegion(rg)}
                className={`rounded-lg px-2.5 py-1 text-[11.5px] font-semibold ${
                  region === rg ? "bg-white text-[#141413] shadow-xs" : "text-[#6C6962]"
                }`}
              >
                {rg === "ALL" ? "Global" : rg}
              </button>
            ))}
          </div>
        </div>
        <span className="text-[11.5px] text-[#6C6962]">{lat.governance_note}</span>
      </div>

      {/* 4 KPI Cards */}
      <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 xl:grid-cols-4">
        <div className="rounded-2xl border border-[#E6E2D8] bg-white p-4">
          <div className="text-[12px] text-[#6C6962]">Staffés sur Contrats Clients</div>
          <div className="mt-1 flex items-baseline gap-2">
            <span className="font-display font-mono-num text-[28px] font-bold text-[#141413]">
              {kpi.staffed_headcount_on_contracts}
            </span>
            <span className="text-[13px] font-semibold text-[#6C6962]">pers.</span>
            <span className="font-mono-num ml-auto rounded-lg bg-[#F3F1EA] px-2 py-0.5 text-[12px] font-semibold text-[#383733]">
              {kpi.staffed_fte_on_contracts} FTE
            </span>
          </div>
          <div className="mt-1 text-[11.5px] font-medium text-[#059669]">
            {kpi.utilization_pct}% utilisation ({kpi.active_headcount} actifs · hors pré-sales)
          </div>
        </div>

        <div className="rounded-2xl border border-[#E6E2D8] bg-white p-4">
          <div className="text-[12px] text-[#6C6962]">Contract Value / FTE (ACV)</div>
          <div className="font-display font-mono-num mt-1 text-[28px] font-bold text-[#141413]">
            {fmtUsd(kpi.contract_value_per_fte_annual_usd)}
          </div>
          <div className="mt-0.5 text-[11.5px] text-[#6C6962]">
            {fmtUsd(kpi.contract_value_per_fte_monthly_usd)}/mois · {kpi.active_customer_projects_count} projets clients
          </div>
        </div>

        <div className="rounded-2xl border border-[#E6E2D8] bg-white p-4">
          <div className="text-[12px] text-[#6C6962]">Demande Non Pourvue ({kpi.month})</div>
          <div className="font-display font-mono-num mt-1 text-[28px] font-bold text-[#E11D48]">
            {unf.total_unfilled_fte} FTE
          </div>
          <div className="mt-0.5 text-[11.5px] font-medium text-[#BE123C]">
            {fmtUsd(unf.total_revenue_at_risk_usd)} à risque ({unf.open_requests_count} demandes · proratisé)
          </div>
        </div>

        <div className="rounded-2xl border border-[#E6E2D8] bg-white p-4">
          <div className="text-[12px] text-[#6C6962]">Latence Systémique Moy.</div>
          <div className="font-display font-mono-num mt-1 text-[28px] font-bold text-[#141413]">
            {lat.avg_hours_ready_to_proposed}h
          </div>
          <div className="mt-0.5 text-[11.5px] text-[#6C6962]">
            Ready → Proposé · Closing {lat.closing_conversion_pct}%
          </div>
        </div>
      </div>

      {/* Regional Utilization + Ranked Unfilled Demand by Region (P0.4) */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <section className="rounded-2xl border border-[#E6E2D8] bg-white p-5">
          <h3 className="font-display text-[14.5px] font-bold text-[#141413]">
            Utilisation Contrats par Région ({kpi.month})
          </h3>
          <div className="mt-4 space-y-3.5">
            {kpi.by_region.map((r) => (
              <div key={r.region}>
                <div className="mb-1 flex items-center justify-between text-[12.5px]">
                  <span className="font-medium text-[#141413]">
                    {r.region}{" "}
                    <span className="text-[#6C6962]">
                      ({r.staffed_headcount} pers. · {r.staffed_fte} / {r.active_headcount} FTE)
                    </span>
                  </span>
                  <strong className="font-mono-num text-[#141413]">{r.utilization_pct}%</strong>
                </div>
                <div className="h-2 overflow-hidden rounded-full bg-[#EFECE4]">
                  <div
                    className="h-full rounded-full bg-[#FA500F]"
                    style={{ width: `${Math.min(100, r.utilization_pct)}%` }}
                  />
                </div>
              </div>
            ))}
          </div>
        </section>

        <section className="rounded-2xl border border-[#E6E2D8] bg-white p-5">
          <div className="flex items-center justify-between gap-2">
            <h3 className="font-display text-[14.5px] font-bold text-[#141413]">
              Classement Régions — Demande Non Pourvue ({kpi.month})
            </h3>
            {month === nextMonth && (
              <span className="rounded-full bg-[#FFF1EB] px-2.5 py-0.5 text-[10.5px] font-semibold text-[#C23B07]">
                Mois prochain
              </span>
            )}
          </div>
          {unf.by_region.length === 0 ? (
            <p className="mt-3 text-[13px] text-[#6C6962]">
              Aucune région en tension sur cette période.
            </p>
          ) : (
            <div className="mt-3 space-y-2.5">
              {unf.by_region.map((rg, idx) => {
                const maxFte = Math.max(0.1, unf.by_region[0]?.unfilled_fte || 1);
                const pct = Math.min(100, Math.round((rg.unfilled_fte / maxFte) * 100));
                return (
                  <div
                    key={rg.region}
                    className="rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] p-3"
                  >
                    <div className="flex items-center justify-between gap-2 text-[12.5px]">
                      <div className="flex items-center gap-2">
                        <span className="font-mono-num inline-flex h-5 w-5 items-center justify-center rounded-full bg-[#FFF1F2] text-[11px] font-bold text-[#BE123C]">
                          #{idx + 1}
                        </span>
                        <strong className="text-[#141413]">{rg.region}</strong>
                        <span className="text-[11.5px] text-[#6C6962]">
                          ({rg.open_requests} demande{rg.open_requests > 1 ? "s" : ""})
                        </span>
                      </div>
                      <div className="flex items-center gap-2.5">
                        {rg.revenue_at_risk_usd > 0 && (
                          <span className="font-mono-num text-[11.5px] font-semibold text-[#6C6962]">
                            {fmtUsd(rg.revenue_at_risk_usd)} à risque
                          </span>
                        )}
                        <span className="font-mono-num font-bold text-[#BE123C]">
                          {rg.unfilled_fte} FTE
                        </span>
                      </div>
                    </div>
                    <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-[#EFECE4]">
                      <div
                        className="h-full rounded-full bg-[#E11D48]"
                        style={{ width: `${pct}%` }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      </div>

      {/* Unfilled by skill + Open requests at risk */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <section className="rounded-2xl border border-[#E6E2D8] bg-white p-5">
          <h3 className="font-display text-[14.5px] font-bold text-[#141413]">
            Pénuries par Compétence (Top Unfilled)
          </h3>
          {unf.by_skill.length === 0 ? (
            <p className="mt-3 text-[13px] text-[#6C6962]">Aucune pénurie ouverte sur ce filtre.</p>
          ) : (
            <div className="mt-3 space-y-2">
              {unf.by_skill.slice(0, 6).map((s) => (
                <div
                  key={s.skill_slug}
                  className="flex items-center justify-between rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] px-3 py-2 text-[12.5px]"
                >
                  <div>
                    <code className="font-mono-num font-semibold text-[#141413]">{s.skill_slug}</code>
                    <span className="ml-2 text-[11.5px] text-[#6C6962]">{s.category}</span>
                  </div>
                  <span className="font-mono-num font-bold text-[#BE123C]">
                    {s.unfilled_fte} FTE ({s.open_requests})
                  </span>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="rounded-2xl border border-[#E6E2D8] bg-white p-5">
          <h3 className="font-display text-[14.5px] font-bold text-[#141413]">
            Demandes Contrats Ouvertes ({unf.open_requests.length})
          </h3>
          {unf.open_requests.length === 0 ? (
            <p className="mt-3 text-[13px] text-[#6C6962]">Aucune demande ouverte sur ce filtre.</p>
          ) : (
            <div className="mt-3 space-y-2">
              {unf.open_requests.slice(0, 6).map((oq) => (
                <div
                  key={oq.request_id}
                  className="flex items-center justify-between gap-2 rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] px-3 py-2 text-[12.5px]"
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <strong className="truncate text-[#141413]">{oq.customer_name}</strong>
                      <span className="font-mono-num rounded bg-white px-1.5 py-0.5 text-[10.5px] font-semibold text-[#383733] border border-[#E6E2D8]">
                        {oq.region}
                      </span>
                      <StatusPill status={oq.status} />
                    </div>
                    <div className="font-mono-num mt-0.5 text-[11px] text-[#6C6962]">
                      {oq.start_date || "?"} → {oq.end_date || "?"}
                      {oq.contract_value_usd > 0 ? ` · ${fmtUsd(oq.contract_value_usd)}` : ""}
                    </div>
                  </div>
                  <span className="font-mono-num shrink-0 font-bold text-[#BE123C]">
                    {oq.open_fte} FTE
                  </span>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

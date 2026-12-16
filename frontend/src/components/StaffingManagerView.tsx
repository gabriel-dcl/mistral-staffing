import { useState } from "react";
import { Search, CheckCircle2, AlertTriangle, Sparkles, ArrowRightLeft, Loader2, ShieldAlert } from "lucide-react";
import { apiJson, CandidateMatchItem, ComputedPlanOption, PlansResponse, ProjectQueueItem, RequestItem } from "../api";

interface Props {
  projects: ProjectQueueItem[];
  onRefresh: () => void;
}

const STATUS_BADGE: Record<string, string> = {
  needs_info: "bg-amber-100 text-amber-800",
  ready: "bg-blue-100 text-blue-800",
  proposed: "bg-purple-100 text-purple-800",
  partial: "bg-orange-100 text-orange-800",
  confirmed: "bg-emerald-100 text-emerald-800",
  unfilled: "bg-red-100 text-red-800",
  cancelled: "bg-slate-200 text-slate-600",
};

export default function StaffingManagerView({ projects, onRefresh }: Props) {
  const [selectedReq, setSelectedReq] = useState<RequestItem | null>(null);
  const [selectedProj, setSelectedProj] = useState<ProjectQueueItem | null>(null);
  const [plansData, setPlansData] = useState<PlansResponse | null>(null);
  const [loadingPlans, setLoadingPlans] = useState(false);
  const [collisionBanner, setCollisionBanner] = useState<string | null>(null);
  const [changeText, setChangeText] = useState("");
  const [changeDate, setChangeDate] = useState(() => {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  });
  const [changeLoading, setChangeLoading] = useState(false);
  const [changeResult, setChangeResult] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState<string | null>(null);

  const runMatching = async (proj: ProjectQueueItem, req: RequestItem, upgrade = false) => {
    setSelectedProj(proj);
    setSelectedReq(req);
    setLoadingPlans(true);
    setError(null);
    setCollisionBanner(null);
    try {
      const data = await apiJson<PlansResponse>(
        `/api/staffing/requests/${req.id}/plans?upgrade=${upgrade}`
      );
      setPlansData(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoadingPlans(false);
    }
  };

  const handlePropose = async (plan: ComputedPlanOption) => {
    if (!selectedReq) return;
    setError(null);
    setCollisionBanner(null);
    try {
      const res = await apiJson<{ collisions_detected: { person_name: string; other_customer: string; other_contract_value_usd?: number }[] }>(
        `/api/staffing/requests/${selectedReq.id}/propose`,
        {
          method: "POST",
          body: JSON.stringify({ plan, send_to_al: true }),
        }
      );
      if (res.collisions_detected.length > 0) {
        const c = res.collisions_detected[0];
        setCollisionBanner(
          `R5 Soft-Hold Collision detected: ${c.person_name} is also PROPOSED on ${c.other_customer} ($${c.other_contract_value_usd?.toLocaleString() ?? "?"}). Confirming one will cleanly release the competing soft-hold.`
        );
      }
      onRefresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const handleConfirm = async (planId: string) => {
    setError(null);
    try {
      await apiJson(`/api/staffing/plans/${planId}/confirm`, {
        method: "POST",
        body: JSON.stringify({ force_staff_approval: true }),
      });
      onRefresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const handleEscalate = async (reqId: string, reason: string) => {
    setError(null);
    await apiJson(`/api/staffing/requests/${reqId}/escalate-unfilled?reason=${encodeURIComponent(reason)}`, {
      method: "POST",
    });
    onRefresh();
  };

  const handleApplyChange = async (projectId: string) => {
    if (!changeText.trim()) return;
    setChangeLoading(true);
    setError(null);
    setChangeResult(null);
    try {
      const res = await apiJson<Record<string, unknown>>(
        `/api/staffing/projects/${projectId}/apply-change`,
        {
          method: "POST",
          body: JSON.stringify({ message: changeText, reference_date: changeDate }),
        }
      );
      setChangeResult(res);
      setChangeText("");
      onRefresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setChangeLoading(false);
    }
  };

  const handleAssignReplacement = async (reqId: string, personId: string, cutoverDate: string, endDate: string) => {
    setError(null);
    await apiJson("/api/staffing/assign-replacement", {
      method: "POST",
      body: JSON.stringify({
        request_id: reqId,
        slot_index: 2,
        person_id: personId,
        start_date: cutoverDate,
        end_date: endDate,
        allocated_fte: 1.0,
      }),
    });
    setChangeResult(null);
    onRefresh();
  };

  const actionableProjects = projects.filter((p) => !["PRJ-ALPHA", "PRJ-BETA", "PRJ-GAMMA"].includes(p.id));

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
      {/* Left: Queue of Projects & Requests */}
      <div className="space-y-4 lg:col-span-5">
        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
          <h2 className="text-sm font-semibold text-slate-900">
            Staffing Queue ({actionableProjects.length} active engagements)
          </h2>
          <p className="text-xs text-slate-500">
            Select any request to run deterministic 420+ matching &amp; Plans B (R6).
          </p>

          <div className="mt-4 space-y-3">
            {actionableProjects.map((proj) => (
              <div key={proj.id} className="rounded-xl border border-slate-200 bg-slate-50/60 p-3.5">
                <div className="flex items-center justify-between">
                  <div>
                    <div className="text-sm font-semibold text-slate-900">{proj.customer_name}</div>
                    <div className="text-[11px] text-slate-500">
                      {proj.title} {proj.contract_value_usd ? `· $${proj.contract_value_usd.toLocaleString()}` : ""}
                    </div>
                  </div>
                  <span className="rounded bg-white px-2 py-0.5 text-[10px] font-medium text-slate-600 ring-1 ring-slate-200">
                    {proj.commercial_stage}
                  </span>
                </div>

                <div className="mt-2.5 space-y-2">
                  {proj.requests.map((req) => {
                    const activePlan = req.plans.find((pl) => pl.al_approval_status !== "superseded" && pl.al_approval_status !== "rejected");
                    const isSelected = selectedReq?.id === req.id;
                    return (
                      <div
                        key={req.id}
                        className={`rounded-lg border p-2.5 text-xs ${
                          isSelected ? "border-orange-400 bg-orange-50/40" : "border-slate-200 bg-white"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-semibold uppercase text-slate-800">
                            {req.kind} · {req.headcount_needed}x @ {Math.round(req.fte_per_slot * 100)}% FTE
                          </span>
                          <span className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${STATUS_BADGE[req.status] || "bg-slate-100"}`}>
                            {req.status}
                          </span>
                        </div>
                        <div className="mt-1 text-[11px] text-slate-600">
                          {req.workshop_datetime_utc || `${req.start_date || "?"} → ${req.end_date || "?"}`} · {req.region || "?"} {req.work_mode || "?"}
                          {req.city ? ` (${req.city})` : ""}
                        </div>
                        <div className="mt-0.5 text-[11px] text-slate-500">Skills: {req.skills_summary || "—"}</div>

                        {req.missing_blocking_fields.length > 0 && (
                          <div className="mt-1 text-[11px] text-amber-700">
                            Missing (R3): {req.missing_blocking_fields.join(", ")}
                          </div>
                        )}

                        {req.allocations.length > 0 && (
                          <div className="mt-1.5 space-y-0.5 border-t border-slate-100 pt-1.5">
                            {req.allocations.map((a) => (
                              <div key={a.id} className="flex items-center justify-between text-[11px]">
                                <span className="font-medium text-slate-700">
                                  Slot {a.slot_index}: {a.person_name} ({a.start_date}→{a.end_date})
                                </span>
                                <span className="font-mono text-[10px] text-slate-500">
                                  {a.status} / staff:{a.staff_approval_status}
                                </span>
                              </div>
                            ))}
                          </div>
                        )}

                        <div className="mt-2 flex flex-wrap gap-1.5">
                          {req.status !== "needs_info" && req.status !== "cancelled" && (
                            <button
                              type="button"
                              onClick={() => runMatching(proj, req, false)}
                              className="inline-flex items-center gap-1 rounded-md bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-slate-800"
                            >
                              <Search className="h-3 w-3" /> Match 420+ &amp; Plans B
                            </button>
                          )}
                          {req.status === "proposed" && activePlan && (
                            <button
                              type="button"
                              onClick={() => handleConfirm(activePlan.id)}
                              className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-emerald-700"
                            >
                              <CheckCircle2 className="h-3 w-3" /> Confirm ({activePlan.al_approval_status})
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Right: Matching Results, Plans B Cards & T2 Change-of-Plan Bar */}
      <div className="space-y-5 lg:col-span-7">
        {error && (
          <div className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700">{error}</div>
        )}
        {collisionBanner && (
          <div className="flex items-start gap-2 rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-xs text-amber-900">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
            <span>{collisionBanner}</span>
          </div>
        )}

        {/* Matching & Plans B Workspace */}
        <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
          <div className="flex items-center justify-between">
            <div>
              <h3 className="text-sm font-semibold text-slate-900">
                {selectedReq
                  ? `${selectedProj?.customer_name} — Deterministic Matching & Plans B (R6)`
                  : "420+ Matcher & Deterministic Plans B"}
              </h3>
              <p className="text-xs text-slate-500">
                100% SQL + FTS5 + exact calendar capacity (`1.0 - PTO - CONFIRMED`). Zero overbooking.
              </p>
            </div>
            {loadingPlans && <Loader2 className="h-4 w-4 animate-spin text-orange-600" />}
          </div>

          {!plansData ? (
            <p className="mt-4 text-xs text-slate-500">
              Click <strong>Match 420+ &amp; Plans B</strong> on any READY or CONFIRMED request on the left.
            </p>
          ) : plansData.is_unfilled ? (
            <div className="mt-4 rounded-xl border border-red-200 bg-red-50 p-4">
              <div className="flex items-center gap-2 text-sm font-semibold text-red-800">
                <ShieldAlert className="h-4 w-4" /> 0% Viable Internal Coverage (UNFILLED)
              </div>
              <p className="mt-1 text-xs text-red-700">{plansData.unfilled_reason}</p>
              <button
                type="button"
                onClick={() => handleEscalate(plansData.request_id, plansData.unfilled_reason || "0 viable")}
                className="mt-3 rounded-lg bg-red-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-red-700"
              >
                Escalate to Leadership Alert (R9)
              </button>
            </div>
          ) : (
            <div className="mt-4 space-y-4">
              {/* Feasible Plan Cards */}
              <div className="space-y-3">
                {plansData.plans.map((pl) => (
                  <div key={pl.plan_id} className="rounded-xl border border-slate-200 bg-slate-50/50 p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <span className="mr-2 rounded bg-orange-100 px-2 py-0.5 font-mono text-[10px] font-semibold uppercase text-orange-800">
                          {pl.strategy}
                        </span>
                        <span className="text-sm font-semibold text-slate-900">{pl.title}</span>
                      </div>
                      <span className="text-xs font-bold text-emerald-700">Fit {pl.fit_score}/100</span>
                    </div>
                    <p className="mt-1 text-xs text-slate-600">{pl.rationale_md}</p>

                    <div className="mt-2 grid grid-cols-1 gap-1.5 sm:grid-cols-2">
                      {pl.slots.map((s, idx) => (
                        <div key={idx} className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-[11px]">
                          <div className="font-semibold text-slate-800">
                            Slot {s.slot_index}: {s.person_name} <span className="font-normal text-slate-500">({s.city})</span>
                          </div>
                          <div className="text-slate-600">
                            {s.start_date} → {s.end_date} · {Math.round(s.allocated_fte * 100)}% FTE · {s.role_in_slot}
                          </div>
                        </div>
                      ))}
                    </div>

                    {pl.warnings.length > 0 && (
                      <div className="mt-2 text-[11px] text-amber-700">⚠ {pl.warnings.join(" · ")}</div>
                    )}

                    <div className="mt-3 flex items-center justify-between">
                      <div className="flex flex-wrap gap-1.5 text-[10px]">
                        {pl.pros.map((p, i) => (
                          <span key={i} className="rounded bg-emerald-50 px-2 py-0.5 text-emerald-800">
                            + {p}
                          </span>
                        ))}
                        {pl.cons.map((c, i) => (
                          <span key={i} className="rounded bg-amber-50 px-2 py-0.5 text-amber-800">
                            - {c}
                          </span>
                        ))}
                      </div>
                      <button
                        type="button"
                        onClick={() => handlePropose(pl)}
                        className="shrink-0 rounded-lg bg-orange-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-orange-700"
                      >
                        Propose (PROPOSED)
                      </button>
                    </div>
                  </div>
                ))}
              </div>

              {/* Top Explainable Candidates Table */}
              <div>
                <h4 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">
                  Top Ranked Candidates (420+ Pool)
                </h4>
                <div className="max-h-56 space-y-1.5 overflow-y-auto">
                  {plansData.candidates.slice(0, 8).map((c) => (
                    <div key={c.person_id} className="rounded-lg border border-slate-100 bg-slate-50 px-3 py-2 text-xs">
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-slate-900">
                          {c.full_name} <span className="font-normal text-slate-500">· {c.role_title} ({c.city}, {c.region})</span>
                        </span>
                        <span className="font-mono text-[11px] font-semibold text-slate-700">
                          {c.fit_score}/100 · {c.availability_status}
                        </span>
                      </div>
                      <div className="mt-0.5 text-[11px] text-slate-600">{c.explanation.join(" · ")}</div>
                      {c.warnings.length > 0 && (
                        <div className="mt-0.5 text-[11px] text-amber-700">⚠ {c.warnings.join(" · ")}</div>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}
        </div>

        {/* T2 Change of Plan + R7 Cutover Simulator */}
        {selectedProj && (
          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
            <h3 className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
              <ArrowRightLeft className="h-4 w-4 text-orange-600" />
              Change of Plan &amp; R7 Cutover on {selectedProj.customer_name} (T2 · Large 4 r=low)
            </h3>
            <p className="mt-0.5 text-xs text-slate-500">
              Test Variant 1D (pre-kickoff upgrade), 1E (mid-flight replacement), 1F-D2 (cancellation), or read-only Q&amp;A!
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              <input
                type="date"
                value={changeDate}
                onChange={(e) => setChangeDate(e.target.value)}
                title="Simulated Today Reference Date"
                className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
              />
              <input
                type="text"
                value={changeText}
                onChange={(e) => setChangeText(e.target.value)}
                placeholder="e.g. Push delivery to March 16 - May 15 / Replace Claire starting March 30 / What if we shifted 2 weeks?"
                className="flex-1 rounded-lg border border-slate-300 px-3 py-1.5 text-xs"
              />
              <button
                type="button"
                disabled={changeLoading || !changeText.trim()}
                onClick={() => handleApplyChange(selectedProj.id)}
                className="inline-flex items-center gap-1 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                {changeLoading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
                Run T2
              </button>
            </div>

            {changeResult && (
              <div className="mt-3 rounded-xl border border-slate-200 bg-slate-50 p-3 text-xs">
                <div className="font-semibold text-slate-800">
                  Intent: {(changeResult.evaluated as Record<string, string>)?.intent} · Regime:{" "}
                  {(changeResult.evaluated as Record<string, string>)?.timing_regime} · Cutover:{" "}
                  {(changeResult.evaluated as Record<string, string>)?.cutover_date || "—"}
                </div>
                {Boolean((changeResult.evaluated as Record<string, string>)?.assistant_reply) && (
                  <p className="mt-1.5 whitespace-pre-wrap text-slate-700">
                    {(changeResult.evaluated as Record<string, string>).assistant_reply}
                  </p>
                )}
                {Boolean((changeResult.applied as Record<string, unknown>)?.replan_options) &&
                  Object.entries((changeResult.applied as Record<string, Record<string, Record<string, unknown>>>).replan_options).map(
                    ([rid, opt]) => (
                      <div key={rid} className="mt-2 border-t border-slate-200 pt-2">
                        {Array.isArray(opt.plans) &&
                          (opt.plans as ComputedPlanOption[]).map((up) => (
                            <div key={up.plan_id} className="flex items-center justify-between py-1">
                              <span>
                                <strong>{up.strategy}</strong>: {up.title}
                              </span>
                              <button
                                type="button"
                                onClick={() => {
                                  setSelectedReq(selectedProj.requests.find((r) => r.id === rid) || selectedReq);
                                  handlePropose(up);
                                }}
                                className="rounded bg-emerald-600 px-2 py-0.5 text-[11px] text-white"
                              >
                                Propose Upgrade
                              </button>
                            </div>
                          ))}
                        {Array.isArray(opt.replacement_candidates) && (
                          <div className="space-y-1">
                            <div className="font-semibold text-slate-700">
                              Mid-flight replacement candidates ({String(opt.cutover_date)} → {String(opt.end_date)}):
                            </div>
                            {(opt.replacement_candidates as CandidateMatchItem[]).slice(0, 4).map((rc) => (
                              <div key={rc.person_id} className="flex items-center justify-between rounded bg-white px-2 py-1">
                                <span>
                                  {rc.full_name} ({rc.city}, {rc.region}) · Fit {rc.fit_score}/100
                                </span>
                                <button
                                  type="button"
                                  onClick={() =>
                                    handleAssignReplacement(rid, rc.person_id, String(opt.cutover_date), String(opt.end_date))
                                  }
                                  className="rounded bg-orange-600 px-2 py-0.5 text-[11px] text-white"
                                >
                                  Confirm Replacement
                                </button>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    )
                  )}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

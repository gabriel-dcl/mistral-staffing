import { useEffect, useRef, useState } from "react";
import { Search, CheckCircle2, AlertTriangle, Sparkles, ArrowRightLeft, Loader2, ShieldAlert, Undo2, UserCheck } from "lucide-react";
import {
  apiJson,
  CandidateMatchItem,
  ComputedPlanOption,
  PlansResponse,
  ProjectQueueItem,
  ReplacementCandidatesResponse,
  RequestItem,
} from "../api";

interface Props {
  projects: ProjectQueueItem[];
  onRefresh: () => void;
  refreshTick: number;
  resetCounter: number;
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

export default function StaffingManagerView({ projects, onRefresh, resetCounter }: Props) {
  const [selectedReq, setSelectedReq] = useState<RequestItem | null>(null);
  const [selectedProj, setSelectedProj] = useState<ProjectQueueItem | null>(null);
  const [plansData, setPlansData] = useState<PlansResponse | null>(null);
  const [loadingPlans, setLoadingPlans] = useState(false);
  const [partialReplacement, setPartialReplacement] = useState<ReplacementCandidatesResponse | null>(null);
  const [loadingPartial, setLoadingPartial] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [showCancelled, setShowCancelled] = useState(false);
  const [collisionBanner, setCollisionBanner] = useState<string | null>(null);
  const [statusBanner, setStatusBanner] = useState<string | null>(null);
  const [changeText, setChangeText] = useState("");
  const [changeDate, setChangeDate] = useState(() => {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  });
  const [changeLoading, setChangeLoading] = useState(false);
  const [changeResult, setChangeResult] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const lastAutoDeclineKeyRef = useRef<string>("");

  // Clear all transient selection state on Demo Reset
  useEffect(() => {
    setSelectedReq(null);
    setSelectedProj(null);
    setPlansData(null);
    setPartialReplacement(null);
    setChangeResult(null);
    setCollisionBanner(null);
    setStatusBanner(null);
    setError(null);
    lastAutoDeclineKeyRef.current = "";
  }, [resetCounter]);

  // Keep selectedProj/selectedReq synced with latest queue and clear if deleted or cancelled
  useEffect(() => {
    if (!selectedReq) return;
    let foundProj: ProjectQueueItem | null = null;
    let foundReq: RequestItem | null = null;
    for (const p of projects) {
      const r = p.requests.find((x) => x.id === selectedReq.id);
      if (r) {
        foundProj = p;
        foundReq = r;
        break;
      }
    }
    if (!foundReq || foundReq.status === "cancelled") {
      setSelectedReq(null);
      setSelectedProj(foundProj && foundProj.commercial_stage !== "cancelled" ? foundProj : null);
      setPlansData(null);
      setPartialReplacement(null);
      return;
    }
    if (foundProj && foundProj.id === selectedProj?.id && foundReq.status !== selectedReq.status) {
      setSelectedReq(foundReq);
      setSelectedProj(foundProj);
    }
  }, [projects]);

  const runMatching = async (proj: ProjectQueueItem, req: RequestItem, upgrade = false) => {
    setSelectedProj(proj);
    setSelectedReq(req);
    setPartialReplacement(null);
    setLoadingPlans(true);
    setError(null);
    setStatusBanner(null);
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

  const loadPartialReplacement = async (proj: ProjectQueueItem, req: RequestItem) => {
    setSelectedProj(proj);
    setSelectedReq(req);
    setLoadingPartial(true);
    setError(null);
    setStatusBanner(null);
    setCollisionBanner(null);
    try {
      const data = await apiJson<ReplacementCandidatesResponse>(
        `/api/staffing/requests/${req.id}/replacement-candidates`
      );
      setPartialReplacement(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoadingPartial(false);
    }
  };

  const handlePropose = async (plan: ComputedPlanOption, reqIdOverride?: string) => {
    const targetReqId = reqIdOverride ?? selectedReq?.id;
    if (!targetReqId || busyAction) return;
    setBusyAction(`propose:${plan.plan_id}`);
    setError(null);
    setStatusBanner(null);
    setCollisionBanner(null);
    try {
      const res = await apiJson<{ collisions_detected: { person_name: string; other_customer: string; other_contract_value_usd?: number }[] }>(
        `/api/staffing/requests/${targetReqId}/propose`,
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
      } else {
        setStatusBanner(`Proposed "${plan.title}" — sent to Account Lead & Specialist Inbox.`);
      }
      onRefresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyAction(null);
    }
  };

  const handleConfirm = async (planId: string, forceStaffApproval: boolean) => {
    if (busyAction) return;
    setBusyAction(`confirm:${planId}`);
    setError(null);
    setStatusBanner(null);
    setCollisionBanner(null);
    try {
      const res = await apiJson<{ superseded_collisions?: { person_name: string; loser_request_id: string }[] }>(
        `/api/staffing/plans/${planId}/confirm`,
        {
          method: "POST",
          body: JSON.stringify({ force_staff_approval: forceStaffApproval }),
        }
      );
      setPlansData(null);
      if (res.superseded_collisions && res.superseded_collisions.length > 0) {
        const names = Array.from(new Set(res.superseded_collisions.map((c) => c.person_name))).join(", ");
        setCollisionBanner(
          `Plan confirmed — competing soft-hold(s) on ${names} were cleanly superseded and their engagements returned to ready.`
        );
      } else {
        setStatusBanner("Plan confirmed — allocations locked and live KPIs updated.");
      }
      onRefresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyAction(null);
    }
  };

  const handleWithdraw = async (planId: string) => {
    if (busyAction) return;
    setBusyAction(`withdraw:${planId}`);
    setError(null);
    setStatusBanner(null);
    setCollisionBanner(null);
    try {
      await apiJson(`/api/staffing/plans/${planId}/withdraw`, {
        method: "POST",
        body: JSON.stringify({ reason: "Withdrawn by Staffing Manager" }),
      });
      setStatusBanner("Proposal withdrawn — soft-holds released & AL approval queue cleared.");
      onRefresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyAction(null);
    }
  };

  const handleEscalate = async (reqId: string, reason: string) => {
    if (busyAction) return;
    setBusyAction(`escalate:${reqId}`);
    setError(null);
    setStatusBanner(null);
    try {
      await apiJson(`/api/staffing/requests/${reqId}/escalate-unfilled`, {
        method: "POST",
        body: JSON.stringify({ reason }),
      });
      setStatusBanner("Escalated to Leadership Alert (R9).");
      onRefresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyAction(null);
    }
  };

  const handleApplyChange = async (projectId: string) => {
    if (!changeText.trim() || changeLoading) return;
    setChangeLoading(true);
    setError(null);
    setStatusBanner(null);
    setChangeResult(null);
    setPlansData(null);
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

  const handleAssignReplacement = async (
    reqId: string,
    personId: string,
    cutoverDate: string,
    endDate: string,
    slotIndex = 2,
    allocatedFte = 1.0
  ) => {
    if (busyAction) return;
    setBusyAction(`replace:${personId}`);
    setError(null);
    setStatusBanner(null);
    try {
      await apiJson("/api/staffing/assign-replacement", {
        method: "POST",
        body: JSON.stringify({
          request_id: reqId,
          slot_index: slotIndex,
          person_id: personId,
          start_date: cutoverDate,
          end_date: endDate,
          allocated_fte: allocatedFte,
        }),
      });
      setChangeResult(null);
      setPartialReplacement(null);
      setStatusBanner("Mid-flight replacement confirmed — past work preserved and slot restored.");
      onRefresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyAction(null);
    }
  };

  const nonSeedProjects = projects.filter((p) => !["PRJ-ALPHA", "PRJ-BETA", "PRJ-GAMMA"].includes(p.id));
  const actionableProjects = nonSeedProjects.filter((p) => showCancelled || p.commercial_stage !== "cancelled");
  const cancelledCount = nonSeedProjects.reduce(
    (acc, p) => acc + p.requests.filter((r) => r.status === "cancelled").length,
    0
  );

  // Real-time SSE sync: if a specialist declines the currently inspected request in another tab/window,
  // auto-refresh the right-hand matching panel ONCE per new decline count (zero error loop!).
  useEffect(() => {
    if (!selectedReq || !plansData || plansData.request_id !== selectedReq.id) return;
    for (const p of projects) {
      const freshReq = p.requests.find((r) => r.id === selectedReq.id);
      if (freshReq) {
        const currentDeclined = freshReq.declined_allocations?.length ?? 0;
        const shownExcluded = plansData.excluded_declined_names?.length ?? 0;
        const key = `${freshReq.id}:${currentDeclined}`;
        if (currentDeclined > shownExcluded && lastAutoDeclineKeyRef.current !== key) {
          lastAutoDeclineKeyRef.current = key;
          void runMatching(p, freshReq, false);
        }
        break;
      }
    }
  }, [projects, selectedReq, plansData]);
  type ActionAlert = {
    key: string;
    severity: "red" | "orange" | "amber" | "blue";
    tag: string;
    title: string;
    detail: string;
    ctaLabel: string;
    onAction: () => void;
  };

  const actionAlerts: ActionAlert[] = actionableProjects.flatMap((proj) =>
    proj.requests.flatMap((req): ActionAlert[] => {
      const items: ActionAlert[] = [];
      if ((req.status === "ready" || req.status === "unfilled") && (req.declined_allocations?.length ?? 0) > 0) {
        const latest = req.declined_allocations![0];
        const names = Array.from(new Set(req.declined_allocations!.map((d) => d.person_name)));
        items.push({
          key: `decline-${req.id}`,
          severity: "red",
          tag: "Specialist Declined",
          title: `${latest.person_name} declined ${proj.customer_name} (${req.kind} · ${req.start_date || req.workshop_datetime_utc || "?"}${req.end_date ? ` → ${req.end_date}` : ""})`,
          detail: `${latest.staff_feedback ? `Reason: "${latest.staff_feedback}" · ` : ""}Soft-hold released & obsolete plan withdrawn from AL queue. Auto-excluded: ${names.join(", ")}.`,
          ctaLabel: "Match Replacement (Excl. Declined)",
          onAction: () => void runMatching(proj, req, false),
        });
      }
      if (req.status === "partial") {
        const pc = req.partial_cutover;
        items.push({
          key: `partial-${req.id}`,
          severity: "orange",
          tag: "Mid-Flight Cutover (1E)",
          title: `${proj.customer_name} — Slot ${pc?.slot_index ?? "?"} needs replacement (${pc?.cutover_date ?? "?"} → ${pc?.end_date ?? "?"})`,
          detail: pc?.outgoing_person_name
            ? `${pc.outgoing_person_name} reported unavailability from ${pc.cutover_date}. Past work frozen as completed; teammates preserved.`
            : `Headcount expanded on active engagement — open slot ready for 1-click fill.`,
          ctaLabel: "Find Slot Replacement (1-Click)",
          onAction: () => void loadPartialReplacement(proj, req),
        });
      }
      if (req.status === "ready" && req.latest_rejected_plan) {
        const rp = req.latest_rejected_plan;
        items.push({
          key: `al-reject-${req.id}`,
          severity: "amber",
          tag: "AL Rejected Plan",
          title: `Account Lead rejected ${rp.strategy} plan on ${proj.customer_name}`,
          detail: `${rp.al_rejection_reason ? `Feedback: "${rp.al_rejection_reason}" · ` : ""}Soft-holds released cleanly — pick an alternative Plan B.`,
          ctaLabel: "Match Alternative Plan B",
          onAction: () => void runMatching(proj, req, false),
        });
      }
      if (req.status === "ready" && req.collision_superseded_notice) {
        const cn = req.collision_superseded_notice;
        items.push({
          key: `collision-${req.id}`,
          severity: "amber",
          tag: "R5 Collision Superseded",
          title: `${proj.customer_name} lost soft-hold on ${cn.person_name || "specialist"}`,
          detail: `Confirmed contract on ${cn.winner_customer || "another engagement"} won the slot. Obsolete plan withdrawn from AL queue.`,
          ctaLabel: "Re-Match Alternative",
          onAction: () => void runMatching(proj, req, false),
        });
      }
      if (req.dates_out_of_sync) {
        items.push({
          key: `dates-${req.id}`,
          severity: "blue",
          tag: "Dates Shifted by AL",
          title: `${proj.customer_name} dates updated (${req.start_date || "?"} → ${req.end_date || "?"})`,
          detail: `Active allocations still point to the previous window. Run a pre-kickoff upgrade / re-match scan.`,
          ctaLabel: "Re-Scan / Upgrade",
          onAction: () => void runMatching(proj, req, true),
        });
      }
      return items;
    })
  );

  return (
    <div className="space-y-4">
      {actionAlerts.length > 0 && (
        <div className="rounded-2xl border border-red-200 bg-gradient-to-r from-red-50/90 to-amber-50/70 p-4 shadow-xs">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
            <AlertTriangle className="h-4 w-4 shrink-0 text-red-600" />
            Staffing Manager Action Required ({actionAlerts.length})
          </div>
          <div className="mt-2.5 space-y-2">
            {actionAlerts.map((al) => {
              const badgeStyle =
                al.severity === "red"
                  ? "bg-red-100 text-red-800"
                  : al.severity === "orange"
                    ? "bg-orange-100 text-orange-800"
                    : al.severity === "blue"
                      ? "bg-blue-100 text-blue-800"
                      : "bg-amber-100 text-amber-900";
              const btnStyle =
                al.severity === "red"
                  ? "bg-red-600 hover:bg-red-700"
                  : al.severity === "orange"
                    ? "bg-orange-600 hover:bg-orange-700"
                    : al.severity === "blue"
                      ? "bg-blue-600 hover:bg-blue-700"
                      : "bg-amber-600 hover:bg-amber-700";
              return (
                <div
                  key={al.key}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200/80 bg-white px-3.5 py-2.5 text-xs shadow-2xs"
                >
                  <div className="space-y-0.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className={`rounded px-1.5 py-0.5 text-[10px] font-bold uppercase ${badgeStyle}`}>
                        {al.tag}
                      </span>
                      <span className="font-semibold text-slate-900">{al.title}</span>
                    </div>
                    <div className="text-[11px] text-slate-600">{al.detail}</div>
                  </div>
                  <button
                    type="button"
                    onClick={al.onAction}
                    className={`inline-flex shrink-0 items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold text-white ${btnStyle}`}
                  >
                    <Search className="h-3.5 w-3.5" /> {al.ctaLabel}
                  </button>
                </div>
              );
            })}
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
      {/* Left: Queue of Projects & Requests */}
      <div className="space-y-4 lg:col-span-5">
        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-900">
              Staffing Queue ({actionableProjects.length} active engagements)
            </h2>
            {cancelledCount > 0 && (
              <button
                type="button"
                onClick={() => setShowCancelled((v) => !v)}
                className="text-[11px] font-medium text-slate-500 hover:text-slate-800"
              >
                {showCancelled ? "Hide cancelled" : `Show ${cancelledCount} cancelled`}
              </button>
            )}
          </div>
          <p className="text-xs text-slate-500">
            Select any request to run deterministic 420+ matching &amp; Plans B (R6).
          </p>

          <div className="mt-4 space-y-3">
            {actionableProjects.map((proj) => {
              const visibleReqs = proj.requests.filter((r) => showCancelled || r.status !== "cancelled");
              if (visibleReqs.length === 0 && !showCancelled) return null;
              return (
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
                  {visibleReqs.map((req) => {
                    const activePlan = req.plans.find((pl) => pl.al_approval_status !== "superseded" && pl.al_approval_status !== "rejected");
                    const hasDeclinedAlloc = req.allocations.some((a) => a.staff_approval_status === "declined_with_constraint");
                    const declinedList = req.declined_allocations ?? [];
                    const alApproved = activePlan?.al_approval_status === "approved";
                    const proposedAllocs = req.allocations.filter((a) => a.status === "proposed");
                    const allStaffApproved =
                      proposedAllocs.length > 0 && proposedAllocs.every((a) => a.staff_approval_status === "approved");
                    const fullySignedOff = alApproved && allStaffApproved;
                    const pendingParties = [
                      !alApproved ? `AL:${activePlan?.al_approval_status ?? "?"}` : null,
                      !allStaffApproved ? "Staff:pending" : null,
                    ].filter(Boolean);
                    const isSelected = selectedReq?.id === req.id;
                    return (
                      <div
                        key={req.id}
                        className={`rounded-lg border p-2.5 text-xs ${
                          isSelected
                            ? "border-orange-400 bg-orange-50/40"
                            : (declinedList.length > 0 && req.status === "ready") || req.status === "partial"
                              ? "border-red-300 bg-red-50/30"
                              : req.latest_rejected_plan || req.collision_superseded_notice || req.dates_out_of_sync
                                ? "border-amber-300 bg-amber-50/30"
                                : "border-slate-200 bg-white"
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

                        {declinedList.length > 0 && (
                          <div className="mt-1.5 rounded-md border border-red-200 bg-red-50 px-2 py-1 text-[11px] text-red-800">
                            <span className="font-semibold">
                              Declined &amp; excluded: {Array.from(new Set(declinedList.map((d) => d.person_name))).join(", ")}
                            </span>
                            {declinedList[0].staff_feedback && (
                              <span className="text-red-700"> — &ldquo;{declinedList[0].staff_feedback}&rdquo;</span>
                            )}
                          </div>
                        )}

                        {req.latest_rejected_plan && (
                          <div className="mt-1.5 rounded-md border border-amber-200 bg-amber-50 px-2 py-1 text-[11px] text-amber-900">
                            <span className="font-semibold">AL rejected ({req.latest_rejected_plan.strategy}):</span>{" "}
                            {req.latest_rejected_plan.al_rejection_reason || "No reason specified"}
                          </div>
                        )}

                        {req.collision_superseded_notice && (
                          <div className="mt-1.5 rounded-md border border-amber-200 bg-amber-50 px-2 py-1 text-[11px] text-amber-900">
                            <span className="font-semibold">R5 Collision:</span>{" "}
                            {req.collision_superseded_notice.person_name} confirmed on {req.collision_superseded_notice.winner_customer}
                          </div>
                        )}

                        {req.status === "partial" && req.partial_cutover && (
                          <div className="mt-1.5 rounded-md border border-orange-200 bg-orange-50 px-2 py-1 text-[11px] text-orange-900">
                            <span className="font-semibold">Slot {req.partial_cutover.slot_index} open:</span>{" "}
                            {req.partial_cutover.cutover_date} → {req.partial_cutover.end_date}
                            {req.partial_cutover.outgoing_person_name ? ` (replacing ${req.partial_cutover.outgoing_person_name})` : ""}
                          </div>
                        )}

                        {req.dates_out_of_sync && (
                          <div className="mt-1.5 rounded-md border border-blue-200 bg-blue-50 px-2 py-1 text-[11px] text-blue-900">
                            <span className="font-semibold">Dates shifted by AL</span> — allocations still on prior window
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
                          {req.status === "partial" && (
                            <button
                              type="button"
                              onClick={() => loadPartialReplacement(proj, req)}
                              className="inline-flex items-center gap-1 rounded-md bg-orange-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-orange-700"
                            >
                              <UserCheck className="h-3 w-3" /> Find Slot Replacement
                            </button>
                          )}
                          {req.status !== "needs_info" && req.status !== "cancelled" && req.status !== "partial" && (
                            <button
                              type="button"
                              onClick={() => runMatching(proj, req, Boolean(req.dates_out_of_sync))}
                              className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-medium text-white ${
                                declinedList.length > 0 && req.status === "ready"
                                  ? "bg-red-600 hover:bg-red-700"
                                  : req.dates_out_of_sync
                                    ? "bg-blue-600 hover:bg-blue-700"
                                    : "bg-slate-900 hover:bg-slate-800"
                              }`}
                            >
                              <Search className="h-3 w-3" />{" "}
                              {declinedList.length > 0 && req.status === "ready"
                                ? "Match Replacement"
                                : req.dates_out_of_sync
                                  ? "Re-Scan / Upgrade"
                                  : "Match 420+ & Plans B"}
                            </button>
                          )}
                          {req.status === "proposed" && activePlan && !hasDeclinedAlloc && (
                            <>
                              <button
                                type="button"
                                disabled={busyAction !== null}
                                onClick={() => handleConfirm(activePlan.id, !fullySignedOff)}
                                title={
                                  fullySignedOff
                                    ? "Both Account Lead and Specialist approved — confirm cleanly"
                                    : `Override confirm while awaiting sign-off (${pendingParties.join(", ")})`
                                }
                                className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-medium text-white disabled:opacity-50 ${
                                  fullySignedOff
                                    ? "bg-emerald-600 hover:bg-emerald-700"
                                    : "bg-amber-600 hover:bg-amber-700"
                                }`}
                              >
                                <CheckCircle2 className="h-3 w-3" />{" "}
                                {fullySignedOff
                                  ? "Confirm (AL + Staff OK)"
                                  : `Force Confirm (${pendingParties.join(" · ")})`}
                              </button>
                              <button
                                type="button"
                                disabled={busyAction !== null}
                                onClick={() => handleWithdraw(activePlan.id)}
                                title="Withdraw proposal, cancel soft-holds, and return request to ready"
                                className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:border-red-300 hover:bg-red-50 hover:text-red-700 disabled:opacity-50"
                              >
                                <Undo2 className="h-3 w-3" /> Withdraw
                              </button>
                            </>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
              );
            })}
          </div>
        </div>
      </div>

      {/* Right: Matching Results, Plans B Cards & T2 Change-of-Plan Bar */}
      <div className="space-y-5 lg:col-span-7">
        {error && (
          <div className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700">{error}</div>
        )}
        {statusBanner && (
          <div className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-xs text-emerald-800">
            {statusBanner}
          </div>
        )}
        {collisionBanner && (
          <div className="flex items-start gap-2 rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-xs text-amber-900">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
            <span>{collisionBanner}</span>
          </div>
        )}

        {/* 1-Click Mid-Flight Slot Replacement Panel (Variant 1E / Partial Cutover) */}
        {(loadingPartial || partialReplacement) && (
          <div className="rounded-2xl border border-orange-300 bg-orange-50/40 p-5 shadow-xs">
            <div className="flex items-center justify-between gap-2">
              <div>
                <h3 className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
                  <UserCheck className="h-4 w-4 text-orange-600" />
                  Mid-Flight Slot Replacement — {partialReplacement?.customer_name || selectedProj?.customer_name}
                </h3>
                {partialReplacement && (
                  <p className="mt-0.5 text-xs text-slate-600">
                    Slot {partialReplacement.slot_index} · {partialReplacement.cutover_date} → {partialReplacement.end_date} ·{" "}
                    {Math.round(partialReplacement.allocated_fte * 100)}% FTE
                    {partialReplacement.outgoing_person_name
                      ? ` (replacing ${partialReplacement.outgoing_person_name} — teammates untouched)`
                      : ""}
                  </p>
                )}
              </div>
              {loadingPartial && <Loader2 className="h-4 w-4 animate-spin text-orange-600" />}
            </div>

            {partialReplacement && (
              partialReplacement.is_unfilled ? (
                <div className="mt-3 rounded-xl border border-red-200 bg-red-50 p-3 text-xs text-red-800">
                  0 full-availability replacement candidates found for this cutover window.
                  <button
                    type="button"
                    disabled={busyAction !== null}
                    onClick={() => handleEscalate(partialReplacement.request_id, "0 mid-flight replacement candidates")}
                    className="ml-3 rounded-md bg-red-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-red-700 disabled:opacity-50"
                  >
                    Escalate to Leadership (R9)
                  </button>
                </div>
              ) : (
                <div className="mt-3 space-y-1.5">
                  {partialReplacement.candidates.slice(0, 6).map((rc) => (
                    <div
                      key={rc.person_id}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-orange-200/80 bg-white px-3 py-2 text-xs"
                    >
                      <div>
                        <span className="font-semibold text-slate-900">{rc.full_name}</span>{" "}
                        <span className="text-slate-500">
                          · {rc.role_title} ({rc.city}, {rc.region}) · Fit {rc.fit_score}/100
                        </span>
                        <div className="text-[11px] text-slate-600">{rc.explanation.join(" · ")}</div>
                      </div>
                      <button
                        type="button"
                        disabled={busyAction !== null}
                        onClick={() =>
                          handleAssignReplacement(
                            partialReplacement.request_id,
                            rc.person_id,
                            partialReplacement.cutover_date,
                            partialReplacement.end_date,
                            partialReplacement.slot_index,
                            partialReplacement.allocated_fte
                          )
                        }
                        className="shrink-0 rounded-lg bg-orange-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-orange-700 disabled:opacity-50"
                      >
                        Confirm Replacement
                      </button>
                    </div>
                  ))}
                </div>
              )
            )}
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
                disabled={busyAction !== null || selectedReq?.status === "unfilled"}
                onClick={() => handleEscalate(plansData.request_id, plansData.unfilled_reason || "0 viable")}
                className="mt-3 rounded-lg bg-red-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-red-700 disabled:opacity-50"
              >
                {selectedReq?.status === "unfilled" ? "Already Escalated to Leadership (R9)" : "Escalate to Leadership Alert (R9)"}
              </button>
            </div>
          ) : (
            <div className="mt-4 space-y-4">
              {plansData.excluded_declined_names && plansData.excluded_declined_names.length > 0 && (
                <div className="flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
                  <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-600" />
                  <span>
                    Auto-excluded declined specialist(s):{" "}
                    <strong>{plansData.excluded_declined_names.join(", ")}</strong> — next best candidates promoted.
                  </span>
                </div>
              )}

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
                        disabled={busyAction !== null}
                        onClick={() => handlePropose(pl)}
                        className="shrink-0 rounded-lg bg-orange-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-orange-700 disabled:opacity-50"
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
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !changeLoading && changeText.trim()) {
                    e.preventDefault();
                    void handleApplyChange(selectedProj.id);
                  }
                }}
                placeholder="e.g. Shift kickoff +2 weeks / Replace specialist starting next Monday / What if we shifted 2 weeks?"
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
                        {Boolean(opt.is_unfilled) && (
                          <div className="flex items-center justify-between gap-2 rounded-lg border border-red-200 bg-red-50 px-2.5 py-1.5 text-red-800">
                            <span>0 viable replan options: {String(opt.unfilled_reason || "hard constraints unmet")}</span>
                            <button
                              type="button"
                              disabled={busyAction !== null}
                              onClick={() => handleEscalate(rid, String(opt.unfilled_reason || "0 viable after T2 change"))}
                              className="shrink-0 rounded bg-red-600 px-2 py-0.5 text-[11px] text-white disabled:opacity-50"
                            >
                              Escalate (R9)
                            </button>
                          </div>
                        )}
                        {Array.isArray(opt.plans) &&
                          (opt.plans as ComputedPlanOption[]).map((up) => (
                            <div key={up.plan_id} className="flex items-center justify-between py-1">
                              <span>
                                <strong>{up.strategy}</strong>: {up.title}
                              </span>
                              <button
                                type="button"
                                disabled={busyAction !== null}
                                onClick={() => {
                                  const matchReq = selectedProj.requests.find((r) => r.id === rid);
                                  if (matchReq) setSelectedReq(matchReq);
                                  void handlePropose(up, rid);
                                }}
                                className="rounded bg-emerald-600 px-2 py-0.5 text-[11px] text-white disabled:opacity-50"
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
                            {(opt.replacement_candidates as CandidateMatchItem[]).length === 0 ? (
                              <div className="flex items-center justify-between gap-2 rounded bg-red-50 px-2 py-1 text-red-800">
                                <span>0 replacement candidates available for this cutover window.</span>
                                <button
                                  type="button"
                                  disabled={busyAction !== null}
                                  onClick={() => handleEscalate(rid, "0 mid-flight replacement candidates")}
                                  className="rounded bg-red-600 px-2 py-0.5 text-[11px] text-white disabled:opacity-50"
                                >
                                  Escalate (R9)
                                </button>
                              </div>
                            ) : (
                              (opt.replacement_candidates as CandidateMatchItem[]).slice(0, 4).map((rc) => (
                                <div key={rc.person_id} className="flex items-center justify-between rounded bg-white px-2 py-1">
                                  <span>
                                    {rc.full_name} ({rc.city}, {rc.region}) · Fit {rc.fit_score}/100
                                  </span>
                                  <button
                                    type="button"
                                    disabled={busyAction !== null}
                                    onClick={() =>
                                      handleAssignReplacement(
                                        rid,
                                        rc.person_id,
                                        String(opt.cutover_date),
                                        String(opt.end_date),
                                        Number(opt.slot_index || 2),
                                        Number(opt.allocated_fte ?? 1.0)
                                      )
                                    }
                                    className="rounded bg-orange-600 px-2 py-0.5 text-[11px] text-white disabled:opacity-50"
                                  >
                                    Confirm Replacement
                                  </button>
                                </div>
                              ))
                            )}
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
    </div>
  );
}

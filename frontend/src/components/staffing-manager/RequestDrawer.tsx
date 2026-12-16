import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Check,
  Loader2,
  RefreshCw,
  Send,
  Sparkles,
  Undo2,
  X,
  Zap,
} from "lucide-react";
import { api } from "../../api/client";
import type {
  ApplyChangeResponse,
  ComputedPlanOption,
  PatchRequestPayload,
  PlansResponse,
  ProjectQueueItem,
  RegionCode,
  ReplacementCandidatesResponse,
  RequestItem,
  TaxonomySkill,
  WorkMode,
} from "../../types";
import { StatusPill } from "../ui/StatusPill";

export type DrawerTab = "plans" | "patch" | "t2" | "briefs";

interface RequestDrawerProps {
  project: ProjectQueueItem | null;
  request: RequestItem | null;
  initialTab?: DrawerTab;
  skillsCatalog: TaxonomySkill[];
  onClose: () => void;
  onRefreshAll: () => void;
  onToast: (text: string, kind?: "ok" | "error") => void;
}

function daysBetween(a: string, b: string): number {
  const ta = Date.parse(a);
  const tb = Date.parse(b);
  if (Number.isNaN(ta) || Number.isNaN(tb)) return 1;
  return Math.max(1, Math.round((tb - ta) / 86_400_000) + 1);
}

function slotBarPosition(
  planStart: string,
  planEnd: string,
  slotStart: string,
  slotEnd: string
): { leftPct: number; widthPct: number } {
  const total = daysBetween(planStart, planEnd);
  const offset = Math.max(0, Math.round((Date.parse(slotStart) - Date.parse(planStart)) / 86_400_000));
  const dur = daysBetween(slotStart, slotEnd);
  const leftPct = Math.min(92, Math.max(0, (offset / total) * 100));
  const widthPct = Math.min(100 - leftPct, Math.max(10, (dur / total) * 100));
  return { leftPct, widthPct };
}

function barColorForRole(roleInSlot: string): string {
  if (roleInSlot === "relay_outgoing") return "bg-[#FA500F]";
  if (roleInSlot === "relay_incoming") return "bg-[#059669]";
  if (roleInSlot === "senior_advisor") return "bg-[#D97706]";
  return "bg-[#141413]";
}

export function RequestDrawer({
  project,
  request,
  initialTab = "plans",
  skillsCatalog,
  onClose,
  onRefreshAll,
  onToast,
}: RequestDrawerProps) {
  const [tab, setTab] = useState<DrawerTab>(initialTab);
  const [plansData, setPlansData] = useState<PlansResponse | null>(null);
  const [loadingPlans, setLoadingPlans] = useState(false);
  const [replacementData, setReplacementData] = useState<ReplacementCandidatesResponse | null>(null);
  const [loadingReplacement, setLoadingReplacement] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [probeAlParallel, setProbeAlParallel] = useState(false);

  // PATCH form state
  const [pCustomer, setPCustomer] = useState("");
  const [pStart, setPStart] = useState("");
  const [pEnd, setPEnd] = useState("");
  const [pHc, setPHc] = useState(1);
  const [pFte, setPFte] = useState(1.0);
  const [pAdhocHours, setPAdhocHours] = useState(0);
  const [pRegion, setPRegion] = useState("");
  const [pMode, setPMode] = useState("");
  const [pCity, setPCity] = useState("");
  const [pSkills, setPSkills] = useState<string[]>([]);
  const [isPatchDirty, setIsPatchDirty] = useState(false);

  // T2 Change of Plan state
  const [t2Input, setT2Input] = useState("");
  const [t2Result, setT2Result] = useState<ApplyChangeResponse | null>(null);

  // Briefs state
  const [briefLang, setBriefLang] = useState<"fr" | "en">("fr");

  useEffect(() => {
    setTab(initialTab);
  }, [initialTab, request?.id]);

  // Reset transient drawer state ONLY when switching to a different request (never wipe t2Result on SSE/refresh!)
  useEffect(() => {
    setT2Result(null);
    setPlansData(null);
    setReplacementData(null);
    setIsPatchDirty(false);
  }, [request?.id]);

  // Sync PATCH form fields (only if user isn't mid-edit) & fetch plans/replacements with cancellation guard
  useEffect(() => {
    if (!project || !request) return;
    if (!isPatchDirty) {
      setPCustomer(project.customer_name || "");
      setPStart(request.start_date || "");
      setPEnd(request.end_date || "");
      setPHc(request.headcount_needed || 1);
      setPFte(request.fte_per_slot ?? 1.0);
      setPAdhocHours(request.adhoc_hours ?? 0);
      setPRegion(request.region || "");
      setPMode(request.work_mode || "");
      setPCity(request.city || "");
      const expSkills = [
        ...(request.search_expansion?.explicit_primary_skills ?? []),
        ...(request.search_expansion?.emerging_skills ?? []),
      ];
      setPSkills(
        expSkills.length > 0
          ? Array.from(new Set(expSkills))
          : (request.skills_summary || "")
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean)
      );
    }

    let cancelled = false;
    if (request.status === "partial") {
      setLoadingReplacement(true);
      api
        .getReplacementCandidates(request.id)
        .then((d) => {
          if (!cancelled) setReplacementData(d);
        })
        .catch((err) => {
          if (!cancelled) onToast(err instanceof Error ? err.message : "Erreur chargement remplaçants", "error");
        })
        .finally(() => {
          if (!cancelled) setLoadingReplacement(false);
        });
    } else if (["ready", "unfilled"].includes(request.status)) {
      setLoadingPlans(true);
      api
        .getRequestPlans(request.id, false)
        .then((d) => {
          if (!cancelled) setPlansData(d);
        })
        .catch((err) => {
          if (!cancelled) onToast(err instanceof Error ? err.message : "Erreur chargement plans", "error");
        })
        .finally(() => {
          if (!cancelled) setLoadingPlans(false);
        });
    }
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    project?.id,
    request?.id,
    request?.status,
    request?.updated_at,
    request?.start_date,
    request?.end_date,
    request?.headcount_needed,
    request?.fte_per_slot,
    request?.work_mode,
    request?.city,
    request?.region,
    request?.skills_summary,
  ]);

  const availableSkills = useMemo(
    () => skillsCatalog.filter((s) => !pSkills.includes(s.slug)),
    [skillsCatalog, pSkills]
  );

  if (!project || !request) return null;

  const activePlan =
    request.plans?.find((p) =>
      ["draft", "sent_to_al", "approved", "bypassed_by_sm"].includes(p.al_approval_status)
    ) ?? null;
  const activeAllocs = (request.allocations || []).filter((a) =>
    activePlan ? a.plan_id === activePlan.id || a.status === "confirmed" : a.status !== "cancelled"
  );
  const allStaffApproved =
    activeAllocs.length > 0 && activeAllocs.every((a) => a.staff_approval_status === "approved");

  const runScanPlans = async (upgrade = false) => {
    setLoadingPlans(true);
    try {
      const res = await api.getRequestPlans(request.id, upgrade);
      setPlansData(res);
      if (upgrade) onToast("Scan upgrade pré-kickoff exécuté !");
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur calcul plans", "error");
    } finally {
      setLoadingPlans(false);
    }
  };

  const handlePropose = async (plan: ComputedPlanOption) => {
    setBusyAction(plan.plan_id);
    try {
      await api.proposePlan(request.id, plan, probeAlParallel);
      onToast(
        probeAlParallel
          ? `Plan « ${plan.title} » envoyé aux Specialists et à l'AL en parallèle !`
          : `Plan « ${plan.title} » envoyé aux Specialists (l'AL sera notifié dès leur accord) !`
      );
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur proposition", "error");
    } finally {
      setBusyAction(null);
    }
  };

  const handleConfirm = async (planId: string, forceStaff = false) => {
    setBusyAction("confirm");
    try {
      await api.confirmPlan(planId, forceStaff);
      onToast("Plan confirmé en production (R5 OK) — équipe et AL notifiés !");
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Confirmation bloquée", "error");
    } finally {
      setBusyAction(null);
    }
  };

  const handleWithdraw = async (planId: string) => {
    setBusyAction("withdraw");
    try {
      await api.withdrawPlan(planId, "Retiré par le Staffing Manager");
      onToast("Proposition retirée — soft-holds libérés !");
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur retrait", "error");
    } finally {
      setBusyAction(null);
    }
  };

  const handleEscalate = async () => {
    setBusyAction("escalate");
    try {
      await api.escalateUnfilled(
        request.id,
        plansData?.unfilled_reason || "0% viable internal coverage"
      );
      onToast("Demande escaladée au tableau Leadership (Alerte créée) !");
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur escalade", "error");
    } finally {
      setBusyAction(null);
    }
  };

  const handleAssignReplacement = async (personId: string, fullName: string) => {
    if (!replacementData) return;
    setBusyAction(personId);
    try {
      await api.assignReplacement({
        request_id: request.id,
        slot_index: replacementData.slot_index,
        person_id: personId,
        start_date: replacementData.cutover_date,
        end_date: replacementData.end_date,
        allocated_fte: replacementData.allocated_fte,
      });
      onToast(`${fullName} assigné(e) sur le poste #${replacementData.slot_index} !`);
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur assignation", "error");
    } finally {
      setBusyAction(null);
    }
  };

  const handleSavePatch = async () => {
    const payload: PatchRequestPayload = {};
    const origCustomer = (project.customer_name || "").trim();
    if (pCustomer.trim() && pCustomer.trim() !== origCustomer) {
      payload.customer_name = pCustomer.trim();
    }
    const origStart = (request.start_date || "").slice(0, 10);
    if ((pStart || "") !== origStart) {
      payload.start_date = pStart || null;
    }
    const origEnd = (request.end_date || "").slice(0, 10);
    if ((pEnd || "") !== origEnd) {
      payload.end_date = pEnd || null;
    }
    if (pHc !== (request.headcount_needed || 1)) {
      payload.headcount_needed = pHc;
    }
    if (request.kind === "workshop") {
      if (Math.abs(pAdhocHours - (request.adhoc_hours || 1)) > 1e-4) {
        payload.adhoc_hours = pAdhocHours;
      }
    } else if (Math.abs(pFte - (request.fte_per_slot ?? 1)) > 1e-4) {
      payload.fte_per_slot = pFte;
    }
    if ((pRegion || "") !== (request.region || "")) {
      payload.region = (pRegion || null) as RegionCode | null;
    }
    if ((pMode || "") !== (request.work_mode || "")) {
      payload.work_mode = (pMode || null) as WorkMode | null;
    }
    const nextCity = pMode === "remote_ok" ? "" : pCity.trim();
    if (nextCity !== (request.city || "")) {
      payload.city = nextCity || null;
    }
    const origSkills = (request.skills_summary || "")
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    if (
      pSkills.length !== origSkills.length ||
      pSkills.some((sk, idx) => sk !== origSkills[idx])
    ) {
      payload.primary_skill_slugs = pSkills;
    }

    if (Object.keys(payload).length === 0) {
      setIsPatchDirty(false);
      onToast("Aucune modification à enregistrer.");
      return;
    }

    setBusyAction("patch");
    try {
      await api.patchRequest(request.id, payload);
      setIsPatchDirty(false);
      onToast("Demande mise à jour !");
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur lors de la mise à jour", "error");
    } finally {
      setBusyAction(null);
    }
  };

  const handleApplyT2 = async () => {
    if (!t2Input.trim()) return;
    setBusyAction("t2");
    try {
      const res = await api.applyChangeOnProject(project.id, t2Input.trim());
      setT2Result(res);
      setT2Input("");
      const ev = res.evaluated;
      const didApply = Boolean(res.applied?.applied === true);
      if (didApply) {
        onToast("Changement de plan appliqué (historique passé préservé) !");
      } else if (ev.overall_status === "needs_info" || ev.clarification_question) {
        onToast("Clarification requise avant d'appliquer le changement.", "error");
      } else {
        onToast("Analyse terminée — aucune modification appliquée.");
      }
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur changement de plan", "error");
    } finally {
      setBusyAction(null);
    }
  };

  const handleGenerateBriefs = async () => {
    setBusyAction("briefs");
    try {
      await api.generateProjectBriefs(project.id, briefLang);
      onToast("Briefs cloisonnés (Client + Mission + Passation) générés !");
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur génération briefs", "error");
    } finally {
      setBusyAction(null);
    }
  };

  return (
    <>
      <div
        className="fixed inset-0 z-30 bg-[#141413]/20 backdrop-blur-[1px] transition-opacity"
        onClick={onClose}
      />
      <aside className="fixed inset-y-0 right-0 z-40 flex w-[min(700px,94vw)] flex-col border-l border-[#E6E2D8] bg-white shadow-[-16px_0_44px_rgba(20,20,19,0.14)]">
        {/* Drawer Header */}
        <div className="flex items-start justify-between gap-3 border-b border-[#E6E2D8] bg-[#FAF9F5] px-5 py-4">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="font-display truncate text-[17px] font-bold text-[#141413]">
                {project.customer_name} — {project.title}
              </h2>
              <StatusPill status={request.status} />
            </div>
            <div className="font-mono-num mt-1 text-[11.5px] text-[#6C6962]">
              {request.kind === "workshop"
                ? `Workshop · ${request.adhoc_hours || 1}h ad-hoc · ${request.start_date || "date à définir"}`
                : `${request.headcount_needed}x @ ${Math.round(request.fte_per_slot * 100)}% FTE · ${request.start_date || "?"} → ${request.end_date || "?"}`}{" "}
              · {request.region || "—"} · {request.work_mode || "—"}
              {request.city ? ` (${request.city})` : ""}
              {project.contract_value_usd
                ? ` · $${Math.round(project.contract_value_usd / 1000)}k`
                : ""}
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-[#E6E2D8] bg-white p-1.5 text-[#6C6962] hover:bg-[#F6F4EE] hover:text-[#141413]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Tabs */}
        <div className="flex gap-1 border-b border-[#E6E2D8] bg-[#FAF9F5] px-5 pt-1">
          {(
            [
              ["plans", "Plans & Mini-Gantt"],
              ["patch", "Modifier la demande"],
              ["t2", "Changement de plan"],
              ["briefs", `Briefs (${project.briefs?.length || 0})`],
            ] as [DrawerTab, string][]
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => setTab(id)}
              className={`border-b-2 px-3 pb-2.5 pt-2 text-[12.5px] transition ${
                tab === id
                  ? "border-[#FA500F] font-semibold text-[#141413]"
                  : "border-transparent font-medium text-[#6C6962] hover:text-[#141413]"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto px-5 py-4">
          {tab === "plans" && (
            <div className="space-y-4">
              {/* Specialist decline notice */}
              {(request.declined_allocations?.length ?? 0) > 0 && (
                <div className="rounded-xl border border-rose-200 bg-[#FFF1F2] p-3.5 text-[12.5px] text-[#881337]">
                  <div className="font-bold">Déclin spécialiste enregistré (auto-exclu du matching)</div>
                  {request.declined_allocations!.map((d) => (
                    <div key={d.id} className="mt-1">
                      <strong>{d.person_name}</strong> a décliné
                      {d.staff_feedback ? ` — « ${d.staff_feedback} »` : ""}.
                    </div>
                  ))}
                </div>
              )}

              {/* AL rejection notice */}
              {request.latest_rejected_plan && (
                <div className="rounded-xl border border-amber-200 bg-[#FFFBEB] p-3.5 text-[12.5px] text-[#92400E]">
                  <div className="font-bold">
                    Dernier plan refusé par l&apos;Account Lead : {request.latest_rejected_plan.title}
                  </div>
                  {request.latest_rejected_plan.al_rejection_reason && (
                    <div className="mt-1">
                      Motif : « {request.latest_rejected_plan.al_rejection_reason} »
                    </div>
                  )}
                </div>
              )}

              {/* Collision R5 notice */}
              {request.collision_superseded_notice && (
                <div className="rounded-xl border border-orange-200 bg-[#FFF1EB] p-3.5 text-[12.5px] text-[#9A3412]">
                  <strong>Collision R5 :</strong> {request.collision_superseded_notice.person_name}{" "}
                  a été confirmé(e) sur{" "}
                  <strong>{request.collision_superseded_notice.winner_customer}</strong>. Les
                  options ci-dessous reflètent la disponibilité mise à jour.
                </div>
              )}

              {/* PARTIAL R7 REPLACEMENT FLOW */}
              {request.status === "partial" && (
                <div className="space-y-3">
                  <div className="rounded-xl border border-amber-300 bg-[#FFFBEB] p-4">
                    <div className="font-mono-num text-[10.5px] font-bold uppercase text-[#B45309]">
                      Remplacement en cours de mission / Extension d&apos;équipe
                    </div>
                    {replacementData ? (
                      <div className="mt-1 text-[13px] text-[#141413]">
                        Slot <strong>#{replacementData.slot_index}</strong> ouvert du{" "}
                        <strong className="font-mono-num">{replacementData.cutover_date}</strong> au{" "}
                        <strong className="font-mono-num">{replacementData.end_date}</strong> (
                        {Math.round(replacementData.allocated_fte * 100)}% FTE).{" "}
                        {replacementData.outgoing_person_name && (
                          <span>
                            Passé de <strong>{replacementData.outgoing_person_name}</strong> figé en{" "}
                            <code>completed</code>.
                          </span>
                        )}
                      </div>
                    ) : loadingReplacement ? (
                      <div className="mt-2 inline-flex items-center gap-2 text-[12.5px] text-[#6C6962]">
                        <Loader2 className="h-4 w-4 animate-spin" />
                        Recherche des remplaçants disponibles...
                      </div>
                    ) : null}
                  </div>

                  {replacementData && replacementData.candidates.length > 0 && (
                    <div className="space-y-2">
                      {replacementData.candidates.slice(0, 8).map((c) => (
                        <div
                          key={c.person_id}
                          className="flex items-center justify-between gap-3 rounded-xl border border-[#E6E2D8] bg-white p-3"
                        >
                          <div>
                            <div className="flex items-center gap-2">
                              <strong className="text-[13.5px]">{c.full_name}</strong>
                              <span className="font-mono-num rounded-full bg-[#ECFDF5] px-2 py-0.5 text-[10.5px] font-semibold text-[#047857]">
                                {Math.round(c.fit_score)}/100
                              </span>
                            </div>
                            <div className="text-[12px] text-[#6C6962]">
                              {c.role_title} · {c.city} ({c.region}) · Libre{" "}
                              {Math.round(c.min_free_fte * 100)}% FTE
                            </div>
                          </div>
                          <button
                            type="button"
                            disabled={busyAction === c.person_id}
                            onClick={() => handleAssignReplacement(c.person_id, c.full_name)}
                            className="inline-flex items-center gap-1 rounded-lg bg-[#FA500F] px-3 py-1.5 text-[12px] font-semibold text-white hover:bg-[#D93F06] disabled:opacity-50"
                          >
                            {busyAction === c.person_id && (
                              <Loader2 className="h-3.5 w-3.5 animate-spin" />
                            )}
                            Assigner 1-clic
                          </button>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {/* ACTIVE PROPOSED OR CONFIRMED PLAN */}
              {activePlan && (request.status === "proposed" || request.status === "confirmed") && (
                <div className="rounded-2xl border border-[#D2CDC0] bg-[#FAF9F5] p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <div className="font-mono-num text-[10.5px] font-semibold uppercase text-[#6C6962]">
                        Plan actif · {activePlan.strategy}
                      </div>
                      <h3 className="font-display text-[15px] font-bold text-[#141413]">
                        {activePlan.title}
                      </h3>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <StatusPill
                        status={activePlan.al_approval_status}
                        label={`AL: ${activePlan.al_approval_status}`}
                      />
                      <span className="font-mono-num rounded-full bg-[#ECFDF5] px-2 py-0.5 text-[10.5px] font-semibold text-[#047857]">
                        {Math.round(activePlan.fit_score)}/100
                      </span>
                    </div>
                  </div>
                  <p className="mt-1.5 text-[12.5px] text-[#383733]">{activePlan.rationale_md}</p>

                  <div className="mt-3 space-y-2">
                    {activeAllocs.map((a) => (
                      <div
                        key={a.id}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[#E6E2D8] bg-white px-3 py-2 text-[12.5px]"
                      >
                        <div>
                          <strong>{a.person_name}</strong>
                          <span className="ml-2 text-[#6C6962]">
                            Slot #{a.slot_index} · {a.role_in_slot}
                          </span>
                        </div>
                        <div className="flex items-center gap-2">
                          <span className="font-mono-num text-[11px] text-[#6C6962]">
                            {a.start_date} → {a.end_date} ·{" "}
                            {request.kind === "workshop" && a.allocated_fte === 0
                              ? `Workshop ${a.adhoc_hours || request.adhoc_hours || 1}h`
                              : `${Math.round(a.allocated_fte * 100)}%`}
                          </span>
                          <StatusPill status={a.staff_approval_status} />
                        </div>
                      </div>
                    ))}
                  </div>

                  {request.status === "proposed" && (
                    <div className="mt-4 space-y-2.5 border-t border-[#E6E2D8] pt-3">
                      {activePlan.al_approval_status === "draft" ? (
                        <div className="rounded-xl border border-[#FDE68A] bg-[#FFFBEB] px-3 py-2 text-[12px] text-[#92400E]">
                          <strong>Étape 1/2 — Check-in Specialists en cours :</strong> l&apos;Account
                          Lead sera notifié automatiquement dès que toute l&apos;équipe aura accepté.
                        </div>
                      ) : activePlan.al_approval_status === "sent_to_al" ? (
                        <div className="rounded-xl border border-[#A7F3D0] bg-[#ECFDF5] px-3 py-2 text-[12px] text-[#047857]">
                          <strong>
                            Étape 2/2 — {allStaffApproved ? "Équipe 100 % OK ✓ · " : ""}En attente du Go
                            Account Lead :
                          </strong>{" "}
                          la mission se confirmera automatiquement dès son accord.
                        </div>
                      ) : null}

                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <button
                          type="button"
                          disabled={busyAction === "withdraw"}
                          onClick={() => handleWithdraw(activePlan.id)}
                          className="inline-flex items-center gap-1.5 rounded-xl border border-[#E6E2D8] bg-white px-3.5 py-1.5 text-[12px] font-semibold text-[#383733] hover:bg-[#F6F4EE]"
                        >
                          <Undo2 className="h-3.5 w-3.5" />
                          Retirer la proposition
                        </button>

                        <button
                          type="button"
                          disabled={busyAction === "confirm"}
                          onClick={() => handleConfirm(activePlan.id, !allStaffApproved)}
                          className="inline-flex items-center gap-1.5 rounded-xl border border-[#D2CDC0] bg-white px-3 py-1.5 text-[11.5px] font-semibold text-[#6C6962] transition hover:border-[#059669] hover:text-[#047857] disabled:opacity-45"
                          title="Override Staffing Manager : confirme directement sans attendre les validations restantes"
                        >
                          {busyAction === "confirm" ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <Check className="h-3.5 w-3.5" />
                          )}
                          Forcer confirmation (override SM)
                        </button>
                      </div>
                    </div>
                  )}

                  {request.status === "confirmed" && (
                    <div className="mt-3.5 flex items-center justify-between border-t border-[#E6E2D8] pt-3">
                      <span className="text-[12px] text-[#059669] font-medium">
                        ✓ Mission confirmée et réservée dans le planning
                      </span>
                      <button
                        type="button"
                        onClick={() => runScanPlans(true)}
                        className="inline-flex items-center gap-1 rounded-lg border border-[#E6E2D8] bg-white px-2.5 py-1 text-[11.5px] font-semibold text-[#141413] hover:border-[#FA500F]"
                      >
                        <RefreshCw className="h-3 w-3" />
                        Scanner upgrade pré-kickoff
                      </button>
                    </div>
                  )}
                </div>
              )}

              {/* COMPUTED PLANS A / B WITH MINI-GANTT */}
              {request.status !== "partial" && (
                <div className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="text-[13px] font-bold text-[#141413]">
                      Options Matching & Plans A / B (420+ profils)
                    </h3>
                    <div className="flex items-center gap-3">
                      <label className="flex cursor-pointer items-center gap-1.5 text-[11.5px] text-[#6C6962]">
                        <input
                          type="checkbox"
                          checked={probeAlParallel}
                          onChange={(e) => setProbeAlParallel(e.target.checked)}
                          className="accent-[#FA500F]"
                        />
                        Sonder l&apos;AL en parallèle
                      </label>
                      <button
                        type="button"
                        disabled={loadingPlans}
                        onClick={() => runScanPlans(false)}
                        className="inline-flex items-center gap-1 rounded-lg border border-[#E6E2D8] bg-white px-2.5 py-1 text-[11.5px] font-semibold text-[#141413] hover:bg-[#F6F4EE]"
                      >
                        <RefreshCw className={`h-3 w-3 ${loadingPlans ? "animate-spin" : ""}`} />
                        Recalculer
                      </button>
                    </div>
                  </div>

                  {loadingPlans && (
                    <div className="flex items-center gap-2 rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] p-4 text-[13px] text-[#6C6962]">
                      <Loader2 className="h-4 w-4 animate-spin text-[#FA500F]" />
                      Calcul des Plans A / B1 Relais / B2 Advisor / B3 Décalage...
                    </div>
                  )}

                  {plansData?.excluded_declined_names &&
                    plansData.excluded_declined_names.length > 0 && (
                      <div className="text-[12px] text-[#6C6962]">
                        Profils exclus (déclin préalable) :{" "}
                        <strong>{plansData.excluded_declined_names.join(", ")}</strong>
                      </div>
                    )}

                  {plansData?.is_unfilled && (
                    <div className="rounded-xl border border-rose-200 bg-[#FFF1F2] p-4">
                      <div className="flex items-start gap-2.5">
                        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-[#E11D48]" />
                        <div className="flex-1">
                          <div className="text-[13px] font-bold text-[#881337]">
                            Aucune couverture interne viable (Unfilled)
                          </div>
                          <p className="mt-1 text-[12px] text-[#9F1239]">
                            {plansData.unfilled_reason || "0% couverture interne disponible."}
                          </p>
                          <button
                            type="button"
                            disabled={busyAction === "escalate"}
                            onClick={handleEscalate}
                            className="mt-3 rounded-lg bg-[#E11D48] px-3.5 py-1.5 text-[12px] font-semibold text-white hover:bg-[#BE123C]"
                          >
                            Escalader à Leadership (Alerte) →
                          </button>
                        </div>
                      </div>
                    </div>
                  )}

                  {plansData?.plans.map((plan, idx) => (
                    <div
                      key={plan.plan_id}
                      className={`rounded-2xl border p-4 ${
                        idx === 0
                          ? "border-[#FA500F] bg-[#FFFCFA]"
                          : "border-[#E6E2D8] bg-white"
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div>
                          <div
                            className={`font-mono-num text-[10.5px] font-bold uppercase ${
                              idx === 0 ? "text-[#FA500F]" : "text-[#6C6962]"
                            }`}
                          >
                            {plan.strategy.replace(/_/g, " ")} {idx === 0 ? "· RECOMMANDÉ" : ""}
                          </div>
                          <div className="text-[14px] font-bold text-[#141413]">{plan.title}</div>
                        </div>
                        <span className="font-mono-num rounded-full bg-[#ECFDF5] px-2.5 py-0.5 text-[11px] font-semibold text-[#047857]">
                          {Math.round(plan.fit_score)} / 100
                        </span>
                      </div>

                      {/* Mini-Gantt */}
                      <div className="my-3 rounded-xl border border-[#E6E2D8] bg-[#F6F4EE] p-3">
                        <div className="font-mono-num mb-2 flex items-center justify-between text-[10px] text-[#6C6962]">
                          <span>{plan.proposed_start_date}</span>
                          {plan.overlap_working_days > 0 && (
                            <span className="font-semibold text-[#FA500F]">
                              Overlap passation : {plan.overlap_working_days}j ouvrés
                            </span>
                          )}
                          <span>{plan.proposed_end_date}</span>
                        </div>
                        <div className="space-y-1.5">
                          {plan.slots.map((slot, sIdx) => {
                            const { leftPct, widthPct } = slotBarPosition(
                              plan.proposed_start_date,
                              plan.proposed_end_date,
                              slot.start_date,
                              slot.end_date
                            );
                            return (
                              <div
                                key={`${slot.person_id}-${sIdx}`}
                                className="grid grid-cols-[125px_1fr] items-center gap-2 text-[11.5px]"
                              >
                                <span className="truncate font-medium text-[#141413]">
                                  S{slot.slot_index} · {slot.person_name}
                                </span>
                                <div className="relative h-5 rounded-md bg-[#EAE7DF]">
                                  <div
                                    className={`absolute inset-y-0.5 flex items-center overflow-hidden rounded px-1.5 text-[10px] font-semibold text-white ${barColorForRole(
                                      slot.role_in_slot
                                    )}`}
                                    style={{ left: `${leftPct}%`, width: `${widthPct}%` }}
                                  >
                                    <span className="truncate">
                                      {request.kind === "workshop" && slot.allocated_fte === 0
                                        ? `Workshop ${slot.adhoc_hours || request.adhoc_hours || 1}h`
                                        : `${Math.round(slot.allocated_fte * 100)}%`}
                                      {slot.role_in_slot !== "primary"
                                        ? ` · ${slot.role_in_slot.replace("relay_", "")}`
                                        : ""}
                                    </span>
                                  </div>
                                </div>
                              </div>
                            );
                          })}
                        </div>
                      </div>

                      <p className="text-[12px] text-[#383733]">{plan.rationale_md}</p>

                      {(plan.warnings.length > 0 || plan.cons.length > 0) && (
                        <div className="mt-2 flex flex-wrap gap-1.5">
                          {[...plan.cons, ...plan.warnings].slice(0, 3).map((w, wi) => (
                            <span
                              key={wi}
                              className="rounded-md bg-[#FEF3C7] px-2 py-0.5 text-[11px] text-[#92400E]"
                            >
                              {w}
                            </span>
                          ))}
                        </div>
                      )}

                      <div className="mt-3 flex items-center justify-between gap-2">
                        <span className="font-mono-num text-[11px] text-[#6C6962]">
                          {plan.meets_original_deadline
                            ? "✓ Tient la fenêtre client"
                            : "⏱ Fenêtre décalée"}
                          {plan.handover_fte_overhead_first_month > 0
                            ? ` · +${plan.handover_fte_overhead_first_month} FTE overlap`
                            : ""}
                        </span>
                        <button
                          type="button"
                          disabled={busyAction === plan.plan_id}
                          onClick={() => handlePropose(plan)}
                          className={`inline-flex items-center gap-1.5 rounded-xl px-3.5 py-1.5 text-[12px] font-semibold transition disabled:opacity-50 ${
                            idx === 0
                              ? "bg-[#FA500F] text-white hover:bg-[#D93F06]"
                              : "border border-[#E6E2D8] bg-white text-[#141413] hover:bg-[#F6F4EE]"
                          }`}
                        >
                          {busyAction === plan.plan_id ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <Send className="h-3.5 w-3.5" />
                          )}
                          {probeAlParallel ? "Proposer (Staff + AL)" : "Envoyer aux Specialists"}
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {tab === "patch" && (
            <div className="space-y-3.5">
              {request.status === "confirmed" ? (
                <div className="rounded-2xl border border-amber-300 bg-[#FFFBEB] p-4 text-[13px] text-[#92400E]">
                  <div className="font-bold">
                    Demande déjà confirmée — édition directe verrouillée
                  </div>
                  <p className="mt-1 text-[12.5px]">
                    Pour modifier dates, charge, mode ou profil sans casser l&apos;historique
                    confirmé, utilise l&apos;onglet <strong>Changement de plan</strong>.
                  </p>
                  <button
                    type="button"
                    onClick={() => setTab("t2")}
                    className="mt-3 inline-flex items-center gap-1.5 rounded-xl bg-[#FA500F] px-3.5 py-1.5 text-[12px] font-semibold text-white hover:bg-[#D93F06]"
                  >
                    <Zap className="h-3.5 w-3.5" />
                    Ouvrir Changement de plan →
                  </button>
                </div>
              ) : (
                <>
                  <p className="text-[12.5px] text-[#6C6962]">
                    Édition directe de la fiche — recalcule automatiquement la complétude et retire
                    les plans devenus obsolètes si nécessaire.
                  </p>

                  <div>
                    <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
                      Client
                    </label>
                    <input
                      value={pCustomer}
                      onChange={(e) => {
                        setIsPatchDirty(true);
                        setPCustomer(e.target.value);
                      }}
                      className="w-full rounded-lg border border-[#E6E2D8] px-3 py-2 text-[13px] outline-none focus:border-[#FA500F]"
                    />
                  </div>

                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
                        Date début
                      </label>
                      <input
                        type="date"
                        value={pStart}
                        onChange={(e) => {
                          setIsPatchDirty(true);
                          setPStart(e.target.value);
                        }}
                        className="font-mono-num w-full rounded-lg border border-[#E6E2D8] px-3 py-2 text-[13px] outline-none focus:border-[#FA500F]"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
                        Date fin
                      </label>
                      <input
                        type="date"
                        value={pEnd}
                        onChange={(e) => {
                          setIsPatchDirty(true);
                          setPEnd(e.target.value);
                        }}
                        className="font-mono-num w-full rounded-lg border border-[#E6E2D8] px-3 py-2 text-[13px] outline-none focus:border-[#FA500F]"
                      />
                    </div>
                  </div>

                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
                        Effectif (Headcount)
                      </label>
                      <input
                        type="number"
                        min={1}
                        value={pHc}
                        onChange={(e) => {
                          setIsPatchDirty(true);
                          setPHc(Math.max(1, Number(e.target.value)));
                        }}
                        className="font-mono-num w-full rounded-lg border border-[#E6E2D8] px-3 py-2 text-[13px] outline-none focus:border-[#FA500F]"
                      />
                    </div>
                    {request.kind === "workshop" ? (
                      <div>
                        <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
                          Durée Workshop (heures)
                        </label>
                        <input
                          type="number"
                          step={0.5}
                          min={0.5}
                          max={8}
                          value={pAdhocHours}
                          onChange={(e) => {
                            setIsPatchDirty(true);
                            setPAdhocHours(Number(e.target.value));
                          }}
                          className="font-mono-num w-full rounded-lg border border-[#E6E2D8] px-3 py-2 text-[13px] outline-none focus:border-[#FA500F]"
                        />
                      </div>
                    ) : (
                      <div>
                        <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
                          FTE par poste
                        </label>
                        <input
                          type="number"
                          step={0.1}
                          min={0}
                          max={1}
                          value={pFte}
                          onChange={(e) => {
                            setIsPatchDirty(true);
                            setPFte(Number(e.target.value));
                          }}
                          className="font-mono-num w-full rounded-lg border border-[#E6E2D8] px-3 py-2 text-[13px] outline-none focus:border-[#FA500F]"
                        />
                      </div>
                    )}
                  </div>

                  <div className="grid grid-cols-3 gap-3">
                    <div>
                      <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
                        Région
                      </label>
                      <select
                        value={pRegion}
                        onChange={(e) => {
                          setIsPatchDirty(true);
                          setPRegion(e.target.value);
                        }}
                        className="w-full rounded-lg border border-[#E6E2D8] px-2.5 py-2 text-[13px] outline-none focus:border-[#FA500F]"
                      >
                        <option value="">—</option>
                        {["EMEA", "NA", "APAC", "LATAM", "GLOBAL"].map((rg) => (
                          <option key={rg} value={rg}>
                            {rg}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
                        Mode
                      </label>
                      <select
                        value={pMode}
                        onChange={(e) => {
                          setIsPatchDirty(true);
                          setPMode(e.target.value);
                        }}
                        className="w-full rounded-lg border border-[#E6E2D8] px-2.5 py-2 text-[13px] outline-none focus:border-[#FA500F]"
                      >
                        <option value="">—</option>
                        <option value="remote_ok">Remote OK</option>
                        <option value="hybrid">Hybride</option>
                        <option value="hard_onsite">Sur site</option>
                      </select>
                    </div>
                    <div>
                      <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
                        Ville
                      </label>
                      <input
                        value={pMode === "remote_ok" ? "" : pCity}
                        disabled={pMode === "remote_ok"}
                        onChange={(e) => {
                          setIsPatchDirty(true);
                          setPCity(e.target.value);
                        }}
                        placeholder="Paris, Berlin..."
                        className="w-full rounded-lg border border-[#E6E2D8] px-3 py-2 text-[13px] outline-none focus:border-[#FA500F] disabled:opacity-50"
                      />
                    </div>
                  </div>

                  <div>
                    <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
                      Skills canoniques
                    </label>
                    <div className="flex flex-wrap items-center gap-1.5 rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] p-2.5">
                      {pSkills.map((sk) => (
                        <span
                          key={sk}
                          className="font-mono-num inline-flex items-center gap-1 rounded-md border border-[#D2CDC0] bg-white px-2 py-0.5 text-[11px]"
                        >
                          {sk}
                          <button
                            type="button"
                            onClick={() => {
                              setIsPatchDirty(true);
                              setPSkills(pSkills.filter((s) => s !== sk));
                            }}
                            className="text-[#6C6962] hover:text-[#E11D48]"
                          >
                            ×
                          </button>
                        </span>
                      ))}
                      <select
                        value=""
                        onChange={(e) => {
                          if (e.target.value) {
                            setIsPatchDirty(true);
                            setPSkills([...pSkills, e.target.value]);
                          }
                        }}
                        className="font-mono-num rounded-md border border-dashed border-[#D2CDC0] bg-transparent px-2 py-0.5 text-[11px] font-medium text-[#FA500F] outline-none"
                      >
                        <option value="">+ Skill</option>
                        {availableSkills.map((s) => (
                          <option key={s.slug} value={s.slug}>
                            {s.display_name} ({s.slug})
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>

                  <div className="flex justify-end gap-2 pt-2">
                    <button
                      type="button"
                      onClick={onClose}
                      className="rounded-xl border border-[#E6E2D8] bg-white px-3.5 py-2 text-[12.5px] font-semibold text-[#383733]"
                    >
                      Fermer
                    </button>
                    <button
                      type="button"
                      disabled={busyAction === "patch"}
                      onClick={handleSavePatch}
                      className="inline-flex items-center gap-1.5 rounded-xl bg-[#FA500F] px-4 py-2 text-[12.5px] font-semibold text-white hover:bg-[#D93F06] disabled:opacity-50"
                    >
                      {busyAction === "patch" && <Loader2 className="h-4 w-4 animate-spin" />}
                      Enregistrer les modifications
                    </button>
                  </div>
                </>
              )}
            </div>
          )}

          {tab === "t2" && (
            <div className="space-y-4">
              <p className="text-[12.5px] text-[#6C6962]">
                Instruction en langage naturel pour ajuster le staffing en cours tout en préservant
                l&apos;historique déjà réalisé.
              </p>

              <div className="flex flex-wrap gap-1.5">
                {[
                  "Le client décale le démarrage de 2 semaines — vérifie si un upgrade zéro-relais est dispo",
                  "Réduis la charge à 50% FTE à partir de lundi prochain",
                  "Le client annule la mission",
                ].map((preset, i) => (
                  <button
                    key={i}
                    type="button"
                    onClick={() => setT2Input(preset)}
                    className="rounded-full border border-[#F3D4C5] bg-[#FFF9F6] px-2.5 py-1 text-[11px] text-[#9A3412] hover:bg-[#FFF1EB]"
                  >
                    ✦ {preset}
                  </button>
                ))}
              </div>

              <textarea
                rows={4}
                value={t2Input}
                onChange={(e) => setT2Input(e.target.value)}
                placeholder="Ex: Claire n'est plus disponible à partir du 6 avril, lance un remplacement sur son slot sans toucher au slot 1..."
                className="w-full rounded-xl border border-[#E6E2D8] p-3 text-[13px] outline-none focus:border-[#FA500F]"
              />

              <div className="flex justify-end">
                <button
                  type="button"
                  disabled={busyAction === "t2" || !t2Input.trim()}
                  onClick={handleApplyT2}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-[#FA500F] px-4 py-2 text-[12.5px] font-semibold text-white hover:bg-[#D93F06] disabled:opacity-50"
                >
                  {busyAction === "t2" ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Zap className="h-4 w-4" />
                  )}
                  Appliquer le changement
                </button>
              </div>

              {t2Result && (() => {
                const ev = t2Result.evaluated;
                const applied = t2Result.applied;
                const actions = (ev.actions || []) as unknown as Array<Record<string, unknown>>;
                const warnings = Array.isArray((ev as unknown as { warnings?: string[] }).warnings)
                  ? ((ev as unknown as { warnings?: string[] }).warnings as string[])
                  : [];
                const clarification = ev.clarification_question || null;
                const assistantReply = ev.assistant_reply || null;
                const intent = ev.intent || "change_of_plan";
                const regime = ev.timing_regime || "—";
                const cutover = ev.cutover_date || "immédiat";
                const isApplied = Boolean(applied?.applied === true);

                const formatActionDetails = (act: Record<string, unknown>): string => {
                  const detailKeys = [
                    "target_person_name",
                    "target_req_id",
                    "effective_date",
                    "cutover_date",
                    "new_start_date",
                    "new_end_date",
                    "new_fte",
                    "new_headcount",
                    "new_work_mode",
                    "new_city",
                    "new_kind",
                    "new_adhoc_hours",
                    "new_contract_value_usd",
                    "new_exclusive_focus",
                    "replaced_job_slug",
                  ];
                  const parts: string[] = [];
                  for (const k of detailKeys) {
                    const v = act[k];
                    if (v !== null && v !== undefined && v !== "") {
                      parts.push(`${k.replace(/^new_|^target_/, "")}=${String(v)}`);
                    }
                  }
                  for (const listKey of ["added_skills", "removed_skills", "replaced_skills"]) {
                    const arr = act[listKey];
                    if (Array.isArray(arr) && arr.length > 0) {
                      parts.push(`${listKey}=${arr.join(",")}`);
                    }
                  }
                  return parts.join(" · ");
                };

                return (
                  <div className="space-y-3 rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] p-3.5 text-[12.5px]">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span
                        className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                          isApplied
                            ? "bg-[#ECFDF5] text-[#047857]"
                            : "bg-[#FFFBEB] text-[#B45309]"
                        }`}
                      >
                        {isApplied ? "✓ Changement appliqué" : "⏳ Clarification / Sans mutation"}
                      </span>
                      <span className="font-mono-num text-[11px] text-[#6C6962]">
                        {intent} · {regime} · cutover {cutover}
                      </span>
                    </div>

                    {(clarification || assistantReply) && (
                      <div className="rounded-lg border border-[#FDE68A] bg-[#FFFBEB] px-3 py-2 text-[12px] text-[#92400E]">
                        {clarification || assistantReply}
                      </div>
                    )}

                    {actions.length > 0 && (
                      <div className="space-y-1">
                        <div className="text-[11px] font-semibold uppercase tracking-wide text-[#6C6962]">
                          Actions extraites ({actions.length})
                        </div>
                        <ul className="space-y-1">
                          {actions.map((act, idx) => (
                            <li
                              key={idx}
                              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[#E6E2D8] bg-white px-2.5 py-1.5 text-[12px]"
                            >
                              <span className="font-mono-num font-semibold text-[#141413]">
                                {String(act.action_type || "action")}
                              </span>
                              <span className="truncate text-[11.5px] text-[#6C6962]">
                                {formatActionDetails(act)}
                              </span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}

                    {warnings.length > 0 && (
                      <div className="space-y-1 rounded-lg border border-[#FDE68A] bg-[#FFFBEB] p-2.5 text-[11.5px] text-[#92400E]">
                        {warnings.map((w, idx) => (
                          <div key={idx}>⚠️ {w}</div>
                        ))}
                      </div>
                    )}

                    <details className="text-[11px] text-[#6C6962]">
                      <summary className="cursor-pointer select-none font-medium hover:text-[#141413]">
                        Voir la trace JSON brute
                      </summary>
                      <pre className="font-mono-num mt-2 max-h-56 overflow-auto rounded-lg border border-[#E6E2D8] bg-white p-2.5 text-[10.5px] text-[#383733]">
                        {JSON.stringify(t2Result, null, 2)}
                      </pre>
                    </details>
                  </div>
                );
              })()}
            </div>
          )}

          {tab === "briefs" && (
            <div className="space-y-3.5">
              <div className="flex items-center justify-between gap-2">
                <div className="inline-flex rounded-lg border border-[#E6E2D8] bg-[#F3F1EA] p-0.5">
                  {(["fr", "en"] as const).map((l) => (
                    <button
                      key={l}
                      type="button"
                      onClick={() => setBriefLang(l)}
                      className={`rounded-md px-2.5 py-1 text-[11px] font-semibold uppercase ${
                        briefLang === l ? "bg-white text-[#141413] shadow-xs" : "text-[#6C6962]"
                      }`}
                    >
                      {l}
                    </button>
                  ))}
                </div>
                <button
                  type="button"
                  disabled={busyAction === "briefs"}
                  onClick={handleGenerateBriefs}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-[#141413] px-3.5 py-1.5 text-[12px] font-semibold text-white hover:bg-[#FA500F] disabled:opacity-50"
                >
                  {busyAction === "briefs" ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Sparkles className="h-3.5 w-3.5" />
                  )}
                  Générer / Rafraîchir les briefs
                </button>
              </div>

              {(project.briefs || []).length === 0 ? (
                <div className="rounded-xl border border-dashed border-[#E6E2D8] p-6 text-center text-[12.5px] text-[#6C6962]">
                  Aucun brief encore généré pour {project.customer_name}.
                </div>
              ) : (
                project.briefs.map((b) => (
                  <div
                    key={b.id}
                    className="rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] p-3.5"
                  >
                    <div className="mb-2 flex items-center justify-between gap-2">
                      <span className="text-[12.5px] font-bold text-[#141413]">
                        {b.recipient_role}
                        {b.recipient_name ? ` — ${b.recipient_name}` : ""}
                      </span>
                      <span
                        className={`font-mono-num rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                          b.audience_visibility === "external_safe"
                            ? "bg-[#ECFDF5] text-[#047857]"
                            : "bg-[#EFF6FF] text-[#1D4ED8]"
                        }`}
                      >
                        {b.audience_visibility}
                      </span>
                    </div>
                    <div className="whitespace-pre-wrap text-[12.5px] leading-relaxed text-[#383733]">
                      {b.content_md}
                    </div>
                  </div>
                ))
              )}
            </div>
          )}
        </div>
      </aside>
    </>
  );
}

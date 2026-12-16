import { useEffect, useState } from "react";
import { X } from "lucide-react";
import { api } from "../../api/client";
import type {
  ComputedPlanOption,
  PlansResponse,
  ProjectQueueItem,
  ReplacementCandidatesResponse,
  RequestItem,
  TaxonomySkill,
} from "../../types";
import { StatusPill } from "../ui/StatusPill";
import { BriefsTab } from "./request-drawer/BriefsTab";
import { CutoverTab } from "./request-drawer/CutoverTab";
import { PatchTab } from "./request-drawer/PatchTab";
import { PlansTab } from "./request-drawer/PlansTab";
import { MissingFields } from "./request-drawer/MissingFields";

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

  useEffect(() => {
    setTab(initialTab);
  }, [initialTab, request?.id]);

  // Reset cached plans/replacement previews ONLY when switching to a different request
  useEffect(() => {
    setPlansData(null);
    setReplacementData(null);
  }, [request?.id]);

  // Fetch plans / replacement candidates when request status or criteria change
  useEffect(() => {
    if (!project || !request) return;
    let cancelled = false;
    if (request.status === "partial") {
      setLoadingReplacement(true);
      api
        .getReplacementCandidates(request.id)
        .then((d) => {
          if (!cancelled) setReplacementData(d);
        })
        .catch((err) => {
          if (!cancelled)
            onToast(err instanceof Error ? err.message : "Erreur chargement remplaçants", "error");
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
          if (!cancelled)
            onToast(err instanceof Error ? err.message : "Erreur chargement plans", "error");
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
      onToast(`${fullName} affecté(e) par dérogation au poste #${replacementData.slot_index}.`);
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur assignation", "error");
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
          {request.status === "needs_info" && (tab === "plans" || tab === "patch") && (
            <MissingFields fields={request.missing_blocking_fields}
              onEdit={tab === "plans" ? () => setTab("patch") : undefined} />
          )}
          {tab === "plans" && request.status !== "needs_info" && (
            <PlansTab
              request={request}
              activePlan={activePlan}
              activeAllocs={activeAllocs}
              allStaffApproved={allStaffApproved}
              plansData={plansData}
              loadingPlans={loadingPlans}
              replacementData={replacementData}
              loadingReplacement={loadingReplacement}
              busyAction={busyAction}
              probeAlParallel={probeAlParallel}
              onProbeAlParallelChange={setProbeAlParallel}
              onScanPlans={runScanPlans}
              onPropose={handlePropose}
              onConfirm={handleConfirm}
              onWithdraw={handleWithdraw}
              onEscalate={handleEscalate}
              onAssignReplacement={handleAssignReplacement}
            />
          )}

          {tab === "patch" && (
            <PatchTab
              project={project}
              request={request}
              skillsCatalog={skillsCatalog}
              onClose={onClose}
              onOpenCutoverTab={() => setTab("t2")}
              onRefreshAll={onRefreshAll}
              onToast={onToast}
            />
          )}

          {tab === "t2" && (
            <CutoverTab
              projectId={project.id}
              requestId={request.id}
              onRefreshAll={onRefreshAll}
              onToast={onToast}
            />
          )}

          {tab === "briefs" && (
            <BriefsTab project={project} onRefreshAll={onRefreshAll} onToast={onToast} />
          )}
        </div>
      </aside>
    </>
  );
}

import { useState } from "react";
import { Check, Loader2, X } from "lucide-react";
import { api } from "../../api/client";
import type { PlanRecord, ProjectQueueItem, RequestItem } from "../../types";
import { StatusPill } from "../ui/StatusPill";

interface ApprovalsViewProps {
  projects: ProjectQueueItem[];
  onRefreshAll: () => void;
  onToast: (text: string, kind?: "ok" | "error") => void;
}

export function ApprovalsView({ projects, onRefreshAll, onToast }: ApprovalsViewProps) {
  const [busyPlanId, setBusyPlanId] = useState<string | null>(null);
  const [rejectReasonByPlan, setRejectReasonByPlan] = useState<Record<string, string>>({});
  const [openRejectId, setOpenRejectId] = useState<string | null>(null);

  const pendingItems: { project: ProjectQueueItem; request: RequestItem; plan: PlanRecord }[] = [];
  for (const project of projects) {
    if (project.commercial_stage === "cancelled") continue;
    for (const request of project.requests) {
      if (request.status === "cancelled") continue;
      for (const plan of request.plans || []) {
        if (plan.al_approval_status === "sent_to_al") {
          pendingItems.push({ project, request, plan });
        }
      }
    }
  }

  const handleDecision = async (planId: string, decision: "approved" | "rejected") => {
    setBusyPlanId(planId);
    try {
      const res = await api.decidePlanByAL(
        planId,
        decision,
        decision === "rejected" ? rejectReasonByPlan[planId]?.trim() || "Plan refusé par l'AL" : undefined
      );
      setOpenRejectId(null);
      if (decision === "approved") {
        if (res.auto_confirmed) {
          onToast("🎉 Staffing confirmé ! Équipe verrouillée et briefs en cours de génération.");
        } else if (res.auto_confirm_error) {
          onToast(`Approuvé par AL, mais confirmation bloquée : ${res.auto_confirm_error}`, "error");
        } else {
          onToast("Plan approuvé — confirmera automatiquement dès l'accord du dernier specialist !");
        }
      } else {
        onToast("Plan refusé — motif renvoyé au Staffing Manager.");
      }
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur décision AL", "error");
    } finally {
      setBusyPlanId(null);
    }
  };

  if (pendingItems.length === 0) {
    return (
      <div className="max-w-2xl rounded-2xl border border-[#E6E2D8] bg-white p-8 text-center">
        <div className="font-display text-[16px] font-bold text-[#141413]">
          Aucun plan en attente de validation
        </div>
        <p className="mt-1.5 text-[13px] text-[#6C6962]">
          Dès que Sarah Vance (Staffing Manager) propose un Plan A ou Plan B sur l&apos;un de tes
          dossiers, il apparaîtra ici en temps réel via SSE.
        </p>
      </div>
    );
  }

  return (
    <div className="max-w-4xl space-y-4">
      {pendingItems.map(({ project, request, plan }) => {
        const planAllocs = (request.allocations || []).filter((a) => a.plan_id === plan.id);
        const isBusy = busyPlanId === plan.id;
        return (
          <article
            key={plan.id}
            className="rounded-2xl border border-[#FA500F]/50 bg-white p-5 shadow-sm"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <StatusPill status="sent_to_al" label={`VALIDATION AL · ${plan.strategy.toUpperCase()}`} />
                <span className="font-mono-num text-[11.5px] text-[#6C6962]">
                  {plan.proposed_start_date || request.start_date} →{" "}
                  {plan.proposed_end_date || request.end_date}
                </span>
              </div>
              <span className="font-mono-num rounded-full bg-[#ECFDF5] px-2.5 py-0.5 text-[11px] font-semibold text-[#047857]">
                Fit {Math.round(plan.fit_score)} / 100
              </span>
            </div>

            <h3 className="font-display mt-2.5 text-[17px] font-bold text-[#141413]">
              {project.customer_name} — {plan.title}
            </h3>
            <p className="mt-1 text-[13px] leading-relaxed text-[#383733]">
              {plan.rationale_md ||
                `Équipe confirmée disponible pour ${project.customer_name} (${planAllocs.length} intervenant${planAllocs.length > 1 ? "s" : ""} sur la période demandée).`}
            </p>

            {planAllocs.length > 0 && (
              <div className="mt-3.5 grid gap-2 rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] p-3">
                {planAllocs.map((a) => (
                  <div
                    key={a.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-white px-3 py-2 text-[12.5px] border border-[#E6E2D8]"
                  >
                    <div>
                      <span className="font-semibold text-[#141413]">{a.person_name}</span>
                      <span className="ml-2 text-[#6C6962]">
                        Slot #{a.slot_index} · {a.role_in_slot}
                      </span>
                      {a.is_handover_overlap && (
                        <span className="font-mono-num ml-2 rounded bg-[#FFF1EB] px-1.5 py-0.5 text-[10px] font-semibold text-[#C23B07]">
                          OVERLAP PASSATION
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="font-mono-num text-[11.5px] text-[#6C6962]">
                        {a.start_date} → {a.end_date} ·{" "}
                        {request.kind === "workshop" && a.allocated_fte <= 0
                          ? `Workshop ${a.adhoc_hours || request.adhoc_hours || 1}h`
                          : `${Math.round(a.allocated_fte * 100)}% FTE`}
                      </span>
                      <StatusPill status={a.staff_approval_status} />
                    </div>
                  </div>
                ))}
              </div>
            )}

            {openRejectId === plan.id && (
              <div className="mt-3 flex flex-wrap items-center gap-2">
                <input
                  value={rejectReasonByPlan[plan.id] || ""}
                  onChange={(e) =>
                    setRejectReasonByPlan((prev) => ({ ...prev, [plan.id]: e.target.value }))
                  }
                  placeholder="Motif du refus (ex: Le client préfère décaler +2w sans relais)..."
                  className="flex-1 rounded-lg border border-[#E6E2D8] px-3 py-1.5 text-[12.5px] outline-none focus:border-[#FA500F]"
                />
                <button
                  type="button"
                  disabled={isBusy}
                  onClick={() => handleDecision(plan.id, "rejected")}
                  className="rounded-lg bg-[#E11D48] px-3 py-1.5 text-[12px] font-semibold text-white hover:bg-[#BE123C]"
                >
                  Confirmer refus
                </button>
              </div>
            )}

            <div className="mt-4 flex flex-wrap items-center gap-2.5">
              <button
                type="button"
                disabled={isBusy}
                onClick={() => handleDecision(plan.id, "approved")}
                className="inline-flex items-center gap-1.5 rounded-xl bg-[#FA500F] px-4 py-2 text-[12.5px] font-semibold text-white transition hover:bg-[#D93F06] disabled:opacity-50"
              >
                {isBusy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />}
                Approuver &amp; Confirmer
              </button>
              <button
                type="button"
                disabled={isBusy}
                onClick={() => setOpenRejectId(openRejectId === plan.id ? null : plan.id)}
                className="inline-flex items-center gap-1.5 rounded-xl border border-[#E6E2D8] bg-white px-4 py-2 text-[12.5px] font-semibold text-[#141413] hover:bg-[#F6F4EE]"
              >
                <X className="h-4 w-4" />
                Refuser avec motif
              </button>
            </div>
          </article>
        );
      })}
    </div>
  );
}

import { AlertTriangle, Check, Loader2, RefreshCw, Send, Undo2 } from "lucide-react";
import type {
  AllocationItem,
  ComputedPlanOption,
  PlanRecord,
  PlansResponse,
  ReplacementCandidatesResponse,
  RequestItem,
} from "../../../types";
import { StatusPill } from "../../ui/StatusPill";
import { barColorForRole, slotBarPosition } from "./ganttUtils";

interface PlansTabProps {
  request: RequestItem;
  activePlan: PlanRecord | null;
  activeAllocs: AllocationItem[];
  allStaffApproved: boolean;
  plansData: PlansResponse | null;
  loadingPlans: boolean;
  replacementData: ReplacementCandidatesResponse | null;
  loadingReplacement: boolean;
  busyAction: string | null;
  probeAlParallel: boolean;
  onProbeAlParallelChange: (checked: boolean) => void;
  onScanPlans: (upgrade?: boolean) => void;
  onPropose: (plan: ComputedPlanOption) => void;
  onConfirm: (planId: string, forceStaff?: boolean) => void;
  onWithdraw: (planId: string) => void;
  onEscalate: () => void;
  onAssignReplacement: (personId: string, fullName: string) => void;
}

export function PlansTab({
  request,
  activePlan,
  activeAllocs,
  allStaffApproved,
  plansData,
  loadingPlans,
  replacementData,
  loadingReplacement,
  busyAction,
  probeAlParallel,
  onProbeAlParallelChange,
  onScanPlans,
  onPropose,
  onConfirm,
  onWithdraw,
  onEscalate,
  onAssignReplacement,
}: PlansTabProps) {
  return (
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
          <strong>Collision R5 :</strong> {request.collision_superseded_notice.person_name} a été
          confirmé(e) sur <strong>{request.collision_superseded_notice.winner_customer}</strong>. Les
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
                {request.kind === "workshop" && replacementData.allocated_fte === 0
                  ? `${request.adhoc_hours} h`
                  : `${Math.round(replacementData.allocated_fte * 100)}% FTE`}).{" "}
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
              <p className="text-xs text-[#92400E]">
                Une affectation directe réserve le créneau sans accord préalable du spécialiste
                ni de l’Account Lead. Le journal indiquera une dérogation du Staffing Manager.
              </p>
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
                    onClick={() => onAssignReplacement(c.person_id, c.full_name)}
                    className="inline-flex items-center gap-1 rounded-lg bg-[#FA500F] px-3 py-1.5 text-[12px] font-semibold text-white hover:bg-[#D93F06] disabled:opacity-50"
                  >
                    {busyAction === c.person_id && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                    Affecter par dérogation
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
                  <strong>Étape 1/2 — Check-in Specialists en cours :</strong> l&apos;Account Lead
                  sera notifié automatiquement dès que toute l&apos;équipe aura accepté.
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
                  onClick={() => onWithdraw(activePlan.id)}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-[#E6E2D8] bg-white px-3.5 py-1.5 text-[12px] font-semibold text-[#383733] hover:bg-[#F6F4EE]"
                >
                  <Undo2 className="h-3.5 w-3.5" />
                  Retirer la proposition
                </button>

                <button
                  type="button"
                  disabled={busyAction === "confirm"}
                  onClick={() => onConfirm(activePlan.id, !allStaffApproved)}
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
              <span className="text-[12px] font-medium text-[#059669]">
                ✓ Mission confirmée et réservée dans le planning
              </span>
              <button
                type="button"
                onClick={() => onScanPlans(true)}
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
                  onChange={(e) => onProbeAlParallelChange(e.target.checked)}
                  className="accent-[#FA500F]"
                />
                Sonder l&apos;AL en parallèle
              </label>
              <button
                type="button"
                disabled={loadingPlans}
                onClick={() => onScanPlans(false)}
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

          {plansData?.excluded_declined_names && plansData.excluded_declined_names.length > 0 && (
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
                    onClick={onEscalate}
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
                idx === 0 ? "border-[#FA500F] bg-[#FFFCFA]" : "border-[#E6E2D8] bg-white"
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
                  {plan.meets_original_deadline ? "✓ Tient la fenêtre client" : "⏱ Fenêtre décalée"}
                  {plan.handover_fte_overhead_first_month > 0
                    ? ` · +${plan.handover_fte_overhead_first_month} FTE overlap`
                    : ""}
                </span>
                <button
                  type="button"
                  disabled={busyAction === plan.plan_id}
                  onClick={() => onPropose(plan)}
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
  );
}

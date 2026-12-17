import type { RequestItem } from "../types";

export const OFFER_STEPS = [
  { id: "qualification", label: "Qualification" },
  { id: "staffing", label: "Staffing" },
  { id: "team", label: "Équipe" },
  { id: "approval", label: "Validation" },
  { id: "confirmed", label: "Confirmé" },
] as const;

export type OfferBannerTone = "neutral" | "active" | "action" | "warning" | "danger" | "success";

export interface OfferStatusSummary {
  /** 0..4 index in OFFER_STEPS, or -1 for cancelled */
  activeStepIndex: number;
  allDone: boolean;
  tone: OfferBannerTone;
  headline: string;
  detail: string;
  showCompleteness: boolean;
  pendingPlanId: string | null;
  teamNames: string[];
}

const MISSING_FIELD_LABELS: Record<string, string> = {
  customer_name: "client",
  start_date: "date de début",
  end_date: "date de fin",
  workshop_datetime_iso: "créneau workshop",
  region: "région",
  work_mode: "mode de travail",
  city: "ville",
  skills: "compétences",
};

function formatMissingFields(missingFields: string[]): string {
  const unique = Array.from(new Set(missingFields));
  const labels = unique.map((f) => MISSING_FIELD_LABELS[f] ?? f.replace(/_/g, " "));
  return labels.length > 0 ? `Il manque : ${labels.join(", ")}` : "Champs requis à compléter";
}

function uniqueConfirmedNames(req: RequestItem): string[] {
  const seen = new Set<string>();
  const names: string[] = [];
  for (const a of req.allocations || []) {
    if (a.status !== "confirmed" && a.status !== "completed") continue;
    const name = (a.person_name || "").trim();
    if (name && !seen.has(name)) {
      seen.add(name);
      names.push(name);
    }
  }
  return names;
}

export function deriveOfferStatus(
  req: RequestItem | null,
  missingFields: string[] = [],
  hasExternalBrief = false
): OfferStatusSummary {
  if (!req) {
    return {
      activeStepIndex: 0,
      allDone: false,
      tone: "neutral",
      headline: "Brouillon",
      detail: "Renseigne les critères dans la discussion pour initier la demande",
      showCompleteness: true,
      pendingPlanId: null,
      teamNames: [],
    };
  }

  if (req.status === "cancelled") {
    return {
      activeStepIndex: -1,
      allDone: false,
      tone: "neutral",
      headline: "Demande annulée",
      detail: "Cette demande n'est plus active",
      showCompleteness: false,
      pendingPlanId: null,
      teamNames: [],
    };
  }

  if (req.status === "needs_info") {
    const fields = missingFields.length > 0 ? missingFields : req.missing_blocking_fields || [];
    return {
      activeStepIndex: 0,
      allDone: false,
      tone: "warning",
      headline: "Qualification en cours",
      detail: formatMissingFields(fields),
      showCompleteness: true,
      pendingPlanId: null,
      teamNames: [],
    };
  }

  if (req.status === "ready") {
    return {
      activeStepIndex: 1,
      allDone: false,
      tone: "active",
      headline: "Chez le Staffing Manager",
      detail: "Demande complète transmise — recherche de profils en cours",
      showCompleteness: false,
      pendingPlanId: null,
      teamNames: [],
    };
  }

  if (req.status === "unfilled") {
    return {
      activeStepIndex: 1,
      allDone: false,
      tone: "danger",
      headline: "En tension — non pourvu",
      detail: "Aucune couverture interne disponible, escaladé en recherche",
      showCompleteness: false,
      pendingPlanId: null,
      teamNames: [],
    };
  }

  if (req.status === "proposed") {
    const pendingAlPlan = (req.plans || []).find((p) => p.al_approval_status === "sent_to_al");
    if (pendingAlPlan) {
      return {
        activeStepIndex: 3,
        allDone: false,
        tone: "action",
        headline: "En attente de votre validation",
        detail: pendingAlPlan.title,
        showCompleteness: false,
        pendingPlanId: pendingAlPlan.id,
        teamNames: [],
      };
    }

    const approvedAlPlan = (req.plans || []).find((p) => p.al_approval_status === "approved");
    if (approvedAlPlan) {
      return {
        activeStepIndex: 2,
        allDone: false,
        tone: "active",
        headline: "Validé AL — attente équipe",
        detail: "Accord enregistré de votre côté — confirmation finale des spécialistes en cours",
        showCompleteness: false,
        pendingPlanId: null,
        teamNames: [],
      };
    }

    // Sequential Staff-first flow: draft plan is intentionally hidden from AL (R9),
    // so the AL sees status without exposing unconfirmed candidate names.
    return {
      activeStepIndex: 2,
      allDone: false,
      tone: "active",
      headline: "Acceptation équipe en cours",
      detail: "Proposition émise par le Staffing Manager — confirmation des disponibilités en cours",
      showCompleteness: false,
      pendingPlanId: null,
      teamNames: [],
    };
  }

  const teamNames = uniqueConfirmedNames(req);

  if (req.status === "partial") {
    return {
      activeStepIndex: 4,
      allDone: false,
      tone: "warning",
      headline: "Ajustement en cours",
      detail:
        teamNames.length > 0
          ? `En poste : ${teamNames.join(", ")} · Remplacement recherché par le Staffing Manager`
          : "Remplacement recherché par le Staffing Manager",
      showCompleteness: false,
      pendingPlanId: null,
      teamNames,
    };
  }

  const isCompleted = req.status === "completed";
  const teamPart = teamNames.length > 0 ? teamNames.join(", ") : "Équipe affectée";
  const briefPart = hasExternalBrief ? " · Brief client prêt" : "";
  return {
    activeStepIndex: 4,
    allDone: true,
    tone: "success",
    headline: isCompleted ? "Mission terminée" : "Staffing confirmé",
    detail: `${teamPart}${briefPart}`,
    showCompleteness: false,
    pendingPlanId: null,
    teamNames,
  };
}

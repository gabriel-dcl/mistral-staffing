import type { ProjectQueueItem } from "../types";

export interface UrgentItem {
  key: string;
  severity: "rose" | "amber" | "fire";
  badge: string;
  title: string;
  detail: string;
  cta: string;
  projectId: string;
  requestId: string;
}

export function extractUrgentItems(projects: ProjectQueueItem[]): UrgentItem[] {
  const out: UrgentItem[] = [];
  for (const p of projects) {
    if (p.commercial_stage === "cancelled") continue;
    for (const r of p.requests) {
      if (r.status === "cancelled") continue;

      if ((r.status === "ready" || r.status === "unfilled") && (r.declined_allocations?.length ?? 0) > 0) {
        const d = r.declined_allocations![0];
        out.push({
          key: `decline-${r.id}`,
          severity: "rose",
          badge: "DÉCLIN SPÉCIALISTE",
          title: `${p.customer_name} — ${d.person_name} a décliné`,
          detail: d.staff_feedback
            ? `Contrainte interne (confidentielle) : « ${d.staff_feedback} ». Remplaçants recalculés.`
            : "Soft-hold libéré · remplaçants prêts dans le tiroir Matching (profil exclu automatiquement).",
          cta: "Remplacer maintenant →",
          projectId: p.id,
          requestId: r.id,
        });
      }

      if (r.status === "partial") {
        const pc = r.partial_cutover;
        out.push({
          key: `partial-${r.id}`,
          severity: "amber",
          badge: `REMPLACEMENT EN COURS · SLOT #${pc?.slot_index ?? "?"}`,
          title: `${p.customer_name} — Remplacement requis dès le ${pc?.cutover_date ?? "?"}`,
          detail: pc?.outgoing_person_name
            ? `Passé de ${pc.outgoing_person_name} figé en completed. Assignation 1-clic disponible.`
            : "Slot ouvert suite à un changement en cours de mission / extension d'équipe.",
          cta: "Voir remplaçants →",
          projectId: p.id,
          requestId: r.id,
        });
      }

      if (r.status === "ready" && r.latest_rejected_plan) {
        out.push({
          key: `rej-${r.id}`,
          severity: "fire",
          badge: "REFUS AL",
          title: `${p.customer_name} — Plan refusé par l'Account Lead`,
          detail: r.latest_rejected_plan.al_rejection_reason
            ? `Motif : « ${r.latest_rejected_plan.al_rejection_reason} »`
            : `Le plan « ${r.latest_rejected_plan.title} » a été refusé.`,
          cta: "Proposer une alternative →",
          projectId: p.id,
          requestId: r.id,
        });
      }

      if (r.status === "ready" && r.collision_superseded_notice) {
        const c = r.collision_superseded_notice;
        out.push({
          key: `col-${r.id}`,
          severity: "fire",
          badge: "COLLISION R5 · SOFT-HOLD",
          title: `${p.customer_name} — ${c.person_name || "Un consultant"} pris sur ${c.winner_customer || "un autre projet"}`,
          detail: "Soft-hold libéré automatiquement sans plan fantôme côté AL. Nouveau plan prêt.",
          cta: "Relancer matching →",
          projectId: p.id,
          requestId: r.id,
        });
      }

      if (r.dates_out_of_sync) {
        out.push({
          key: `sync-${r.id}`,
          severity: "amber",
          badge: "DATES DÉSINC.",
          title: `${p.customer_name} — Fenêtre demande vs allocations à synchroniser`,
          detail: `Demande : ${r.start_date} → ${r.end_date}. Vérifie le plan ou relance un scan.`,
          cta: "Inspecter →",
          projectId: p.id,
          requestId: r.id,
        });
      }
    }
  }
  return out;
}

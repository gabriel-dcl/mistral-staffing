import type { AccountRole } from "../types";

export interface NavItemDef {
  id: string;
  label: string;
  icon:
    | "threads"
    | "approvals"
    | "briefs"
    | "triage"
    | "actions"
    | "gantt"
    | "talent"
    | "inbox"
    | "schedule"
    | "mybriefs"
    | "profile"
    | "kpis"
    | "alerts"
    | "qa";
}

export interface PersonaConfig {
  role: AccountRole;
  name: string;
  title: string;
  initials: string;
  avatarBg: string;
  sidebarContext: string;
  sectionLabel: string;
  defaultPage: string;
  nav: NavItemDef[];
}

export const PERSONAS: Record<AccountRole, PersonaConfig> = {
  al: {
    role: "al",
    name: "Gabriel Moreau",
    title: "Account Lead",
    initials: "GM",
    avatarBg: "bg-[#2563EB]",
    sidebarContext: "Enterprise Accounts",
    sectionLabel: "Mes Comptes",
    defaultPage: "threads",
    nav: [
      { id: "threads", label: "Threads Intake", icon: "threads" },
      { id: "approvals", label: "Plans à valider", icon: "approvals" },
      { id: "briefs", label: "Projets & Briefs Client", icon: "briefs" },
    ],
  },
  sm: {
    role: "sm",
    name: "Sarah Vance",
    title: "Staffing Manager",
    initials: "SV",
    avatarBg: "bg-[#FA500F]",
    sidebarContext: "Staffing Ops · EMEA",
    sectionLabel: "Opérations Staffing",
    defaultPage: "triage",
    nav: [
      { id: "triage", label: "Demandes & Triage", icon: "triage" },
      { id: "actions", label: "Actions Urgentes", icon: "actions" },
      { id: "gantt", label: "Planning & Capacité", icon: "gantt" },
      { id: "talent", label: "Vivier 420+ Talents", icon: "talent" },
    ],
  },
  staff: {
    role: "staff",
    name: "Alice Martin",
    title: "Specialist",
    initials: "AM",
    avatarBg: "bg-[#059669]",
    sidebarContext: "Mon Espace Consultant",
    sectionLabel: "Mon Activité",
    defaultPage: "inbox",
    nav: [
      { id: "inbox", label: "Boîte de réception", icon: "inbox" },
      { id: "schedule", label: "Mon Planning & R7", icon: "schedule" },
      { id: "mybriefs", label: "Mes Briefs Mission", icon: "mybriefs" },
      { id: "profile", label: "Profil & Compétences", icon: "profile" },
    ],
  },
  lead: {
    role: "lead",
    name: "Claire Delacroix",
    title: "VP Delivery · Leadership",
    initials: "CD",
    avatarBg: "bg-[#141413]",
    sidebarContext: "Gouvernance R8 / R9",
    sectionLabel: "Pilotage Exécutif",
    defaultPage: "kpis",
    nav: [
      { id: "kpis", label: "Vue Exécutive (KPIs R8)", icon: "kpis" },
      { id: "alerts", label: "Pénuries & Alertes R9", icon: "alerts" },
      { id: "qa", label: "Copilote Q&A (T5)", icon: "qa" },
    ],
  },
};

export const QUICK_SPECIALISTS = [
  { id: "P-ALICE", short: "Alice", name: "Alice Martin", initials: "AM" },
  { id: "P-BRUNO", short: "Bruno", name: "Bruno Rossi", initials: "BR" },
  { id: "P-CLAIRE", short: "Claire", name: "Claire Chen", initials: "CC" },
  { id: "P-DAVID", short: "David", name: "David Kim", initials: "DK" },
  { id: "P-ELENA", short: "Elena", name: "Elena Vance", initials: "EV" },
];

export const PAGE_TITLES: Record<string, [string, string]> = {
  threads: ["Threads Intake (T1 / T1b)", "Converse avec Mistral Staffing AI — le formulaire se remplit en live à droite"],
  approvals: ["Plans à valider", "Propositions du Staffing Manager en attente de ton Go / No-Go"],
  briefs: ["Projets & Briefs Client", "Brouillons externes cloisonnés R9 (external_safe) prêts à relire et envoyer"],
  triage: ["Demandes & Triage", "Clique une demande pour ouvrir le tiroir Matching, PATCH, T2 ou Briefs"],
  actions: ["Actions Urgentes", "Déclins spécialistes, remplacements mid-flight R7, rejets AL et collisions R5"],
  gantt: ["Planning & Capacité Équipe", "Vue calendrier des engagements confirmés, relais et propositions actives"],
  talent: ["Vivier 420+ Talents", "Annuaire filtrable par région et mots-clés · clique un profil pour l'incarner"],
  inbox: ["Boîte de réception", "Options proposées en attente de ton accord (Check-in) et exports calendrier"],
  schedule: ["Mon Planning & Indisponibilité R7", "Tes missions confirmées et déclaration d'imprévu R7 sans casser le passé"],
  mybriefs: ["Mes Briefs Mission & Handover", "Briefs opérationnels cloisonnés R9 (zéro donnée financière ou RH interne)"],
  profile: ["Mon Profil & Compétences", "Compétences vérifiées, disponibilité du mois et préférence workshops ad-hoc"],
  kpis: ["Vue Exécutive — Contrats Clients (R8)", "Métriques agrégées déterministes · zéro suivi individuel (R9)"],
  alerts: ["Pénuries & Alertes Leadership", "Demande non pourvue par région et compétence avec directives actionnables"],
  qa: ["Copilote Leadership Q&A (T5)", "Réponses exécutives ancrées sur nos 4 outils SQL + garde-fou anti-flicage R9"],
};

export function initialsFromName(fullName: string): string {
  const parts = fullName.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "SP";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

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
      { id: "threads", label: "Demandes", icon: "threads" },
      { id: "approvals", label: "Plans à valider", icon: "approvals" },
      { id: "briefs", label: "Briefs client", icon: "briefs" },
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
      { id: "actions", label: "Actions urgentes", icon: "actions" },
      { id: "gantt", label: "Planning", icon: "gantt" },
      { id: "talent", label: "Vivier", icon: "talent" },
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
      { id: "schedule", label: "Mon Planning", icon: "schedule" },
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
    sidebarContext: "Direction Delivery",
    sectionLabel: "Pilotage Exécutif",
    defaultPage: "kpis",
    nav: [
      { id: "kpis", label: "Vue exécutive", icon: "kpis" },
      { id: "alerts", label: "Pénuries & Alertes", icon: "alerts" },
      { id: "qa", label: "Questions KPI", icon: "qa" },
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
  threads: ["Demandes", ""],
  approvals: ["Plans à valider", ""],
  briefs: ["Briefs client", ""],
  triage: ["Demandes & Triage", ""],
  actions: ["Actions urgentes", ""],
  gantt: ["Planning", ""],
  talent: ["Vivier", ""],
  inbox: ["Boîte de réception", ""],
  schedule: ["Mon planning", ""],
  mybriefs: ["Mes briefs mission", ""],
  profile: ["Mon profil", ""],
  kpis: ["Vue exécutive", ""],
  alerts: ["Pénuries & Alertes", ""],
  qa: ["Questions KPI", ""],
};

export function initialsFromName(fullName: string): string {
  const parts = fullName.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "SP";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

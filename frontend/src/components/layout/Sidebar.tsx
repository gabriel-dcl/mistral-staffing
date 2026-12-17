import {
  MessageSquare,
  CheckCircle2,
  Mail,
  Layers,
  Zap,
  CalendarRange,
  Users,
  Inbox,
  CalendarClock,
  FileText,
  Sparkles,
  BarChart3,
  AlertTriangle,
  Plus,
} from "lucide-react";
import type { AccountRole, HealthInfo } from "../../types";
import { PERSONAS, type NavItemDef } from "../../state/personas";
import { MistralLogo } from "../ui/MistralLogo";

interface SidebarProps {
  account: AccountRole;
  activePage: string;
  onNavigate: (pageId: string) => void;
  badges: Record<string, { count: number; urgent?: boolean }>;
  sseConnected: boolean;
  health: HealthInfo | null;
  onNewThread?: () => void;
}

const ICONS: Record<NavItemDef["icon"], typeof MessageSquare> = {
  threads: MessageSquare,
  approvals: CheckCircle2,
  briefs: Mail,
  triage: Layers,
  actions: Zap,
  gantt: CalendarRange,
  talent: Users,
  inbox: Inbox,
  schedule: CalendarClock,
  mybriefs: FileText,
  profile: Sparkles,
  kpis: BarChart3,
  alerts: AlertTriangle,
  qa: Sparkles,
};

export function Sidebar({
  account,
  activePage,
  onNavigate,
  badges,
  sseConnected,
  health,
  onNewThread,
}: SidebarProps) {
  const persona = PERSONAS[account];

  return (
    <aside className="flex w-[244px] shrink-0 flex-col border-r border-[#E6E2D8] bg-[#F3F1EA] px-3 py-4">
      <div className="mb-3.5 flex items-center gap-2.5 border-b border-[#E6E2D8] px-2 pb-4">
        <MistralLogo />
        <div className="min-w-0">
          <div className="font-display truncate text-[15px] font-bold leading-tight text-[#141413]">
            Mistral Staffing
          </div>
          <div className="truncate text-[11px] text-[#6C6962]">{persona.sidebarContext}</div>
        </div>
      </div>

      <div className="font-mono-num px-2.5 pb-1.5 pt-2 text-[10px] font-semibold uppercase tracking-[0.08em] text-[#6C6962]">
        {persona.sectionLabel}
      </div>

      <nav className="flex flex-col gap-0.5">
        {persona.nav.map((item) => {
          const Icon = ICONS[item.icon];
          const isActive = item.id === activePage;
          const badge = badges[item.id];
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => onNavigate(item.id)}
              className={`flex w-full items-center justify-between gap-2 rounded-[10px] px-2.5 py-2 text-left text-[13.5px] transition ${
                isActive
                  ? "bg-white font-semibold text-[#141413] shadow-[0_1px_3px_rgba(0,0,0,0.05),0_0_0_1px_#E6E2D8]"
                  : "font-medium text-[#383733] hover:bg-[#141413]/[0.045] hover:text-[#141413]"
              }`}
            >
              <span className="flex min-w-0 items-center gap-2.5">
                <Icon
                  className={`h-4 w-4 shrink-0 ${
                    isActive ? "text-[#FA500F]" : "text-[#6C6962]"
                  }`}
                />
                <span className="truncate">{item.label}</span>
              </span>
              {badge && badge.count > 0 && (
                <span
                  className={`font-mono-num shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-semibold ${
                    badge.urgent
                      ? "bg-[#FA500F] text-white"
                      : "bg-[#E7E3D9] text-[#383733]"
                  }`}
                >
                  {badge.count}
                </span>
              )}
            </button>
          );
        })}
      </nav>

      {account === "al" && onNewThread && (
        <div className="mt-3 px-1">
          <button
            type="button"
            onClick={onNewThread}
            className="flex w-full items-center justify-center gap-1.5 rounded-[10px] bg-[#FA500F] px-3 py-2 text-[12.5px] font-semibold text-white transition hover:bg-[#D93F06]"
          >
            <Plus className="h-4 w-4" />
            Nouveau besoin
          </button>
        </div>
      )}

      <div className="mt-auto flex items-center justify-between border-t border-[#E6E2D8] px-2 pt-3 text-[11.5px] text-[#6C6962]">
        <span className="inline-flex items-center gap-1.5">
          <span
            className={`inline-block h-2 w-2 rounded-full ${
              sseConnected
                ? "bg-[#059669] shadow-[0_0_0_3px_rgba(5,150,105,0.18)]"
                : "bg-[#D97706]"
            }`}
          />
          {sseConnected ? "En ligne" : "Reconnexion..."}
        </span>
        <span className="font-mono-num">
          {health?.database?.people ? `${health.database.people} profils` : "API"}
        </span>
      </div>
    </aside>
  );
}

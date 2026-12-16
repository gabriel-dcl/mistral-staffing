import { useEffect, useMemo, useRef, useState } from "react";
import { Search } from "lucide-react";
import type { AccountRole, ProjectQueueItem } from "../../types";

interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  projects: ProjectQueueItem[];
  onSwitchAccount: (role: AccountRole, page?: string) => void;
  onOpenRequest: (projectId: string, requestId: string) => void;
}

export function CommandPalette({
  open,
  onClose,
  projects,
  onSwitchAccount,
  onOpenRequest,
}: CommandPaletteProps) {
  const [query, setQuery] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (open) {
      setQuery("");
      setTimeout(() => inputRef.current?.focus(), 20);
    }
  }, [open]);

  const items = useMemo(() => {
    const base: { label: string; tag: string; action: () => void }[] = [
      {
        label: "Compte Gabriel Moreau — Account Lead (Threads Intake + Formulaire Live)",
        tag: "AL",
        action: () => onSwitchAccount("al", "threads"),
      },
      {
        label: "Compte Sarah Vance — Staffing Manager (Demandes & Triage)",
        tag: "SM",
        action: () => onSwitchAccount("sm", "triage"),
      },
      {
        label: "Sarah Vance — Planning & Capacité Équipe (Gantt)",
        tag: "GANTT",
        action: () => onSwitchAccount("sm", "gantt"),
      },
      {
        label: "Sarah Vance — Actions Urgentes (Déclins / Remplacements / Collisions)",
        tag: "URGENT",
        action: () => onSwitchAccount("sm", "actions"),
      },
      {
        label: "Compte Specialist — Boîte de réception & Indisponibilité imprévue",
        tag: "STAFF",
        action: () => onSwitchAccount("staff", "inbox"),
      },
      {
        label: "Compte Claire Delacroix — Leadership KPIs & Copilote Exécutif",
        tag: "VP",
        action: () => onSwitchAccount("lead", "kpis"),
      },
    ];

    for (const p of projects) {
      if (p.commercial_stage === "cancelled") continue;
      for (const r of p.requests) {
        if (r.status === "cancelled") continue;
        base.push({
          label: `Dossier ${p.customer_name} — ${r.skills_summary || r.kind} (${r.status})`,
          tag: "DOSSIER",
          action: () => {
            onSwitchAccount("sm", "triage");
            onOpenRequest(p.id, r.id);
          },
        });
      }
    }

    const q = query.trim().toLowerCase();
    return q ? base.filter((b) => b.label.toLowerCase().includes(q) || b.tag.toLowerCase().includes(q)) : base;
  }, [projects, query, onSwitchAccount, onOpenRequest]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center bg-[#141413]/30 pt-[13vh] backdrop-blur-[3px]"
      onClick={onClose}
    >
      <div
        className="w-[min(560px,92vw)] overflow-hidden rounded-2xl border border-[#D2CDC0] bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center gap-2.5 border-b border-[#E6E2D8] px-4 py-3">
          <Search className="h-4 w-4 text-[#6C6962]" />
          <input
            ref={inputRef}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Aller à une vue, changer de compte ou ouvrir un dossier..."
            className="w-full bg-transparent text-[14px] text-[#141413] outline-none placeholder:text-[#8E8A81]"
          />
          <kbd className="font-mono-num rounded border border-[#E6E2D8] bg-[#F6F4EE] px-1.5 py-0.5 text-[10px] text-[#6C6962]">
            ESC
          </kbd>
        </div>
        <div className="max-h-[340px] overflow-y-auto p-2">
          {items.length === 0 ? (
            <div className="px-3 py-6 text-center text-[13px] text-[#6C6962]">Aucun résultat</div>
          ) : (
            items.slice(0, 12).map((item, idx) => (
              <button
                key={idx}
                type="button"
                onClick={() => {
                  item.action();
                  onClose();
                }}
                className="flex w-full items-center justify-between gap-3 rounded-lg px-3 py-2 text-left text-[13px] text-[#141413] transition hover:bg-[#F6F4EE]"
              >
                <span className="truncate">{item.label}</span>
                <span className="font-mono-num shrink-0 rounded bg-[#F3F1EA] px-1.5 py-0.5 text-[10px] font-semibold text-[#6C6962]">
                  {item.tag}
                </span>
              </button>
            ))
          )}
        </div>
      </div>
    </div>
  );
}

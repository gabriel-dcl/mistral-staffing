import type { ProjectQueueItem } from "../../types";
import { extractUrgentItems } from "../../state/urgent";

interface UrgentActionsViewProps {
  projects: ProjectQueueItem[];
  onOpenRequest: (projectId: string, requestId: string) => void;
}

export function UrgentActionsView({ projects, onOpenRequest }: UrgentActionsViewProps) {
  const items = extractUrgentItems(projects);

  if (items.length === 0) {
    return (
      <div className="max-w-2xl rounded-2xl border border-[#E6E2D8] bg-white p-8 text-center">
        <div className="font-display text-[16px] font-bold text-[#059669]">
          Zéro alerte urgente en cours
        </div>
        <p className="mt-1.5 text-[13px] text-[#6C6962]">
          Tous les déclins, remplacements en cours de mission et collisions sont résolus.
        </p>
      </div>
    );
  }

  const borderCls = {
    rose: "border-l-[#E11D48]",
    amber: "border-l-[#D97706]",
    fire: "border-l-[#FA500F]",
  };
  const pillCls = {
    rose: "bg-[#FFF1F2] text-[#BE123C]",
    amber: "bg-[#FEF3C7] text-[#B45309]",
    fire: "bg-[#FFF1EB] text-[#C23B07]",
  };

  return (
    <div className="max-w-4xl space-y-3">
      {items.map((item) => (
        <div
          key={item.key}
          className={`flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-[#E6E2D8] border-l-4 bg-white p-4 ${borderCls[item.severity]}`}
        >
          <div className="min-w-0 flex-1">
            <span
              className={`font-mono-num inline-block rounded-full px-2.5 py-0.5 text-[10px] font-semibold ${pillCls[item.severity]}`}
            >
              {item.badge}
            </span>
            <h3 className="mt-1.5 text-[14.5px] font-bold text-[#141413]">{item.title}</h3>
            <p className="mt-0.5 text-[12.5px] text-[#6C6962]">{item.detail}</p>
          </div>
          <button
            type="button"
            onClick={() => onOpenRequest(item.projectId, item.requestId)}
            className="shrink-0 rounded-xl bg-[#FA500F] px-3.5 py-2 text-[12px] font-semibold text-white transition hover:bg-[#D93F06]"
          >
            {item.cta}
          </button>
        </div>
      ))}
    </div>
  );
}

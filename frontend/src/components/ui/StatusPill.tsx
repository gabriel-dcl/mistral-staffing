interface StatusPillProps {
  status: string;
  label?: string;
}

const STYLES: Record<string, { cls: string; text: string }> = {
  ready: { cls: "bg-[#FFF1EB] text-[#C23B07]", text: "PRÊT · READY" },
  needs_info: { cls: "bg-[#FEF3C7] text-[#B45309]", text: "NEEDS INFO" },
  proposed: { cls: "bg-[#EFF6FF] text-[#1D4ED8]", text: "PROPOSÉ" },
  confirmed: { cls: "bg-[#ECFDF5] text-[#047857]", text: "CONFIRMÉ" },
  completed: { cls: "bg-[#ECFDF5] text-[#047857]", text: "TERMINÉ" },
  partial: { cls: "bg-[#FEF3C7] text-[#B45309]", text: "PARTIEL · RELAI" },
  unfilled: { cls: "bg-[#FFF1F2] text-[#BE123C]", text: "NON POURVU · ALERTE" },
  cancelled: { cls: "bg-[#F3F1EA] text-[#6C6962]", text: "ANNULÉ" },
  approved: { cls: "bg-[#ECFDF5] text-[#047857]", text: "APPROUVÉ" },
  bypassed_by_sm: { cls: "bg-[#FEF3C7] text-[#B45309]", text: "CONFIRMÉ SM" },
  sent_to_al: { cls: "bg-[#FFF1EB] text-[#C23B07]", text: "ATTENTE AL" },
  rejected: { cls: "bg-[#FFF1F2] text-[#BE123C]", text: "REFUSÉ" },
  declined_with_constraint: { cls: "bg-[#FFF1F2] text-[#BE123C]", text: "DÉCLINÉ" },
  pending: { cls: "bg-[#FEF3C7] text-[#B45309]", text: "EN ATTENTE" },
  open: { cls: "bg-[#FFF1F2] text-[#BE123C]", text: "OUVERTE" },
  acknowledged: { cls: "bg-[#FEF3C7] text-[#B45309]", text: "PRISE EN COMPTE" },
  actioned: { cls: "bg-[#ECFDF5] text-[#047857]", text: "ACTIONNÉE" },
};

export function StatusPill({ status, label }: StatusPillProps) {
  const entry = STYLES[status] || {
    cls: "bg-[#F3F1EA] text-[#383733]",
    text: status.toUpperCase(),
  };
  return (
    <span
      className={`font-mono-num inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[10.5px] font-semibold tracking-wide ${entry.cls}`}
    >
      {label ?? entry.text}
    </span>
  );
}

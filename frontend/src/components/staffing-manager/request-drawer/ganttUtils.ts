export function daysBetween(a: string, b: string): number {
  const ta = Date.parse(a);
  const tb = Date.parse(b);
  if (Number.isNaN(ta) || Number.isNaN(tb)) return 1;
  return Math.max(1, Math.round((tb - ta) / 86_400_000) + 1);
}

export function slotBarPosition(
  planStart: string,
  planEnd: string,
  slotStart: string,
  slotEnd: string
): { leftPct: number; widthPct: number } {
  const total = daysBetween(planStart, planEnd);
  const offset = Math.max(0, Math.round((Date.parse(slotStart) - Date.parse(planStart)) / 86_400_000));
  const dur = daysBetween(slotStart, slotEnd);
  const leftPct = Math.min(92, Math.max(0, (offset / total) * 100));
  const widthPct = Math.min(100 - leftPct, Math.max(10, (dur / total) * 100));
  return { leftPct, widthPct };
}

export function barColorForRole(roleInSlot: string): string {
  if (roleInSlot === "relay_outgoing") return "bg-[#FA500F]";
  if (roleInSlot === "relay_incoming") return "bg-[#059669]";
  if (roleInSlot === "senior_advisor") return "bg-[#D97706]";
  return "bg-[#141413]";
}

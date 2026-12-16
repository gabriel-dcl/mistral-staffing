import { useMemo } from "react";
import type { ProjectQueueItem } from "../../types";

interface CapacityGanttViewProps {
  projects: ProjectQueueItem[];
  onOpenRequest: (projectId: string, requestId: string) => void;
}

interface GanttBar {
  id: string;
  projectId: string;
  requestId: string;
  customer: string;
  start: string;
  end: string;
  fte: number;
  adhocHours: number;
  kind: string;
  status: string;
  roleInSlot: string;
}

interface PersonRow {
  personId: string;
  name: string;
  roleTitle: string;
  location: string;
  lanes: GanttBar[][];
}

function packIntoLanes(bars: GanttBar[]): GanttBar[][] {
  const sorted = [...bars].sort((a, b) => Date.parse(a.start) - Date.parse(b.start));
  const lanes: GanttBar[][] = [];
  for (const bar of sorted) {
    const bStart = Date.parse(bar.start);
    let placed = false;
    for (const lane of lanes) {
      const last = lane[lane.length - 1];
      if (Date.parse(last.end) < bStart) {
        lane.push(bar);
        placed = true;
        break;
      }
    }
    if (!placed) lanes.push([bar]);
  }
  return lanes;
}

export function CapacityGanttView({ projects, onOpenRequest }: CapacityGanttViewProps) {
  const { rows, minTs, maxTs, ticks } = useMemo(() => {
    const rawMap = new Map<string, Omit<PersonRow, "lanes"> & { bars: GanttBar[] }>();
    let min = Infinity;
    let max = -Infinity;

    for (const p of projects) {
      if (p.commercial_stage === "cancelled") continue;
      for (const r of p.requests) {
        for (const a of r.allocations || []) {
          if (a.status === "cancelled" || a.status === "released") continue;
          const s = Date.parse(a.start_date);
          const e = Date.parse(a.end_date);
          if (Number.isNaN(s) || Number.isNaN(e)) continue;
          if (s < min) min = s;
          if (e > max) max = e;
          const existing = rawMap.get(a.person_id) ?? {
            personId: a.person_id,
            name: a.person_name || a.person_id,
            roleTitle: a.role_title || "Specialist",
            location: [a.person_city, a.person_region].filter(Boolean).join(" · "),
            bars: [],
          };
          existing.bars.push({
            id: a.id,
            projectId: p.id,
            requestId: r.id,
            customer: p.customer_name,
            start: a.start_date,
            end: a.end_date,
            fte: a.allocated_fte,
            adhocHours: a.adhoc_hours ?? r.adhoc_hours ?? 0,
            kind: r.kind,
            status: a.status,
            roleInSlot: a.role_in_slot,
          });
          rawMap.set(a.person_id, existing);
        }
      }
    }

    if (!Number.isFinite(min) || !Number.isFinite(max)) {
      return { rows: [], minTs: 0, maxTs: 1, ticks: [] as string[] };
    }

    // Pad single-day workshops so timeline renders cleanly instead of collapsing!
    if (max <= min) {
      min -= 2 * 86_400_000;
      max += 2 * 86_400_000;
    }

    const span = max - min;
    const tickLabels: string[] = [];
    for (let i = 0; i < 6; i++) {
      const d = new Date(min + (span * i) / 5);
      tickLabels.push(d.toISOString().slice(0, 10));
    }

    const packedRows: PersonRow[] = Array.from(rawMap.values())
      .map((entry) => ({
        personId: entry.personId,
        name: entry.name,
        roleTitle: entry.roleTitle,
        location: entry.location,
        lanes: packIntoLanes(entry.bars),
      }))
      .sort((a, b) => a.name.localeCompare(b.name));

    return {
      rows: packedRows,
      minTs: min,
      maxTs: max + 86_400_000,
      ticks: tickLabels,
    };
  }, [projects]);

  if (rows.length === 0) {
    return (
      <div className="max-w-2xl rounded-2xl border border-[#E6E2D8] bg-white p-8 text-center">
        <div className="font-display text-[15.5px] font-bold text-[#141413]">
          Aucune allocation active dans la file
        </div>
        <p className="mt-1.5 text-[13px] text-[#6C6962]">
          Propose ou confirme un plan depuis Demandes &amp; Triage pour visualiser le Gantt équipe en
          direct.
        </p>
      </div>
    );
  }

  const totalSpan = Math.max(1, maxTs - minTs);
  const barBg = (bar: GanttBar) => {
    if (bar.status === "proposed") return "bg-[#2563EB]";
    if (bar.roleInSlot === "relay_outgoing") return "bg-[#FA500F]";
    if (bar.roleInSlot === "relay_incoming") return "bg-[#059669]";
    if (bar.status === "completed") return "bg-[#6C6962]";
    return "bg-[#141413]";
  };

  return (
    <div className="overflow-hidden rounded-2xl border border-[#E6E2D8] bg-white">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#E6E2D8] bg-[#FAF9F5] px-4 py-3 text-[11.5px]">
        <span className="font-semibold text-[#141413]">
          {rows.length} consultant(s) avec engagements actifs / proposés
        </span>
        <div className="flex flex-wrap items-center gap-3 text-[#6C6962]">
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-sm bg-[#141413]" /> Confirmé
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-sm bg-[#FA500F]" /> Relais sortant
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-sm bg-[#059669]" /> Relais entrant
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-sm bg-[#2563EB]" /> Proposé (Soft-Hold)
          </span>
        </div>
      </div>

      <div className="overflow-x-auto">
        <table className="w-full min-w-[760px] border-collapse">
          <thead>
            <tr className="border-b border-[#E6E2D8] bg-[#F6F4EE]">
              <th className="font-mono-num w-[240px] px-4 py-2.5 text-left text-[10.5px] font-semibold uppercase text-[#6C6962]">
                Consultant
              </th>
              <th className="px-4 py-2.5">
                <div className="font-mono-num flex justify-between text-[10.5px] font-semibold text-[#6C6962]">
                  {ticks.map((tk, i) => (
                    <span key={i}>{tk}</span>
                  ))}
                </div>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.personId} className="border-b border-[#E6E2D8] last:border-none">
                <td className="px-4 py-3 align-middle">
                  <div className="text-[13px] font-semibold text-[#141413]">{row.name}</div>
                  <div className="text-[11px] text-[#6C6962]">
                    {row.roleTitle}
                    {row.location ? ` · ${row.location}` : ""}
                  </div>
                </td>
                <td className="px-4 py-3 align-middle">
                  <div
                    className="relative rounded-lg border border-dashed border-[#E6E2D8] bg-[#FAF9F5]"
                    style={{ height: `${Math.max(1, row.lanes.length) * 30 + 6}px` }}
                  >
                    {row.lanes.map((lane, laneIdx) =>
                      lane.map((bar) => {
                        const s = Date.parse(bar.start);
                        const e = Date.parse(bar.end) + 86_400_000;
                        const left = Math.max(0, ((s - minTs) / totalSpan) * 100);
                        const width = Math.min(100 - left, Math.max(8, ((e - s) / totalSpan) * 100));
                        const loadLabel =
                          bar.kind === "workshop" && bar.fte === 0
                            ? `WS ${bar.adhocHours || 1}h`
                            : `${Math.round(bar.fte * 100)}%`;
                        return (
                          <button
                            key={bar.id}
                            type="button"
                            onClick={() => onOpenRequest(bar.projectId, bar.requestId)}
                            title={`${bar.customer} (${bar.start} → ${bar.end} · ${loadLabel})`}
                            className={`absolute flex h-6 items-center overflow-hidden rounded-md px-2 text-[11px] font-semibold text-white shadow-xs transition hover:brightness-110 ${barBg(
                              bar
                            )}`}
                            style={{
                              top: `${laneIdx * 30 + 4}px`,
                              left: `${left}%`,
                              width: `${width}%`,
                            }}
                          >
                            <span className="truncate">
                              {bar.customer} · {loadLabel}
                            </span>
                          </button>
                        );
                      })
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

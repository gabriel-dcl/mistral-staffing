import { useMemo, useState } from "react";
import { ArrowRight, Search } from "lucide-react";
import type { ProjectQueueItem, RequestItem, TaxonomySkill } from "../../types";
import { StatusPill } from "../ui/StatusPill";
import { CapacityGanttView } from "./CapacityGanttView";
import { RequestDrawer, type DrawerTab } from "./RequestDrawer";
import { TalentDirectoryView } from "./TalentDirectoryView";
import { extractUrgentItems } from "../../state/urgent";
import { UrgentActionsView } from "./UrgentActionsView";

interface StaffingManagerStudioProps {
  activePage: string;
  projects: ProjectQueueItem[];
  skillsCatalog: TaxonomySkill[];
  selectedTarget: { projectId: string; requestId: string; tab?: DrawerTab } | null;
  onSelectTarget: (target: { projectId: string; requestId: string; tab?: DrawerTab } | null) => void;
  onImpersonateSpecialist: (person: { id: string; name: string }) => void;
  onRefreshAll: () => void;
  onToast: (text: string, kind?: "ok" | "error") => void;
}

type FilterMode = "all" | "needs_info" | "to_match" | "proposed" | "confirmed" | "urgent";

const isMatchable = (request: RequestItem) => ["ready", "unfilled"].includes(request.status);

export function StaffingManagerStudio({
  activePage,
  projects,
  skillsCatalog,
  selectedTarget,
  onSelectTarget,
  onImpersonateSpecialist,
  onRefreshAll,
  onToast,
}: StaffingManagerStudioProps) {
  const [filter, setFilter] = useState<FilterMode>("all");
  const [search, setSearch] = useState("");

  const flatRows = useMemo(() => {
    const list: { project: ProjectQueueItem; request: RequestItem }[] = [];
    for (const p of projects) {
      if (p.commercial_stage === "cancelled") continue;
      for (const r of p.requests) {
        if (r.status === "cancelled") continue;
        list.push({ project: p, request: r });
      }
    }
    return list;
  }, [projects]);

  const urgentItems = useMemo(() => extractUrgentItems(projects), [projects]);
  const urgentRequestIds = useMemo(
    () => new Set(urgentItems.map((u) => u.requestId)),
    [urgentItems]
  );

  const filteredRows = useMemo(() => {
    const q = search.trim().toLowerCase();
    return flatRows.filter(({ project, request }) => {
      if (filter === "to_match" && !isMatchable(request)) return false;
      if (filter === "needs_info" && request.status !== "needs_info") return false;
      if (filter === "proposed" && request.status !== "proposed") return false;
      if (filter === "confirmed" && !["confirmed", "completed"].includes(request.status)) return false;
      if (filter === "urgent" && !urgentRequestIds.has(request.id)) {
        return false;
      }
      if (!q) return true;
      const hay = [
        project.customer_name,
        project.title,
        request.skills_summary,
        request.city,
        request.region,
        request.status,
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }, [flatRows, filter, search, urgentRequestIds]);

  const drawerSelection = useMemo(() => {
    if (!selectedTarget) return { project: null, request: null };
    const prj = projects.find((p) => p.id === selectedTarget.projectId) ?? null;
    const req = prj?.requests.find((r) => r.id === selectedTarget.requestId) ?? null;
    return { project: prj, request: req };
  }, [projects, selectedTarget]);

  const openDrawer = (projectId: string, requestId: string, tab: DrawerTab = "plans") => {
    onSelectTarget({ projectId, requestId, tab });
  };

  return (
    <>
      {activePage === "actions" ? (
        <UrgentActionsView
          projects={projects}
          onOpenRequest={(pid, rid) => openDrawer(pid, rid, "plans")}
        />
      ) : activePage === "gantt" ? (
        <CapacityGanttView
          projects={projects}
          onOpenRequest={(pid, rid) => openDrawer(pid, rid, "plans")}
        />
      ) : activePage === "talent" ? (
        <TalentDirectoryView onImpersonateSpecialist={onImpersonateSpecialist} />
      ) : (
        <div className="space-y-4">
          {/* Top urgent strip if any */}
          {urgentItems.length > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[#FECDD3] bg-[#FFF1F2] px-4 py-3">
              <div>
                <div className="text-[13px] font-bold text-[#881337]">{urgentItems[0].title}</div>
                <div className="text-[12px] text-[#9F1239]">{urgentItems[0].detail}</div>
              </div>
              <button
                type="button"
                onClick={() => openDrawer(urgentItems[0].projectId, urgentItems[0].requestId)}
                className="rounded-xl bg-[#FA500F] px-3.5 py-1.5 text-[12px] font-semibold text-white hover:bg-[#D93F06]"
              >
                {urgentItems[0].cta}
              </button>
            </div>
          )}

          {/* Filters */}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="inline-flex flex-wrap rounded-xl border border-[#E6E2D8] bg-[#F3F1EA] p-0.5">
              {(
                [
                  ["all", `Tous (${flatRows.length})`],
                  ["needs_info", `À compléter (${flatRows.filter((x) => x.request.status === "needs_info").length})`],
                  ["to_match", `À matcher (${flatRows.filter((x) => isMatchable(x.request)).length})`],
                  [
                    "proposed",
                    `Proposés (${flatRows.filter((x) => x.request.status === "proposed").length})`,
                  ],
                  [
                    "confirmed",
                    `Confirmés (${flatRows.filter((x) => ["confirmed", "completed"].includes(x.request.status)).length})`,
                  ],
                  ["urgent", `Urgents (${urgentItems.length})`],
                ] as [FilterMode, string][]
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setFilter(key)}
                  className={`rounded-lg px-3 py-1.5 text-[12px] font-semibold transition ${
                    filter === key
                      ? "bg-white text-[#141413] shadow-xs"
                      : "text-[#6C6962] hover:text-[#141413]"
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>

            <div className="relative w-full max-w-[260px]">
              <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-[#6C6962]" />
              <input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Filtrer client, skill, ville..."
                className="w-full rounded-xl border border-[#E6E2D8] bg-white py-1.5 pl-8 pr-3 text-[12.5px] outline-none focus:border-[#FA500F]"
              />
            </div>
          </div>

          {/* Queue rows */}
          <div className="space-y-2.5">
            {filteredRows.length === 0 ? (
              <div className="rounded-2xl border border-[#E6E2D8] bg-white p-8 text-center text-[13px] text-[#6C6962]">
                Aucune demande dans cette vue.
              </div>
            ) : (
              filteredRows.map(({ project, request }) => {
                const skills = (request.skills_summary || "")
                  .split(",")
                  .map((s) => s.trim())
                  .filter(Boolean)
                  .slice(0, 4);
                const hasDecline = (request.declined_allocations?.length ?? 0) > 0;
                const activePlan = request.plans?.find((p) =>
                  ["sent_to_al", "approved"].includes(p.al_approval_status)
                );

                return (
                  <div
                    key={request.id}
                    onClick={() => openDrawer(project.id, request.id)}
                    className="grid cursor-pointer grid-cols-1 items-center gap-3 rounded-2xl border border-[#E6E2D8] bg-white px-4 py-3.5 transition hover:border-[#C7C1B5] hover:shadow-[0_6px_16px_rgba(20,20,19,0.05)] lg:grid-cols-[minmax(0,1.8fr)_minmax(0,1.1fr)_auto]"
                  >
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <strong className="truncate text-[14.5px] text-[#141413]">
                          {project.customer_name} — {project.title}
                        </strong>
                        <StatusPill status={request.status} />
                        {hasDecline && request.status !== "confirmed" && (
                          <StatusPill status="declined_with_constraint" label="DÉCLIN" />
                        )}
                        {activePlan && request.status === "proposed" && (
                          <StatusPill
                            status={activePlan.al_approval_status}
                            label={
                              activePlan.al_approval_status === "approved"
                                ? "AL ✓ · ATTENTE STAFF"
                                : "ATTENTE AL"
                            }
                          />
                        )}
                      </div>
                      <div className="font-mono-num mt-1 text-[11.5px] text-[#6C6962]">
                        {request.kind === "workshop"
                          ? `Workshop ${request.adhoc_hours || 1}h · ${request.start_date || "à planifier"}`
                          : `${request.headcount_needed}x @ ${Math.round(request.fte_per_slot * 100)}% FTE · ${request.start_date || "?"} → ${request.end_date || "?"}`}{" "}
                        · {request.region || "—"} · {request.work_mode || "—"}
                        {request.city ? ` (${request.city})` : ""}
                        {project.contract_value_usd
                          ? ` · $${Math.round(project.contract_value_usd / 1000)}k`
                          : ""}
                      </div>
                    </div>

                    <div className="flex flex-wrap gap-1.5">
                      {skills.map((sk) => (
                        <span
                          key={sk}
                          className="font-mono-num rounded-md border border-[#E6E2D8] bg-[#F6F4EE] px-2 py-0.5 text-[11px] text-[#383733]"
                        >
                          {sk}
                        </span>
                      ))}
                    </div>

                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        openDrawer(project.id, request.id, request.status === "needs_info" ? "patch" : "plans");
                      }}
                      className={`inline-flex items-center gap-1 rounded-xl px-3.5 py-1.5 text-[12px] font-semibold transition ${
                        request.status === "partial" || hasDecline
                          ? "bg-[#FA500F] text-white hover:bg-[#D93F06]"
                          : "bg-[#141413] text-white hover:bg-[#FA500F]"
                      }`}
                    >
                      {request.status === "needs_info"
                        ? "Compléter"
                        : request.status === "partial"
                          ? "Remplacer"
                          : request.status === "proposed"
                            ? "Suivi & Confirm"
                            : "Plans & Gantt"}
                      <ArrowRight className="h-3.5 w-3.5" />
                    </button>
                  </div>
                );
              })
            )}
          </div>
        </div>
      )}

      <RequestDrawer
        project={drawerSelection.project}
        request={drawerSelection.request}
        initialTab={selectedTarget?.tab ?? "plans"}
        skillsCatalog={skillsCatalog}
        onClose={() => onSelectTarget(null)}
        onRefreshAll={onRefreshAll}
        onToast={onToast}
      />
    </>
  );
}

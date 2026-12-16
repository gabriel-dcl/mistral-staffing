import { useEffect, useState } from "react";
import { Calendar, CheckCircle2, XCircle, AlertTriangle, ExternalLink, Download, FileText } from "lucide-react";
import { AllocationItem, apiJson, BriefRecord, PersonSummary, StaffCheckinResponse } from "../api";

interface InboxData {
  person: PersonSummary & { bio_experience: string };
  skills: { slug: string; display_name: string; proficiency: number }[];
  availability_month: string;
  current_month_availability: {
    min_free_fte: number;
    avg_free_fte: number;
    max_booked_fte: number;
    has_exclusive_focus: boolean;
  };
  allocations: AllocationItem[];
  recent_declines?: AllocationItem[];
  briefs: (BriefRecord & { customer_name?: string })[];
}

interface Props {
  onRefresh: () => void;
  refreshTick: number;
  resetCounter: number;
}

function offsetTodayIso(days = 0): string {
  const d = new Date();
  d.setDate(d.getDate() + days);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

export default function SpecialistInboxView({ onRefresh, refreshTick, resetCounter }: Props) {
  const [people, setPeople] = useState<PersonSummary[]>([]);
  const [search, setSearch] = useState("");
  const [selectedId, setSelectedId] = useState<string>("P-ALICE");
  const [inbox, setInbox] = useState<InboxData | null>(null);
  const [unavailDate, setUnavailDate] = useState(() => offsetTodayIso(7));
  const [unavailProjectId, setUnavailProjectId] = useState("");
  const [declineReason, setDeclineReason] = useState<Record<string, string>>({});
  const [busyAllocId, setBusyAllocId] = useState<string | null>(null);
  const [reportingUnavail, setReportingUnavail] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setStatusMsg(null);
    setError(null);
    setDeclineReason({});
  }, [selectedId, resetCounter]);

  useEffect(() => {
    const q = new URLSearchParams({ limit: "15" });
    if (search.trim()) q.set("search", search.trim());
    apiJson<{ people: PersonSummary[] }>(`/api/talent/people?${q.toString()}`)
      .then((d) => setPeople(d.people))
      .catch(() => {});
  }, [refreshTick, search]);

  const loadInbox = () => {
    apiJson<InboxData>(`/api/talent/people/${selectedId}/inbox`)
      .then((d) => {
        setInbox(d);
        const firstConf = d.allocations.find((a) => a.status === "confirmed" && a.project_id);
        setUnavailProjectId(firstConf?.project_id ?? "");
      })
      .catch((e) => {
        setInbox(null);
        setError(e instanceof Error ? e.message : String(e));
      });
  };

  useEffect(() => {
    loadInbox();
  }, [selectedId, refreshTick]);

  const handleCheckin = async (allocId: string, decision: "approved" | "declined_with_constraint") => {
    if (busyAllocId) return;
    setStatusMsg(null);
    setError(null);
    setBusyAllocId(allocId);
    try {
      const reasonText =
        decision === "approved"
          ? "Confirmed by specialist"
          : (declineReason[allocId] || "").trim() || "Schedule conflict flagged by specialist";
      const res = await apiJson<StaffCheckinResponse>(`/api/staffing/allocations/${allocId}/staff-checkin`, {
        method: "POST",
        body: JSON.stringify({
          decision,
          feedback: reasonText,
        }),
      });
      if (decision === "declined_with_constraint") {
        const repSummary = res.top_replacement
          ? ` Replacement ready for Staffing Manager: ${res.top_replacement.person_names.join(" + ")} (Fit ${res.top_replacement.fit_score}/100).`
          : " No remaining internal replacement — Staffing Manager alerted to escalate.";
        setStatusMsg(
          `Declined option ("${reasonText}") — soft-hold released & plan withdrawn from Account Lead.${repSummary}`
        );
      } else {
        setStatusMsg("Option accepted — Staffing Manager notified to confirm.");
      }
      loadInbox();
      onRefresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyAllocId(null);
    }
  };

  const handleReportUnavailability = async () => {
    if (!unavailProjectId || reportingUnavail) return;
    setStatusMsg(null);
    setError(null);
    setReportingUnavail(true);
    try {
      const res = await apiJson<{ applied: { cutover_date: string; completed_allocation_ids: string[] } }>(
        `/api/talent/people/${selectedId}/unavailability`,
        {
          method: "POST",
          body: JSON.stringify({
            project_id: unavailProjectId,
            effective_date: unavailDate,
            reference_date: offsetTodayIso(0),
          }),
        }
      );
      setStatusMsg(
        `R7 Cutover executed at ${res.applied.cutover_date}: past work frozen as completed (${res.applied.completed_allocation_ids.length} alloc), future released & replacement alert sent to Staffing Manager.`
      );
      loadInbox();
      onRefresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setReportingUnavail(false);
    }
  };

  const currentMonthLabel = new Date().toLocaleDateString("en-US", { month: "short" });

  return (
    <div className="space-y-5">
      {/* Persona switcher (pending PROPOSED options pinned first + live 420-profile search!) */}
      <div className="space-y-2.5 rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-xs font-semibold uppercase tracking-wide text-slate-500">
            View Inbox As (pending options pinned first):
          </span>
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search any of the 420 specialists (name, role, city)..."
            className="w-64 rounded-lg border border-slate-300 px-2.5 py-1 text-xs focus:border-orange-500 focus:outline-none"
          />
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {people.slice(0, 10).map((p) => (
            <button
              key={p.id}
              type="button"
              onClick={() => setSelectedId(p.id)}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                selectedId === p.id
                  ? "bg-orange-600 text-white"
                  : "bg-slate-100 text-slate-700 hover:bg-slate-200"
              }`}
            >
              <span>
                {p.full_name} <span className="opacity-75">({p.city})</span>
              </span>
              {(p.pending_options_count ?? 0) > 0 && (
                <span className="rounded-full bg-amber-400 px-1.5 py-0.5 text-[10px] font-bold text-slate-900">
                  {p.pending_options_count} {(p.pending_options_count ?? 0) === 1 ? "option" : "options"}
                </span>
              )}
            </button>
          ))}
        </div>
      </div>

      {error && (
        <div className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700">{error}</div>
      )}
      {statusMsg && (
        <div className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-xs text-emerald-800">
          {statusMsg}
        </div>
      )}

      {inbox && (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
          {/* Left: Profile & Allocations */}
          <div className="space-y-5 lg:col-span-7">
            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <h2 className="text-base font-bold text-slate-900">{inbox.person.full_name}</h2>
                  <p className="text-xs text-slate-600">
                    {inbox.person.role_title} · {inbox.person.city}, {inbox.person.region}
                  </p>
                </div>
                <div className="flex gap-2 text-[11px]">
                  <span className="rounded-full bg-slate-100 px-2.5 py-1 font-medium text-slate-700">
                    {currentMonthLabel} Max Load: {Math.round(inbox.current_month_availability.max_booked_fte * 100)}% FTE
                  </span>
                  <span
                    className={`rounded-full px-2.5 py-1 font-medium ${
                      inbox.person.open_to_adhoc ? "bg-emerald-50 text-emerald-700" : "bg-amber-50 text-amber-800"
                    }`}
                  >
                    {inbox.person.open_to_adhoc ? "Open to 1h Workshops" : "Prefers No Ad-Hoc"}
                  </span>
                  {inbox.current_month_availability.has_exclusive_focus && (
                    <span className="rounded-full bg-red-100 px-2.5 py-1 font-semibold text-red-800">
                      War-Room Exclusive
                    </span>
                  )}
                </div>
              </div>

              <div className="mt-3 flex flex-wrap gap-1.5">
                {inbox.skills.map((s) => (
                  <span key={s.slug} className="rounded bg-slate-100 px-2 py-0.5 text-[11px] text-slate-700">
                    {s.slug} ({s.proficiency}/5)
                  </span>
                ))}
              </div>
            </div>

            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
              <h3 className="text-sm font-semibold text-slate-900">
                Assignments &amp; Pending Check-Ins ({inbox.allocations.length})
              </h3>
              <div className="mt-3 space-y-3">
                {inbox.allocations.map((a) => (
                  <div key={a.id} className="rounded-xl border border-slate-200 bg-slate-50/50 p-3.5 text-xs">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-slate-900">
                        {a.customer_name} — {a.project_title} ({a.kind})
                      </span>
                      <span className="rounded-full bg-white px-2 py-0.5 font-mono text-[10px] font-semibold uppercase text-slate-700 ring-1 ring-slate-200">
                        {a.status} · {a.role_in_slot}
                      </span>
                    </div>
                    <div className="mt-1 text-slate-600">
                      {a.start_date} → {a.end_date} · {Math.round(a.allocated_fte * 100)}% FTE
                      {a.adhoc_hours > 0 ? ` (${a.adhoc_hours}h ad-hoc)` : ""} · {a.work_mode}
                      {a.city ? ` (${a.city})` : ""}
                    </div>

                    <div className="mt-2.5 space-y-2">
                      {a.status === "proposed" && (
                        <>
                          <div className="flex flex-wrap items-center gap-2">
                            <button
                              type="button"
                              disabled={busyAllocId !== null}
                              onClick={() => handleCheckin(a.id, "approved")}
                              className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                            >
                              <CheckCircle2 className="h-3.5 w-3.5" /> Accept Option
                            </button>
                            <input
                              type="text"
                              value={declineReason[a.id] ?? ""}
                              onChange={(e) => setDeclineReason((prev) => ({ ...prev, [a.id]: e.target.value }))}
                              placeholder="Optional constraint reason (internal SM only)..."
                              className="min-w-[190px] flex-1 rounded-md border border-slate-300 bg-white px-2 py-1 text-[11px] focus:border-red-400 focus:outline-none"
                            />
                            <button
                              type="button"
                              disabled={busyAllocId !== null}
                              onClick={() => handleCheckin(a.id, "declined_with_constraint")}
                              className="inline-flex items-center gap-1 rounded-md bg-red-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-red-700 disabled:opacity-50"
                            >
                              <XCircle className="h-3.5 w-3.5" /> Decline / Flag Constraint
                            </button>
                            <span className="text-[11px] text-slate-500">Status: {a.staff_approval_status}</span>
                          </div>
                        </>
                      )}

                      {a.status === "confirmed" && a.ics_url && (
                        <div className="flex flex-wrap items-center gap-2">
                          <a
                            href={a.ics_url}
                            className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
                          >
                            <Download className="h-3 w-3" /> Download .ics
                          </a>
                          {a.google_calendar_url && (
                            <a
                              href={a.google_calendar_url}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
                            >
                              <Calendar className="h-3 w-3" /> Google Calendar <ExternalLink className="h-3 w-3" />
                            </a>
                          )}
                        </div>
                      )}
                    </div>
                  </div>
                ))}
              </div>

              {inbox.recent_declines && inbox.recent_declines.length > 0 && (
                <div className="mt-4 border-t border-slate-200 pt-3">
                  <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                    Declined Options — Staffing Manager Notified ({inbox.recent_declines.length})
                  </h4>
                  <div className="mt-2 space-y-2">
                    {inbox.recent_declines.map((d) => (
                      <div key={d.id} className="rounded-lg border border-red-100 bg-red-50/40 px-3 py-2 text-xs">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-medium text-slate-800">
                            {d.customer_name} — {d.project_title} ({d.start_date} → {d.end_date})
                          </span>
                          <span className="rounded-full bg-red-100 px-2 py-0.5 font-mono text-[10px] font-semibold text-red-700">
                            DECLINED · HOLD RELEASED
                          </span>
                        </div>
                        {d.staff_feedback && (
                          <div className="mt-0.5 text-[11px] text-slate-600">Reason: &ldquo;{d.staff_feedback}&rdquo;</div>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* Right: Report Unavailability (Variant 1E) + Mission/Handover Briefs */}
          <div className="space-y-5 lg:col-span-5">
            <div className="rounded-2xl border border-amber-200 bg-amber-50/40 p-5 shadow-xs">
              <h3 className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
                <AlertTriangle className="h-4 w-4 text-amber-600" />
                Report Unexpected Unavailability (Variant 1E)
              </h3>
              <p className="mt-1 text-xs text-slate-600">
                Triggers deterministic R7 cutover: freezes completed work up to cutover - 1d and launches Slot replacement matching without disturbing teammates.
              </p>
              <div className="mt-3 space-y-2">
                <select
                  value={unavailProjectId}
                  onChange={(e) => setUnavailProjectId(e.target.value)}
                  className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                >
                  <option value="">Select active confirmed project...</option>
                  {inbox.allocations
                    .filter((a) => a.status === "confirmed" && a.project_id)
                    .map((a) => (
                      <option key={a.id} value={a.project_id}>
                        {a.customer_name} ({a.start_date} → {a.end_date})
                      </option>
                    ))}
                </select>
                <div className="flex gap-2">
                  <input
                    type="date"
                    value={unavailDate}
                    onChange={(e) => setUnavailDate(e.target.value)}
                    className="flex-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                  />
                  <button
                    type="button"
                    disabled={!unavailProjectId || reportingUnavail}
                    onClick={handleReportUnavailability}
                    className="rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-700 disabled:opacity-50"
                  >
                    {reportingUnavail ? "Cutting over..." : "Trigger R7 Cutover"}
                  </button>
                </div>
              </div>
            </div>

            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
              <h3 className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
                <FileText className="h-4 w-4 text-orange-600" />
                Mission &amp; Handover Briefs ({inbox.briefs.length})
              </h3>
              {inbox.briefs.length === 0 ? (
                <p className="mt-2 text-xs text-slate-500">
                  No briefs yet — generate briefs from the Account Lead tab after confirming a plan.
                </p>
              ) : (
                <div className="mt-3 space-y-3">
                  {inbox.briefs.map((b) => (
                    <div key={b.id} className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-xs">
                      <div className="mb-1 flex items-center justify-between">
                        <span className="font-semibold text-slate-800">{b.customer_name}</span>
                        <span className="rounded bg-slate-200 px-1.5 py-0.5 font-mono text-[10px]">
                          {b.recipient_role}
                        </span>
                      </div>
                      <div className="whitespace-pre-wrap text-slate-700">{b.content_md}</div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

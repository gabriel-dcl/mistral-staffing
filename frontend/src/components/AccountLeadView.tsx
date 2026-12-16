import { useEffect, useRef, useState } from "react";
import { Send, Plus, CheckCircle2, XCircle, FileText, Copy, Sparkles, Loader2 } from "lucide-react";
import { apiJson, ProjectQueueItem, ThreadItem } from "../api";

interface Props {
  projects: ProjectQueueItem[];
  onRefresh: () => void;
  refreshTick: number;
  resetCounter: number;
}

function todayIso(): string {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

const QUICK_PROMPTS = [
  {
    label: "1B: Customer X (initial)",
    text: "Can we staff two people for Customer X starting next month for 2 months to work on time series analysis? Can we get part-time help to scope the work next week before delivery starts?",
  },
  {
    label: "1B: Clarify EMEA + $360k",
    text: "It's in EMEA remote OK, deal is $360k.",
  },
  {
    label: "Q&A (FR, 0 mutation)",
    text: "Attends, rappelle-moi les dates et le budget actuels sur ce dossier ?",
  },
  {
    label: "1D: Push kickoff +2w (Upgrade)",
    text: "Customer X pushed delivery kickoff back by 2 weeks (same 2-month duration).",
  },
  {
    label: "2A: Prospect Z 1h Workshop",
    text: "Need a Time Series specialist for a 1-hour pre-sales workshop for Prospect Z next Thursday at 2pm CET in EMEA.",
  },
];

export default function AccountLeadView({ projects, onRefresh, refreshTick, resetCounter }: Props) {
  const [threads, setThreads] = useState<ThreadItem[]>([]);
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [creatingThread, setCreatingThread] = useState(false);
  const [decidingPlanId, setDecidingPlanId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [genBriefLoading, setGenBriefLoading] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [rejectReason, setRejectReason] = useState<Record<string, string>>({});
  const messagesEndRef = useRef<HTMLDivElement | null>(null);

  const loadThreads = async () => {
    try {
      const data = await apiJson<{ threads: ThreadItem[] }>("/api/intake/threads");
      setThreads(data.threads);
      setActiveThreadId((curr) =>
        curr && data.threads.some((t) => t.id === curr) ? curr : (data.threads[0]?.id ?? null)
      );
    } catch {
      /* ignore transient */
    }
  };

  useEffect(() => {
    void loadThreads();
  }, [refreshTick]);

  useEffect(() => {
    setActiveThreadId(null);
    setError(null);
    setRejectReason({});
  }, [resetCounter]);

  const handleNewThread = async () => {
    if (creatingThread) return;
    setError(null);
    setCreatingThread(true);
    try {
      const res = await apiJson<{ thread_id: string }>("/api/intake/threads", {
        method: "POST",
        body: JSON.stringify({ account_lead_name: "Gabriel (Account Lead)" }),
      });
      await loadThreads();
      setActiveThreadId(res.thread_id);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setCreatingThread(false);
    }
  };

  const handleSend = async (overrideText?: string) => {
    if (sending) return;
    const text = (overrideText ?? input).trim();
    if (!text) return;
    setError(null);
    setSending(true);
    try {
      let tid = activeThreadId && threads.some((t) => t.id === activeThreadId) ? activeThreadId : null;
      if (!tid) {
        const created = await apiJson<{ thread_id: string }>("/api/intake/threads", {
          method: "POST",
          body: JSON.stringify({ account_lead_name: "Gabriel (Account Lead)" }),
        });
        tid = created.thread_id;
        setActiveThreadId(tid);
      }
      await apiJson(`/api/intake/threads/${tid}/message`, {
        method: "POST",
        body: JSON.stringify({
          message: text,
          sender_name: "Gabriel (Account Lead)",
          reference_date: todayIso(),
        }),
      });
      setInput("");
      onRefresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      await loadThreads();
      setSending(false);
    }
  };

  const handleAlDecision = async (planId: string, decision: "approved" | "rejected") => {
    if (decidingPlanId) return;
    setError(null);
    setDecidingPlanId(planId);
    try {
      await apiJson(`/api/staffing/plans/${planId}/al-decision`, {
        method: "POST",
        body: JSON.stringify({
          decision,
          reason:
            decision === "rejected"
              ? (rejectReason[planId] ?? "").trim() || "Firm client deadline"
              : "Approved by Account Lead",
        }),
      });
      onRefresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setDecidingPlanId(null);
    }
  };

  const handleGenerateBriefs = async (projectId: string, lang: "en" | "fr") => {
    setGenBriefLoading(projectId);
    setError(null);
    try {
      await apiJson(`/api/briefs/projects/${projectId}/generate-all`, {
        method: "POST",
        body: JSON.stringify({ output_language: lang }),
      });
      onRefresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setGenBriefLoading(null);
    }
  };

  const activeThread = threads.find((t) => t.id === activeThreadId) || null;

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [activeThread?.id, activeThread?.messages.length]);

  const pendingPlans = projects.flatMap((p) =>
    p.requests
      .filter((r) => r.status !== "cancelled")
      .flatMap((r) =>
        r.plans
          .filter((pl) => pl.al_approval_status === "sent_to_al")
          .map((pl) => ({ project: p, request: r, plan: pl }))
      )
  );
  const clientBriefs = projects.flatMap((p) =>
    p.briefs
      .filter((b) => b.recipient_role === "client_external")
      .map((b) => ({ project: p, brief: b }))
  );

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
      {/* Left: Web Thread Simulator (Slack Mirror) */}
      <div className="flex flex-col rounded-2xl border border-slate-200 bg-white shadow-xs lg:col-span-7">
        <div className="flex items-center justify-between border-b border-slate-100 px-5 py-3.5">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">
              Account Lead Thread Simulator <span className="text-xs font-normal text-slate-500">(T1/T1b/T2: Large 4 r=low · Responder: Small 4)</span>
            </h2>
            <p className="text-xs text-slate-500">
              Create requests, clarify, ask read-only Q&amp;A, or request a Change of Plan in natural language.
            </p>
          </div>
          <button
            type="button"
            disabled={creatingThread}
            onClick={handleNewThread}
            className="inline-flex items-center gap-1 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
          >
            <Plus className="h-3.5 w-3.5" /> New Thread
          </button>
        </div>

        {/* Thread switcher */}
        {threads.length > 0 && (
          <div className="flex gap-2 overflow-x-auto border-b border-slate-100 bg-slate-50/70 px-4 py-2">
            {threads.map((t) => (
              <button
                key={t.id}
                type="button"
                onClick={() => setActiveThreadId(t.id)}
                className={`shrink-0 rounded-md px-2.5 py-1 text-xs font-medium ${
                  t.id === activeThreadId
                    ? "bg-orange-600 text-white"
                    : "bg-white text-slate-700 ring-1 ring-slate-200 hover:bg-slate-100"
                }`}
              >
                {t.customer_name || t.id}
              </button>
            ))}
          </div>
        )}

        {/* Messages */}
        <div className="h-[400px] space-y-3 overflow-y-auto p-5">
          {!activeThread || activeThread.messages.length === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-200 p-6 text-center text-xs text-slate-500">
              Start a staffing request below or click a quick demo prompt chip.
            </div>
          ) : (
            activeThread.messages.map((m) => {
              const isBot = m.sender_role === "assistant";
              const meta = m.structured_payload as Record<string, string | number> | undefined;
              return (
                <div key={m.id} className={`flex flex-col ${isBot ? "items-start" : "items-end"}`}>
                  <div className="mb-1 flex items-center gap-2 text-[11px] text-slate-500">
                    <span className="font-medium text-slate-700">{m.sender_name}</span>
                    {meta?.intent && (
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-600">
                        {String(meta.intent)}
                      </span>
                    )}
                    {meta?.latency_ms && (
                      <span className="text-[10px] text-slate-400">{String(meta.latency_ms)} ms</span>
                    )}
                  </div>
                  <div
                    className={`max-w-[90%] whitespace-pre-wrap rounded-xl px-4 py-2.5 text-sm ${
                      isBot
                        ? "border border-slate-200 bg-slate-50 text-slate-800"
                        : "bg-orange-600 text-white"
                    }`}
                  >
                    {m.content}
                    {isBot && Array.isArray((m.structured_payload as Record<string, unknown>)?.requests) &&
                      ((m.structured_payload as Record<string, unknown>).requests as Record<string, unknown>[]).length > 0 && (
                        <div className="mt-2.5 flex flex-wrap gap-1.5 border-t border-slate-200/80 pt-2">
                          {((m.structured_payload as Record<string, unknown>).requests as Record<string, unknown>[]).map(
                            (rq, i) => (
                              <span
                                key={i}
                                className="inline-flex items-center gap-1 rounded-md bg-white px-2 py-0.5 text-[11px] font-medium text-slate-700 ring-1 ring-slate-200"
                              >
                                <span className="uppercase text-orange-700">{String(rq.kind)}</span>
                                {rq.kind === "workshop" && Number(rq.adhoc_hours || 0) > 0 ? (
                                  <span>
                                    · {String(rq.headcount_needed)}x · {String(rq.adhoc_hours)}h ad-hoc
                                    {Number(rq.fte_per_slot || 0) > 0
                                      ? ` (${Math.round(Number(rq.fte_per_slot) * 100)}%)`
                                      : ""}
                                  </span>
                                ) : (
                                  <span>· {String(rq.headcount_needed)}x @ {Math.round(Number(rq.fte_per_slot || 0) * 100)}%</span>
                                )}
                                {Boolean(rq.start_date) && (
                                  <span>· {String(rq.start_date)}→{String(rq.end_date || "?")}</span>
                                )}
                                {Boolean(rq.region) && <span>· {String(rq.region)}</span>}
                                {Boolean(rq.work_mode) && <span>{String(rq.work_mode)}</span>}
                                {Boolean(rq.city) && <span>({String(rq.city)})</span>}
                                <span
                                  className={`ml-0.5 rounded px-1 text-[10px] font-semibold ${
                                    rq.status === "ready"
                                      ? "bg-emerald-100 text-emerald-800"
                                      : "bg-amber-100 text-amber-800"
                                  }`}
                                >
                                  {String(rq.status)}
                                </span>
                              </span>
                            )
                          )}
                        </div>
                      )}
                  </div>
                </div>
              );
            })
          )}
          <div ref={messagesEndRef} />
        </div>

        {/* Quick demo chips */}
        <div className="flex flex-wrap gap-1.5 border-t border-slate-100 bg-slate-50/50 px-4 py-2.5">
          {QUICK_PROMPTS.map((qp) => (
            <button
              key={qp.label}
              type="button"
              disabled={sending}
              onClick={() => setInput(qp.text)}
              className="rounded-full border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:border-orange-400 hover:text-orange-700"
            >
              {qp.label}
            </button>
          ))}
        </div>

        {error && (
          <div className="mx-4 mb-2 rounded-lg bg-red-50 px-3 py-2 text-xs text-red-700">{error}</div>
        )}

        {/* Composer */}
        <div className="flex gap-2 border-t border-slate-100 p-4">
          <input
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !sending) {
                e.preventDefault();
                void handleSend();
              }
            }}
            placeholder="Type a staffing request, clarification, Q&A question, or change of plan..."
            className="flex-1 rounded-xl border border-slate-300 px-3.5 py-2 text-sm focus:border-orange-500 focus:outline-none"
          />
          <button
            type="button"
            disabled={sending || !input.trim()}
            onClick={() => handleSend()}
            className="inline-flex items-center gap-1.5 rounded-xl bg-orange-600 px-4 py-2 text-sm font-medium text-white hover:bg-orange-700 disabled:opacity-50"
          >
            {sending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
            Send
          </button>
        </div>
      </div>

      {/* Right: Pending AL Plan Approvals & External-Safe Client Briefs */}
      <div className="space-y-6 lg:col-span-5">
        <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
          <h3 className="text-sm font-semibold text-slate-900">
            Plans Proposed for Account Lead Approval ({pendingPlans.length})
          </h3>
          {pendingPlans.length === 0 ? (
            <p className="mt-2 text-xs text-slate-500">
              No Plan B awaiting your decision. Propose a plan from the Staffing Manager tab to test the approval/rejection loop.
            </p>
          ) : (
            <div className="mt-3 space-y-3">
              {pendingPlans.map(({ project, plan }) => (
                <div key={plan.id} className="rounded-xl border border-amber-200 bg-amber-50/50 p-3.5">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-semibold text-slate-900">{project.customer_name}</span>
                    <span className="rounded bg-amber-100 px-1.5 py-0.5 font-mono text-[10px] font-medium text-amber-800">
                      {plan.strategy} · {plan.fit_score}/100
                    </span>
                  </div>
                  <div className="mt-1 text-xs font-medium text-slate-800">{plan.title}</div>
                  <p className="mt-1 text-xs text-slate-600">{plan.rationale_md}</p>
                  <div className="mt-2.5 flex items-center gap-2">
                    <button
                      type="button"
                      disabled={decidingPlanId !== null}
                      onClick={() => handleAlDecision(plan.id, "approved")}
                      className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                    >
                      <CheckCircle2 className="h-3.5 w-3.5" /> Approve
                    </button>
                    <input
                      type="text"
                      placeholder="Rejection reason (e.g. Firm Apr 30 deadline)"
                      value={rejectReason[plan.id] || ""}
                      onChange={(e) => setRejectReason((prev) => ({ ...prev, [plan.id]: e.target.value }))}
                      className="flex-1 rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs"
                    />
                    <button
                      type="button"
                      disabled={decidingPlanId !== null}
                      onClick={() => handleAlDecision(plan.id, "rejected")}
                      className="inline-flex items-center gap-1 rounded-lg bg-red-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-red-700 disabled:opacity-50"
                    >
                      <XCircle className="h-3.5 w-3.5" /> Reject
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
          <div className="flex items-center justify-between">
            <h3 className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
              <FileText className="h-4 w-4 text-orange-600" />
              External-Safe Client Briefs (T4 · 0% Leakage)
            </h3>
          </div>

          {/* Quick generate buttons for projects with active allocations */}
          <div className="mt-3 space-y-2">
            {projects
              .filter(
                (p) =>
                  p.commercial_stage !== "cancelled" &&
                  !["PRJ-ALPHA", "PRJ-BETA", "PRJ-GAMMA"].includes(p.id) &&
                  p.requests.some(
                    (r) =>
                      r.status !== "cancelled" &&
                      r.allocations.some((a) => a.status === "proposed" || a.status === "confirmed")
                  )
              )
              .map((p) => (
                <div key={p.id} className="flex items-center justify-between rounded-lg border border-slate-100 bg-slate-50 px-3 py-2 text-xs">
                  <span className="font-medium text-slate-800">{p.customer_name}</span>
                  <div className="flex gap-1.5">
                    <button
                      type="button"
                      disabled={genBriefLoading === p.id}
                      onClick={() => handleGenerateBriefs(p.id, "en")}
                      className="inline-flex items-center gap-1 rounded-md bg-slate-900 px-2 py-1 text-[11px] text-white hover:bg-slate-800 disabled:opacity-50"
                    >
                      {genBriefLoading === p.id ? <Loader2 className="h-3 w-3 animate-spin" /> : <Sparkles className="h-3 w-3" />}
                      Draft EN
                    </button>
                    <button
                      type="button"
                      disabled={genBriefLoading === p.id}
                      onClick={() => handleGenerateBriefs(p.id, "fr")}
                      className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2 py-1 text-[11px] text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                    >
                      Draft FR
                    </button>
                  </div>
                </div>
              ))}
          </div>

          {clientBriefs.length === 0 ? (
            <p className="mt-3 text-xs text-slate-500">
              Confirm or propose staffing on a project, then generate a cloisonned draft ready to copy-paste (human-in-the-loop, never auto-sent).
            </p>
          ) : (
            <div className="mt-3 space-y-3">
              {clientBriefs.map(({ project, brief }) => (
                <div key={brief.id} className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5">
                  <div className="mb-2 flex items-center justify-between">
                    <span className="text-xs font-semibold text-slate-900">
                      {project.customer_name} · <span className="text-emerald-700">external_safe draft</span>
                      {brief.created_at && (
                        <span className="ml-1.5 font-normal text-[10px] text-slate-400">{brief.created_at.slice(0, 16)}</span>
                      )}
                    </span>
                    <button
                      type="button"
                      onClick={() => {
                        navigator.clipboard.writeText(brief.content_md);
                        setCopiedId(brief.id);
                        setTimeout(() => setCopiedId(null), 1500);
                      }}
                      className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2 py-0.5 text-[11px] text-slate-700 hover:bg-slate-100"
                    >
                      <Copy className="h-3 w-3" /> {copiedId === brief.id ? "Copied!" : "Copy"}
                    </button>
                  </div>
                  <div className="whitespace-pre-wrap text-xs leading-relaxed text-slate-700">
                    {brief.content_md}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

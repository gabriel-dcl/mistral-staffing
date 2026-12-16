import { useEffect, useMemo, useRef, useState } from "react";
import { Loader2, Plus, Send, Sparkles } from "lucide-react";
import { api } from "../../api/client";
import type { ProjectQueueItem, RequestItem, TaxonomySkill, ThreadItem } from "../../types";
import { LiveRequestForm } from "./LiveRequestForm";

interface IntakeThreadWorkspaceProps {
  threads: ThreadItem[];
  activeThreadId: string | null;
  onSelectThread: (threadId: string) => void;
  onCreateThread: () => Promise<void>;
  projects: ProjectQueueItem[];
  skillsCatalog: TaxonomySkill[];
  onRefreshAll: () => Promise<ProjectQueueItem[]>;
  onJumpToApprovals: () => void;
  onJumpToSM: (projectId: string, requestId: string) => void;
  onToast: (text: string, kind?: "ok" | "error") => void;
}

const STARTER_PROMPTS = [
  "Pour Customer X (EMEA remote), besoin de 2 Applied AI Engineers spécialisés Time Series full-time sur tout le mois prochain et le suivant + un workshop exécutif d'1h vendredi prochain",
  "J'ai besoin d'un Data Analyst en urgence pour NordGrid dès lundi prochain pour 3 semaines à Londres en hybride",
  "Il me faut pour KestrelPay à Berlin en hybride du 1er au 30 du mois prochain un Applied AI Engineer full-time et un Data Engineer part-time",
  "Besoin d'un Solutions Architect en EMEA remote pour un workshop de 2h jeudi pour Aurelia Media",
];

function diffChangedFields(
  prevProject: ProjectQueueItem | null,
  nextProject: ProjectQueueItem | null,
  prevReq: RequestItem | null,
  nextReq: RequestItem | null
): string[] {
  if (!nextReq) return [];
  const changed: string[] = [];
  if ((prevProject?.customer_name || "") !== (nextProject?.customer_name || "") && nextProject?.customer_name && nextProject.customer_name !== "Unnamed Customer") {
    changed.push("customer_name");
  }
  if ((prevProject?.title || "") !== (nextProject?.title || "") && nextProject?.title) {
    changed.push("project_title");
  }
  if ((prevProject?.contract_value_usd ?? null) !== (nextProject?.contract_value_usd ?? null)) {
    changed.push("contract_value_usd");
  }
  const fields: (keyof RequestItem)[] = [
    "start_date",
    "end_date",
    "adhoc_hours",
    "headcount_needed",
    "fte_per_slot",
    "region",
    "work_mode",
    "city",
    "min_seniority",
  ];
  for (const f of fields) {
    const oldVal = prevReq ? prevReq[f] : null;
    const newVal = nextReq[f];
    if (oldVal !== newVal && newVal !== null && newVal !== undefined && newVal !== "") {
      changed.push(String(f));
    }
  }
  if ((prevReq?.skills_summary || "") !== (nextReq.skills_summary || "") && nextReq.skills_summary) {
    changed.push("skills");
  }
  return changed;
}

export function IntakeThreadWorkspace({
  threads,
  activeThreadId,
  onSelectThread,
  onCreateThread,
  projects,
  skillsCatalog,
  onRefreshAll,
  onJumpToApprovals,
  onJumpToSM,
  onToast,
}: IntakeThreadWorkspaceProps) {
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [optimisticUserMsg, setOptimisticUserMsg] = useState<string | null>(null);
  const [activeReqIdx, setActiveReqIdx] = useState(0);
  const [aiFlashedFields, setAiFlashedFields] = useState<string[]>([]);
  const [justAddedReqId, setJustAddedReqId] = useState<string | null>(null);
  const msgsEndRef = useRef<HTMLDivElement>(null);

  const activeThread = useMemo(
    () => threads.find((t) => t.id === activeThreadId) ?? threads[0] ?? null,
    [threads, activeThreadId]
  );

  const activeProject = useMemo(() => {
    if (!activeThread?.project_id) return null;
    return projects.find((p) => p.id === activeThread.project_id) ?? null;
  }, [activeThread, projects]);

  const activeRequests = useMemo(
    () => (activeProject?.requests ?? []).filter((r) => r.status !== "cancelled"),
    [activeProject]
  );

  useEffect(() => {
    setActiveReqIdx(0);
    setAiFlashedFields([]);
    setJustAddedReqId(null);
  }, [activeThread?.id]);

  useEffect(() => {
    if (activeReqIdx >= activeRequests.length && activeRequests.length > 0) {
      setActiveReqIdx(activeRequests.length - 1);
    }
  }, [activeRequests.length, activeReqIdx]);

  useEffect(() => {
    msgsEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [activeThread?.messages?.length, optimisticUserMsg]);

  const handleSend = async (rawText?: string) => {
    const text = (rawText ?? input).trim();
    if (!text || !activeThread || sending) return;

    const prevProjectSnapshot = activeProject;
    const prevReqIds = new Set(activeRequests.map((r) => r.id));
    const prevReqById = new Map(activeRequests.map((r) => [r.id, r]));

    setSending(true);
    setInput("");
    setOptimisticUserMsg(text);

    try {
      const resp = await api.sendThreadMessage(activeThread.id, text);
      const latestProjects = await onRefreshAll();

      const nextProjectId = resp.project_id || activeThread.project_id;
      const nextProject = nextProjectId
        ? latestProjects.find((p) => p.id === nextProjectId) ?? null
        : null;
      const nextReqs = (nextProject?.requests ?? []).filter((r) => r.status !== "cancelled");

      // Focus newly created role if added, otherwise diff current role
      const newlyAddedIdx = nextReqs.findIndex((r) => !prevReqIds.has(r.id));
      let targetIdx = Math.min(activeReqIdx, Math.max(0, nextReqs.length - 1));
      if (newlyAddedIdx >= 0) {
        targetIdx = newlyAddedIdx;
        setActiveReqIdx(newlyAddedIdx);
        setJustAddedReqId(nextReqs[newlyAddedIdx].id);
      }

      const targetNextReq = nextReqs[targetIdx] ?? null;
      const targetPrevReq = targetNextReq ? prevReqById.get(targetNextReq.id) ?? null : null;
      const changed = diffChangedFields(
        prevProjectSnapshot,
        nextProject,
        targetPrevReq,
        targetNextReq
      );
      if (changed.length > 0) {
        setAiFlashedFields(changed);
        setTimeout(() => setAiFlashedFields([]), 2400);
      }
      if (newlyAddedIdx >= 0) {
        setTimeout(() => setJustAddedReqId(null), 2000);
      }
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur d'envoi au chat", "error");
    } finally {
      setOptimisticUserMsg(null);
      setSending(false);
    }
  };

  return (
    <div className="grid h-[calc(100vh-100px)] grid-cols-1 gap-3.5 xl:grid-cols-[188px_minmax(0,1fr)_minmax(490px,1.16fr)]">
      {/* COL 1: THREAD LIST */}
      <section className="flex flex-col overflow-hidden rounded-[15px] border border-[#E6E2D8] bg-white">
        <div className="flex items-center justify-between border-b border-[#E6E2D8] px-3.5 py-3">
          <span className="text-[13px] font-bold text-[#141413]">Mes Threads</span>
          <button
            type="button"
            onClick={onCreateThread}
            className="inline-flex items-center gap-1 rounded-lg border border-[#E6E2D8] bg-[#FAF9F5] px-2 py-1 text-[11px] font-semibold text-[#141413] transition hover:border-[#FA500F] hover:text-[#FA500F]"
          >
            <Plus className="h-3 w-3" />
            Nouveau
          </button>
        </div>

        <div className="flex-1 space-y-1 overflow-y-auto p-2">
          {threads.length === 0 ? (
            <div className="p-3 text-center text-[12px] text-[#6C6962]">
              Aucun thread — clique sur <strong>+ Nouveau</strong>.
            </div>
          ) : (
            threads.map((th) => {
              const isAct = th.id === activeThread?.id;
              const prj = th.project_id ? projects.find((p) => p.id === th.project_id) : null;
              const activeCount = (prj?.requests ?? []).filter((r) => r.status !== "cancelled").length;
              const hasPendingPlan = (prj?.requests ?? []).some((r) =>
                r.plans?.some((pl) => pl.al_approval_status === "sent_to_al")
              );
              const title =
                th.customer_name && th.customer_name !== "Unnamed Customer"
                  ? th.customer_name
                  : th.project_title || "Nouveau besoin";
              return (
                <button
                  key={th.id}
                  type="button"
                  onClick={() => onSelectThread(th.id)}
                  className={`w-full rounded-[10px] px-2.5 py-2 text-left transition ${
                    isAct
                      ? "bg-[#FFF1EB] shadow-[inset_0_0_0_1px_rgba(250,80,15,0.24)]"
                      : "hover:bg-[#F6F4EE]"
                  }`}
                >
                  <div className="flex items-center justify-between gap-1.5">
                    <span className="truncate text-[12.5px] font-semibold text-[#141413]">
                      {title}
                    </span>
                    {activeCount > 0 && (
                      <span
                        className={`font-mono-num shrink-0 rounded-full px-1.5 py-0.5 text-[9.5px] font-semibold ${
                          hasPendingPlan
                            ? "bg-[#FA500F] text-white"
                            : "bg-[#E7E3D9] text-[#383733]"
                        }`}
                      >
                        {activeCount}p
                      </span>
                    )}
                  </div>
                  <div className="mt-0.5 truncate text-[11px] text-[#6C6962]">
                    {hasPendingPlan
                      ? "Plan à valider !"
                      : th.messages.length > 0
                        ? `${th.messages.length} msg`
                        : "Nouveau fil vide"}
                  </div>
                </button>
              );
            })
          )}
        </div>
      </section>

      {/* COL 2: CONVERSATIONAL CHAT */}
      <section className="flex flex-col overflow-hidden rounded-[15px] border border-[#E6E2D8] bg-white">
        <div className="flex items-center justify-between gap-2 border-b border-[#E6E2D8] px-4 py-3">
          <div className="min-w-0">
            <h2 className="font-display truncate text-[14px] font-bold text-[#141413]">
              {activeThread?.customer_name && activeThread.customer_name !== "Unnamed Customer"
                ? `${activeThread.customer_name} — Chat Intake`
                : "Mistral Staffing AI — Chat Intake"}
            </h2>
            <p className="text-[11px] text-[#6C6962]">
              Assistant Staffing IA → met à jour la fiche projet en direct à droite
            </p>
          </div>
          {activeThread && (
            <span className="font-mono-num shrink-0 rounded-full bg-[#F6F4EE] px-2.5 py-0.5 text-[10.5px] text-[#6C6962]">
              {activeThread.id.slice(0, 12)}
            </span>
          )}
        </div>

        <div className="flex-1 space-y-3 overflow-y-auto px-4 py-4">
          {!activeThread ? (
            <div className="flex h-full flex-col items-center justify-center gap-3 text-center">
              <p className="text-[13px] text-[#6C6962]">
                Crée un thread pour démarrer une nouvelle demande de staffing.
              </p>
              <button
                type="button"
                onClick={onCreateThread}
                className="rounded-lg bg-[#FA500F] px-4 py-2 text-[12.5px] font-semibold text-white hover:bg-[#D93F06]"
              >
                + Démarrer un besoin
              </button>
            </div>
          ) : (
            <>
              {activeThread.messages.length === 0 && !optimisticUserMsg && (
                <div className="space-y-3">
                  <div className="max-w-[90%] rounded-2xl rounded-bl-sm border border-[#E6E2D8] bg-[#F6F4EE] px-3.5 py-3 text-[13px] leading-relaxed text-[#141413]">
                    <div className="font-mono-num mb-1 text-[10.5px] text-[#6C6962]">
                      Mistral Staffing AI · Prêt
                    </div>
                    Salut ! Décris-moi ton besoin en langage naturel (client, profil, dates, région,
                    mode de travail, % FTE). Je remplis le formulaire à droite en direct pour que tu
                    puisses tout double-checker.
                  </div>

                  <div className="space-y-1.5 pt-1">
                    <div className="font-mono-num text-[10px] font-semibold uppercase tracking-wider text-[#6C6962]">
                      Exemples rapides
                    </div>
                    {STARTER_PROMPTS.map((prompt, i) => (
                      <button
                        key={i}
                        type="button"
                        disabled={sending}
                        onClick={() => handleSend(prompt)}
                        className="flex w-full items-start gap-2 rounded-xl border border-[#F3D4C5] bg-[#FFF9F6] px-3 py-2 text-left text-[12px] text-[#9A3412] transition hover:border-[#FA500F] hover:bg-[#FFF1EB]"
                      >
                        <Sparkles className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#FA500F]" />
                        <span>{prompt}</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {activeThread.messages.map((m) => {
                const isUser = m.sender_role === "account_lead";
                const payload = m.structured_payload || {};
                const model = typeof payload.model === "string" ? payload.model : null;
                const latency = typeof payload.latency_ms === "number" ? payload.latency_ms : null;
                const intent = typeof payload.intent === "string" ? payload.intent : null;

                return (
                  <div
                    key={m.id}
                    className={`flex flex-col ${isUser ? "items-end" : "items-start"}`}
                  >
                    <div
                      className={`max-w-[90%] rounded-2xl px-3.5 py-2.5 text-[13px] leading-relaxed whitespace-pre-wrap ${
                        isUser
                          ? "rounded-br-sm bg-[#141413] text-white"
                          : "rounded-bl-sm border border-[#E6E2D8] bg-[#F6F4EE] text-[#141413]"
                      }`}
                    >
                      {!isUser && (
                        <div className="font-mono-num mb-1 flex flex-wrap items-center gap-1.5 text-[10px] text-[#6C6962]">
                          <span>{model || m.sender_name}</span>
                          {intent && (
                            <span className="rounded bg-white px-1.5 py-0.5 text-[9.5px] text-[#383733]">
                              {intent}
                            </span>
                          )}
                          {latency != null && <span>{Math.round(latency)} ms</span>}
                        </div>
                      )}
                      {m.content}
                    </div>
                  </div>
                );
              })}

              {optimisticUserMsg && (() => {
                const lastMsg = activeThread.messages[activeThread.messages.length - 1];
                const alreadyPersisted =
                  lastMsg?.sender_role === "account_lead" &&
                  lastMsg.content.trim() === optimisticUserMsg.trim();
                return (
                  <>
                    {!alreadyPersisted && (
                      <div className="flex justify-end">
                        <div className="max-w-[90%] rounded-2xl rounded-br-sm bg-[#141413] px-3.5 py-2.5 text-[13px] text-white">
                          {optimisticUserMsg}
                        </div>
                      </div>
                    )}
                    <div className="flex justify-start">
                      <div className="inline-flex items-center gap-2 rounded-2xl rounded-bl-sm border border-[#F3D4C5] bg-[#FFF7F3] px-3.5 py-2.5 text-[12.5px] text-[#C23B07]">
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        Mistral Staffing AI analyse la demande et met à jour la fiche...
                      </div>
                    </div>
                  </>
                );
              })()}
              <div ref={msgsEndRef} />
            </>
          )}
        </div>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            handleSend();
          }}
          className="flex items-center gap-2 border-t border-[#E6E2D8] bg-[#FAF9F5] p-3"
        >
          <input
            value={input}
            disabled={!activeThread || sending}
            onChange={(e) => setInput(e.target.value)}
            placeholder="Décris un besoin, ajuste les dates, passe à 50% FTE, ajoute un rôle..."
            className="flex-1 rounded-xl border border-[#E6E2D8] bg-white px-3 py-2 text-[13px] text-[#141413] outline-none transition focus:border-[#FA500F] disabled:opacity-60"
          />
          <button
            type="submit"
            disabled={!activeThread || sending || !input.trim()}
            className="inline-flex items-center gap-1.5 rounded-xl bg-[#FA500F] px-3.5 py-2 text-[12.5px] font-semibold text-white transition hover:bg-[#D93F06] disabled:opacity-50"
          >
            {sending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
            Envoyer
          </button>
        </form>
      </section>

      {/* COL 3: WIDE LIVE-FILLING EDITABLE FORM */}
      <LiveRequestForm
        project={activeProject}
        requests={activeRequests}
        activeReqIdx={activeReqIdx}
        onSelectReqIdx={setActiveReqIdx}
        aiFlashedFields={aiFlashedFields}
        justAddedReqId={justAddedReqId}
        isAiThinking={sending}
        skillsCatalog={skillsCatalog}
        onPatched={() => {
          onRefreshAll();
        }}
        onJumpToApprovals={onJumpToApprovals}
        onJumpToSM={onJumpToSM}
        onToast={onToast}
      />
    </div>
  );
}

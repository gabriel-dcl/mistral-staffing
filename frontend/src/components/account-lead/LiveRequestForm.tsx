import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowRight, Check, Loader2, Sparkles, X } from "lucide-react";
import { api } from "../../api/client";
import type {
  PatchRequestPayload,
  ProjectQueueItem,
  RegionCode,
  RequestItem,
  SeniorityLevel,
  TaxonomySkill,
  WorkMode,
} from "../../types";
import { StatusPill } from "../ui/StatusPill";

interface LiveRequestFormProps {
  project: ProjectQueueItem | null;
  requests: RequestItem[];
  activeReqIdx: number;
  onSelectReqIdx: (idx: number) => void;
  aiFlashedFields: string[];
  justAddedReqId: string | null;
  isAiThinking: boolean;
  skillsCatalog: TaxonomySkill[];
  onPatched: () => void;
  onJumpToApprovals: () => void;
  onJumpToSM: (projectId: string, requestId: string) => void;
  onToast: (text: string, kind?: "ok" | "error") => void;
}

interface FormDraft {
  customer_name: string;
  project_title: string;
  contract_value_usd: string;
  start_date: string;
  end_date: string;
  workshop_datetime_iso: string;
  adhoc_hours: number;
  headcount_needed: number;
  fte_per_slot: number;
  region: string;
  work_mode: string;
  city: string;
  min_seniority: string;
  exclusive_focus: boolean;
  skills: string[];
}

function extractRequestSkills(req: RequestItem): string[] {
  const fromExp = [
    ...(req.search_expansion?.explicit_primary_skills ?? []),
    ...(req.search_expansion?.emerging_skills ?? []),
  ];
  if (fromExp.length > 0) return Array.from(new Set(fromExp));
  if (req.skills_summary) {
    return req.skills_summary
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
  }
  return [];
}

function buildDraft(project: ProjectQueueItem | null, req: RequestItem | null): FormDraft {
  if (!req) {
    return {
      customer_name: project?.customer_name || "",
      project_title: project?.title || "",
      contract_value_usd: project?.contract_value_usd ? String(project.contract_value_usd) : "",
      start_date: "",
      end_date: "",
      workshop_datetime_iso: "",
      adhoc_hours: 2,
      headcount_needed: 1,
      fte_per_slot: 1.0,
      region: "",
      work_mode: "",
      city: "",
      min_seniority: "",
      exclusive_focus: false,
      skills: [],
    };
  }
  return {
    customer_name:
      project?.customer_name && project.customer_name !== "Unnamed Customer"
        ? project.customer_name
        : "",
    project_title: project?.title || "",
    contract_value_usd:
      project?.contract_value_usd != null ? String(project.contract_value_usd) : "",
    start_date: req.start_date || "",
    end_date: req.end_date || "",
    workshop_datetime_iso: req.workshop_datetime_iso || "",
    adhoc_hours: Number(req.adhoc_hours || 0),
    headcount_needed: Number(req.headcount_needed || 1),
    fte_per_slot: Number(req.fte_per_slot ?? 1.0),
    region: req.region || "",
    work_mode: req.work_mode || "",
    city: req.city || "",
    min_seniority: req.min_seniority || "",
    exclusive_focus: Boolean(req.exclusive_focus),
    skills: extractRequestSkills(req),
  };
}

function labelForRequestTab(req: RequestItem, idx: number): string {
  const jobs = req.search_expansion?.expanded_from_jobs;
  if (jobs && jobs.length > 0) {
    return `#${idx + 1} ${jobs[0].replace(/_/g, " ")}`;
  }
  const firstSkill = extractRequestSkills(req)[0];
  if (firstSkill) return `#${idx + 1} ${firstSkill.replace(/_/g, " ")}`;
  return `#${idx + 1} ${req.kind === "workshop" ? "Workshop" : "Poste"}`;
}

export function LiveRequestForm({
  project,
  requests,
  activeReqIdx,
  onSelectReqIdx,
  aiFlashedFields,
  justAddedReqId,
  isAiThinking,
  skillsCatalog,
  onPatched,
  onJumpToApprovals,
  onJumpToSM,
  onToast,
}: LiveRequestFormProps) {
  const activeReq = requests[activeReqIdx] ?? requests[0] ?? null;
  const [draft, setDraft] = useState<FormDraft>(() => buildDraft(project, activeReq));
  const [manualFields, setManualFields] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const prevReqIdRef = useRef<string | null>(activeReq?.id ?? null);
  const isDirty = manualFields.length > 0;

  // Sync draft whenever selected request or backend data updates (never clobber unsaved edits on same request!)
  const syncKey = activeReq
    ? JSON.stringify([
        project?.customer_name,
        project?.title,
        project?.contract_value_usd,
        activeReq.id,
        activeReq.status,
        activeReq.start_date,
        activeReq.end_date,
        activeReq.workshop_datetime_iso,
        activeReq.adhoc_hours,
        activeReq.headcount_needed,
        activeReq.fte_per_slot,
        activeReq.region,
        activeReq.work_mode,
        activeReq.city,
        activeReq.min_seniority,
        activeReq.exclusive_focus,
        activeReq.skills_summary,
      ])
    : "empty";

  useEffect(() => {
    const curReqId = activeReq?.id ?? null;
    const switchedRequest = prevReqIdRef.current !== curReqId;
    if (isDirty && !switchedRequest) {
      return;
    }
    prevReqIdRef.current = curReqId;
    setDraft(buildDraft(project, activeReq));
    setManualFields([]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [syncKey]);

  const isWorkshop = activeReq?.kind === "workshop";
  const isConfirmed = activeReq?.status === "confirmed" || activeReq?.status === "partial";
  const isCancelled = activeReq?.status === "cancelled" || isConfirmed;

  // Completeness calculation
  const missingSet = useMemo(() => {
    const s = new Set<string>();
    if (!draft.customer_name.trim()) s.add("customer_name");
    if (activeReq) {
      for (const f of activeReq.missing_blocking_fields || []) s.add(f);
    } else {
      if (!draft.start_date) s.add("start_date");
      if (!draft.end_date) s.add("end_date");
      if (!draft.region) s.add("region");
      if (!draft.work_mode) s.add("work_mode");
      if (draft.skills.length === 0) s.add("skills");
    }
    return s;
  }, [activeReq, draft]);

  const totalChecks = isWorkshop ? 5 : 6;
  const filledChecks = Math.max(
    0,
    totalChecks -
      [
        missingSet.has("customer_name"),
        isWorkshop
          ? missingSet.has("workshop_datetime_iso") && !draft.start_date
          : missingSet.has("start_date"),
        isWorkshop ? false : missingSet.has("end_date"),
        missingSet.has("region"),
        missingSet.has("work_mode") || missingSet.has("city"),
        missingSet.has("skills"),
      ].filter(Boolean).length
  );
  const completenessPct = Math.round((filledChecks / totalChecks) * 100);
  const isReadyOrBeyond =
    activeReq !== null &&
    ["ready", "proposed", "confirmed", "partial", "completed"].includes(activeReq.status);

  const pendingAlPlan = activeReq?.plans?.find((p) => p.al_approval_status === "sent_to_al");

  const updateField = <K extends keyof FormDraft>(key: K, val: FormDraft[K]) => {
    if (isCancelled) return;
    setDraft((prev) => ({ ...prev, [key]: val }));
    setManualFields((prev) => (prev.includes(String(key)) ? prev : [...prev, String(key)]));
  };

  const handleResetManual = () => {
    setDraft(buildDraft(project, activeReq));
    setManualFields([]);
  };

  const handleSavePatch = async () => {
    if (!activeReq) return;
    setSaving(true);
    try {
      const payload: PatchRequestPayload = {};
      if (manualFields.includes("customer_name") && draft.customer_name.trim()) {
        payload.customer_name = draft.customer_name.trim();
      }
      if (manualFields.includes("project_title")) {
        payload.project_title = draft.project_title.trim();
      }
      if (manualFields.includes("contract_value_usd")) {
        payload.contract_value_usd = draft.contract_value_usd.trim()
          ? Number(draft.contract_value_usd)
          : null;
      }
      if (manualFields.includes("start_date")) {
        payload.start_date = draft.start_date || null;
      }
      if (manualFields.includes("end_date")) {
        payload.end_date = draft.end_date || null;
      }
      if (manualFields.includes("workshop_datetime_iso")) {
        payload.workshop_datetime_iso = draft.workshop_datetime_iso || null;
      }
      if (manualFields.includes("adhoc_hours")) {
        payload.adhoc_hours = Number(draft.adhoc_hours);
      }
      if (manualFields.includes("headcount_needed")) {
        payload.headcount_needed = Math.max(1, Number(draft.headcount_needed));
      }
      if (manualFields.includes("fte_per_slot")) {
        payload.fte_per_slot = Number(draft.fte_per_slot);
      }
      if (manualFields.includes("region")) {
        payload.region = (draft.region || null) as RegionCode | null;
      }
      if (manualFields.includes("work_mode")) {
        payload.work_mode = (draft.work_mode || null) as WorkMode | null;
      }
      if (manualFields.includes("city")) {
        payload.city = draft.city.trim() || null;
      }
      if (manualFields.includes("min_seniority")) {
        payload.min_seniority = (draft.min_seniority || null) as SeniorityLevel | null;
      }
      if (manualFields.includes("exclusive_focus")) {
        payload.exclusive_focus = draft.exclusive_focus;
      }
      if (manualFields.includes("skills")) {
        payload.primary_skill_slugs = draft.skills;
      }

      await api.patchRequest(activeReq.id, payload);
      setManualFields([]);
      onToast("Fiche mise à jour et synchronisée avec le cockpit Staffing !");
      onPatched();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur lors de la mise à jour", "error");
    } finally {
      setSaving(false);
    }
  };

  const handleQuickApprove = async (planId: string) => {
    try {
      const res = await api.decidePlanByAL(planId, "approved");
      onToast(
        res.auto_confirmed
          ? "🎉 Staffing confirmé ! Équipe verrouillée et briefs cloisonnés en cours de génération."
          : "Plan approuvé — confirmera dès l'accord des spécialistes !"
      );
      onPatched();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur validation", "error");
    }
  };

  const fieldClasses = (fieldKey: string, isMissing: boolean) => {
    const flashed = aiFlashedFields.includes(fieldKey);
    const base =
      "w-full rounded-lg border px-2.5 py-2 text-[13px] transition outline-none focus:border-[#FA500F] focus:ring-2 focus:ring-[#FA500F]/15 disabled:opacity-60";
    if (flashed) return `${base} ai-flash border-[#FA500F] bg-[#FFF5F0] text-[#141413]`;
    if (isMissing) return `${base} border-dashed border-[#F59E0B] bg-[#FFFDF5] text-[#92400E]`;
    return `${base} border-[#E6E2D8] bg-white text-[#141413]`;
  };

  const renderFieldTag = (fieldKey: string, isMissing: boolean) => {
    if (aiFlashedFields.includes(fieldKey)) {
      return (
        <span className="font-mono-num rounded-full bg-[#FFF1EB] px-1.5 py-0.5 text-[9.5px] font-semibold text-[#C23B07]">
          ✦ IA
        </span>
      );
    }
    if (manualFields.includes(fieldKey)) {
      return (
        <span className="font-mono-num rounded-full bg-[#EFF6FF] px-1.5 py-0.5 text-[9.5px] font-semibold text-[#1D4ED8]">
          ✎ Manuel
        </span>
      );
    }
    if (isMissing) {
      return (
        <span className="font-mono-num rounded-full bg-[#FEF3C7] px-1.5 py-0.5 text-[9.5px] font-semibold text-[#B45309]">
          Requis
        </span>
      );
    }
    return null;
  };

  const availableSkills = useMemo(
    () => skillsCatalog.filter((s) => !draft.skills.includes(s.slug)),
    [skillsCatalog, draft.skills]
  );

  return (
    <section className="flex h-full flex-col overflow-hidden rounded-[15px] border border-[#E6E2D8] bg-white">
      {/* Header */}
      <div className="flex items-center justify-between gap-3 border-b border-[#E6E2D8] bg-[#FAF9F5] px-4 py-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h2 className="font-display truncate text-[14px] font-bold text-[#141413]">
              Formulaire Besoin Live
            </h2>
            {isAiThinking && (
              <span className="inline-flex items-center gap-1 rounded-full bg-[#FFF1EB] px-2 py-0.5 text-[10.5px] font-semibold text-[#FA500F]">
                <Loader2 className="h-3 w-3 animate-spin" />
                Remplissage IA...
              </span>
            )}
          </div>
          <p className="text-[11px] text-[#6C6962]">
            {isConfirmed
              ? "Mission confirmée — utilise le chat à gauche pour tout changement de plan"
              : "Se remplit au fil du chat · modifiable directement au clavier"}
          </p>
        </div>
        {activeReq ? (
          <StatusPill status={activeReq.status} />
        ) : (
          <span className="font-mono-num rounded-full bg-[#FEF3C7] px-2.5 py-0.5 text-[10.5px] font-semibold text-[#B45309]">
            EN ATTENTE
          </span>
        )}
      </div>

      {/* Completeness Bar */}
      <div className="border-b border-[#E6E2D8] bg-[#FAF9F5]/60 px-4 py-2.5">
        <div className="flex items-center justify-between text-[11px] text-[#6C6962]">
          <span>Complétude avant matching Staffing</span>
          <span
            className={`font-mono-num font-semibold ${
              isReadyOrBeyond ? "text-[#059669]" : "text-[#D97706]"
            }`}
          >
            {filledChecks}/{totalChecks} · {completenessPct}%
          </span>
        </div>
        <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-[#EAE6DC]">
          <div
            className="h-full rounded-full transition-all duration-300"
            style={{
              width: `${completenessPct}%`,
              backgroundColor: isReadyOrBeyond ? "#059669" : "#FA500F",
            }}
          />
        </div>
      </div>

      {/* Multi-role tabs if >= 1 request */}
      {requests.length > 0 && (
        <div className="flex items-center gap-1.5 overflow-x-auto border-b border-[#E6E2D8] bg-white px-4 py-2">
          {requests.map((req, idx) => {
            const isAct = idx === activeReqIdx;
            const isNew = req.id === justAddedReqId;
            return (
              <button
                key={req.id}
                type="button"
                onClick={() => onSelectReqIdx(idx)}
                className={`inline-flex shrink-0 items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[12px] font-semibold transition ${
                  isNew ? "tab-flash" : ""
                } ${
                  isAct
                    ? "border-[#141413] bg-[#141413] text-white"
                    : "border-[#E6E2D8] bg-[#FAF9F5] text-[#383733] hover:border-[#D2CDC0]"
                }`}
              >
                <span className="capitalize">{labelForRequestTab(req, idx)}</span>
                <span className="font-mono-num text-[10.5px] opacity-75">
                  {req.kind === "workshop"
                    ? `${req.adhoc_hours || 1}h`
                    : `${req.headcount_needed}x·${Math.round(req.fte_per_slot * 100)}%`}
                </span>
              </button>
            );
          })}
        </div>
      )}

      {/* Editable Form Body */}
      <div className="flex-1 space-y-3.5 overflow-y-auto px-4 py-4">
        {!activeReq && (
          <div className="flex items-start gap-2.5 rounded-xl border border-dashed border-[#F3D4C5] bg-[#FFF9F6] px-3.5 py-3 text-[12px] text-[#9A3412]">
            <Sparkles className="mt-0.5 h-4 w-4 shrink-0 text-[#FA500F]" />
            <span>
              Décris ton besoin dans le chat à gauche (client, profil, dates, lieu, % FTE) — chaque
              champ ci-dessous va se remplir et s&apos;illuminer en direct pour te permettre de
              double-checker.
            </span>
          </div>
        )}

        {activeReq?.status === "proposed" && isDirty && (
          <div className="rounded-xl border border-[#FDE68A] bg-[#FFFBEB] px-3 py-2 text-[11.5px] text-[#92400E]">
            Attention : ce besoin a déjà un plan proposé. Modifier les critères ci-dessous
            retirera la proposition active pour relancer le matching proprement.
          </div>
        )}

        {/* Row 1: Client + Valeur Contrat */}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1.45fr_1fr]">
          <div>
            <label className="mb-1 flex items-center justify-between text-[11px] font-semibold text-[#6C6962]">
              <span>Client / Compte</span>
              {renderFieldTag("customer_name", missingSet.has("customer_name"))}
            </label>
            <input
              type="text"
              disabled={!activeReq || isCancelled}
              value={draft.customer_name}
              placeholder="Ex: EDF, BNP Paribas, Engie..."
              onChange={(e) => updateField("customer_name", e.target.value)}
              className={fieldClasses("customer_name", missingSet.has("customer_name"))}
            />
          </div>

          <div>
            <label className="mb-1 flex items-center justify-between text-[11px] font-semibold text-[#6C6962]">
              <span>Valeur contrat (USD)</span>
              {renderFieldTag("contract_value_usd", false)}
            </label>
            <input
              type="number"
              min={0}
              step={10000}
              disabled={!activeReq || isCancelled}
              value={draft.contract_value_usd}
              placeholder="Ex: 360000"
              onChange={(e) => updateField("contract_value_usd", e.target.value)}
              className={`${fieldClasses("contract_value_usd", false)} font-mono-num`}
            />
          </div>
        </div>

        {/* Row 2: Titre du projet + Kind / Scope badge */}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1.45fr_1fr]">
          <div>
            <label className="mb-1 flex items-center justify-between text-[11px] font-semibold text-[#6C6962]">
              <span>Intitulé du projet</span>
              {renderFieldTag("project_title", false)}
            </label>
            <input
              type="text"
              disabled={!activeReq || isCancelled}
              value={draft.project_title}
              placeholder="Ex: Plateforme RAG & Agents"
              onChange={(e) => updateField("project_title", e.target.value)}
              className={fieldClasses("project_title", false)}
            />
          </div>

          <div>
            <label className="mb-1 flex items-center justify-between text-[11px] font-semibold text-[#6C6962]">
              <span>Type & Portée</span>
            </label>
            <div className="flex h-[38px] items-center gap-1.5 rounded-lg border border-[#E6E2D8] bg-[#FAF9F5] px-2.5 text-[12px] font-medium text-[#383733]">
              <span className="capitalize">{activeReq?.kind || "delivery"}</span>
              <span className="text-[#BDB6A7]">·</span>
              <span className="font-mono-num text-[11px] text-[#6C6962]">
                {activeReq?.commercial_scope || "customer_contract"}
              </span>
            </div>
          </div>
        </div>

        {/* Row 3: Dates OR Workshop datetime + duration */}
        {isWorkshop ? (
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1 flex items-center justify-between text-[11px] font-semibold text-[#6C6962]">
                <span>Date / créneau workshop</span>
                {renderFieldTag(
                  "start_date",
                  missingSet.has("workshop_datetime_iso") && !draft.start_date
                )}
              </label>
              <input
                type="date"
                disabled={!activeReq || isCancelled}
                value={draft.start_date}
                onChange={(e) => {
                  updateField("start_date", e.target.value);
                  updateField("end_date", e.target.value);
                }}
                className={`${fieldClasses(
                  "start_date",
                  missingSet.has("workshop_datetime_iso") && !draft.start_date
                )} font-mono-num`}
              />
            </div>
            <div>
              <label className="mb-1 flex items-center justify-between text-[11px] font-semibold text-[#6C6962]">
                <span>Durée ad-hoc (heures)</span>
                {renderFieldTag("adhoc_hours", missingSet.has("adhoc_hours"))}
              </label>
              <input
                type="number"
                min={0.5}
                max={8}
                step={0.5}
                disabled={!activeReq || isCancelled}
                value={draft.adhoc_hours}
                onChange={(e) => updateField("adhoc_hours", Number(e.target.value))}
                className={`${fieldClasses("adhoc_hours", missingSet.has("adhoc_hours"))} font-mono-num`}
              />
            </div>
          </div>
        ) : (
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1 flex items-center justify-between text-[11px] font-semibold text-[#6C6962]">
                <span>Date de début</span>
                {renderFieldTag("start_date", missingSet.has("start_date"))}
              </label>
              <input
                type="date"
                disabled={!activeReq || isCancelled}
                value={draft.start_date}
                onChange={(e) => updateField("start_date", e.target.value)}
                className={`${fieldClasses("start_date", missingSet.has("start_date"))} font-mono-num`}
              />
            </div>
            <div>
              <label className="mb-1 flex items-center justify-between text-[11px] font-semibold text-[#6C6962]">
                <span>Date de fin</span>
                {renderFieldTag("end_date", missingSet.has("end_date"))}
              </label>
              <input
                type="date"
                disabled={!activeReq || isCancelled}
                value={draft.end_date}
                onChange={(e) => updateField("end_date", e.target.value)}
                className={`${fieldClasses("end_date", missingSet.has("end_date"))} font-mono-num`}
              />
            </div>
          </div>
        )}

        {/* Row 4: Headcount, FTE %, Seniority */}
        <div className="grid grid-cols-3 gap-3">
          <div>
            <label className="mb-1 flex items-center justify-between text-[11px] font-semibold text-[#6C6962]">
              <span>Effectif</span>
              {renderFieldTag("headcount_needed", false)}
            </label>
            <input
              type="number"
              min={1}
              max={12}
              disabled={!activeReq || isCancelled}
              value={draft.headcount_needed}
              onChange={(e) => updateField("headcount_needed", Math.max(1, Number(e.target.value)))}
              className={`${fieldClasses("headcount_needed", false)} font-mono-num`}
            />
          </div>

          <div>
            <label className="mb-1 flex items-center justify-between text-[11px] font-semibold text-[#6C6962]">
              <span>Charge FTE</span>
              {renderFieldTag("fte_per_slot", false)}
            </label>
            <select
              disabled={!activeReq || isCancelled}
              value={String(draft.fte_per_slot)}
              onChange={(e) => updateField("fte_per_slot", Number(e.target.value))}
              className={`${fieldClasses("fte_per_slot", false)} font-mono-num`}
            >
              {[0, 0.2, 0.25, 0.4, 0.5, 0.6, 0.75, 0.8, 1.0].map((v) => (
                <option key={v} value={String(v)}>
                  {v === 0
                    ? "0% (Ad-hoc)"
                    : v === 0.5
                      ? "50% (Part-time)"
                      : v === 1
                        ? "100% (Full-time)"
                        : `${Math.round(v * 100)}% FTE`}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="mb-1 flex items-center justify-between text-[11px] font-semibold text-[#6C6962]">
              <span>Séniorité min.</span>
              {renderFieldTag("min_seniority", false)}
            </label>
            <select
              disabled={!activeReq || isCancelled}
              value={draft.min_seniority}
              onChange={(e) => updateField("min_seniority", e.target.value)}
              className={fieldClasses("min_seniority", false)}
            >
              <option value="">Indifférent</option>
              {(["mid", "senior", "staff", "principal"] as SeniorityLevel[]).map((s) => (
                <option key={s} value={s}>
                  {s.charAt(0).toUpperCase() + s.slice(1)}
                </option>
              ))}
            </select>
          </div>
        </div>

        {/* Row 5: Region, Work Mode, City */}
        <div className="grid grid-cols-3 gap-3">
          <div>
            <label className="mb-1 flex items-center justify-between text-[11px] font-semibold text-[#6C6962]">
              <span>Région</span>
              {renderFieldTag("region", missingSet.has("region"))}
            </label>
            <select
              disabled={!activeReq || isCancelled}
              value={draft.region}
              onChange={(e) => updateField("region", e.target.value)}
              className={fieldClasses("region", missingSet.has("region"))}
            >
              <option value="">— Choisir —</option>
              {(["EMEA", "NA", "APAC", "LATAM", "GLOBAL"] as RegionCode[]).map((rg) => (
                <option key={rg} value={rg}>
                  {rg}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="mb-1 flex items-center justify-between text-[11px] font-semibold text-[#6C6962]">
              <span>Mode de travail</span>
              {renderFieldTag("work_mode", missingSet.has("work_mode"))}
            </label>
            <select
              disabled={!activeReq || isCancelled}
              value={draft.work_mode}
              onChange={(e) => updateField("work_mode", e.target.value)}
              className={fieldClasses("work_mode", missingSet.has("work_mode"))}
            >
              <option value="">— Choisir —</option>
              <option value="remote_ok">Remote OK</option>
              <option value="hybrid">Hybride</option>
              <option value="hard_onsite">Sur site (Hard)</option>
            </select>
          </div>

          <div>
            <label className="mb-1 flex items-center justify-between text-[11px] font-semibold text-[#6C6962]">
              <span>Ville</span>
              {renderFieldTag("city", missingSet.has("city"))}
            </label>
            <input
              type="text"
              disabled={!activeReq || isCancelled || draft.work_mode === "remote_ok"}
              value={draft.work_mode === "remote_ok" ? "" : draft.city}
              placeholder={draft.work_mode === "remote_ok" ? "Remote" : "Paris, Berlin..."}
              onChange={(e) => updateField("city", e.target.value)}
              className={fieldClasses("city", missingSet.has("city"))}
            />
          </div>
        </div>

        {/* Row 6: Canonical Skills */}
        <div>
          <label className="mb-1 flex items-center justify-between text-[11px] font-semibold text-[#6C6962]">
            <span>Skills requis ({draft.skills.length})</span>
            {renderFieldTag("skills", missingSet.has("skills"))}
          </label>
          <div
            className={`flex min-h-[44px] flex-wrap items-center gap-1.5 rounded-xl border p-2 ${
              aiFlashedFields.includes("skills")
                ? "ai-flash border-[#FA500F] bg-[#FFF5F0]"
                : missingSet.has("skills")
                  ? "border-dashed border-[#F59E0B] bg-[#FFFDF5]"
                  : "border-[#E6E2D8] bg-[#FAF9F5]"
            }`}
          >
            {draft.skills.map((slug) => (
              <span
                key={slug}
                className="font-mono-num inline-flex items-center gap-1 rounded-md border border-[#D2CDC0] bg-white px-2 py-0.5 text-[11px] text-[#141413]"
              >
                {slug}
                {activeReq && !isCancelled && (
                  <button
                    type="button"
                    onClick={() =>
                      updateField(
                        "skills",
                        draft.skills.filter((s) => s !== slug)
                      )
                    }
                    className="text-[#6C6962] hover:text-[#E11D48]"
                    title="Retirer"
                  >
                    <X className="h-3 w-3" />
                  </button>
                )}
              </span>
            ))}

            {activeReq && !isCancelled && availableSkills.length > 0 && (
              <select
                value=""
                onChange={(e) => {
                  if (e.target.value) {
                    updateField("skills", [...draft.skills, e.target.value]);
                  }
                }}
                className="font-mono-num cursor-pointer rounded-md border border-dashed border-[#D2CDC0] bg-transparent px-2 py-0.5 text-[11px] font-medium text-[#FA500F] outline-none hover:border-[#FA500F]"
              >
                <option value="">+ Ajouter skill</option>
                {availableSkills.map((sk) => (
                  <option key={sk.slug} value={sk.slug}>
                    {sk.display_name} ({sk.slug})
                  </option>
                ))}
              </select>
            )}
          </div>
        </div>

        {/* Row 7: Exclusive focus toggle + warnings */}
        {activeReq && (
          <div className="flex items-center justify-between rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] px-3 py-2">
            <div>
              <div className="text-[12px] font-semibold text-[#141413]">
                Focus exclusif client (War Room)
              </div>
              <div className="text-[11px] text-[#6C6962]">
                Empêche le cumul d&apos;autres missions ou workshops externes
              </div>
            </div>
            <input
              type="checkbox"
              disabled={isCancelled}
              checked={draft.exclusive_focus}
              onChange={(e) => updateField("exclusive_focus", e.target.checked)}
              className="h-4 w-4 accent-[#FA500F]"
            />
          </div>
        )}

        {/* Inline pending plan callout */}
        {pendingAlPlan && (
          <div className="rounded-xl border border-[#FA500F] bg-[#FFFCFA] p-3.5">
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono-num text-[10px] font-bold uppercase text-[#FA500F]">
                Plan proposé par Sarah Vance
              </span>
              <span className="font-mono-num rounded-full bg-[#ECFDF5] px-2 py-0.5 text-[10.5px] font-semibold text-[#047857]">
                Score {Math.round(pendingAlPlan.fit_score)}/100
              </span>
            </div>
            <div className="mt-1 text-[13px] font-semibold text-[#141413]">
              {pendingAlPlan.title}
            </div>
            <div className="mt-2.5 flex items-center gap-2">
              <button
                type="button"
                onClick={() => handleQuickApprove(pendingAlPlan.id)}
                className="inline-flex items-center gap-1 rounded-lg bg-[#FA500F] px-3 py-1.5 text-[12px] font-semibold text-white transition hover:bg-[#D93F06]"
              >
                <Check className="h-3.5 w-3.5" />
                Approuver &amp; Confirmer
              </button>
              <button
                type="button"
                onClick={onJumpToApprovals}
                className="rounded-lg border border-[#E6E2D8] bg-white px-3 py-1.5 text-[12px] font-semibold text-[#141413] hover:bg-[#F6F4EE]"
              >
                Voir détails
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Sticky Footer: PATCH Save / Status */}
      <div
        className={`flex items-center justify-between gap-3 border-t px-4 py-3 ${
          isDirty
            ? "border-[#FBCBB8] bg-[#FFF7F3]"
            : "border-[#E6E2D8] bg-[#FAF9F5]"
        }`}
      >
        {isDirty ? (
          <>
            <span className="text-[12px] font-semibold text-[#B83606]">
              {manualFields.length} champ(s) modifié(s) manuellement
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={saving}
                onClick={handleResetManual}
                className="rounded-lg border border-[#E6E2D8] bg-white px-3 py-1.5 text-[12px] font-semibold text-[#383733] hover:bg-[#F6F4EE]"
              >
                Annuler
              </button>
              <button
                type="button"
                disabled={saving}
                onClick={handleSavePatch}
                className="inline-flex items-center gap-1.5 rounded-lg bg-[#FA500F] px-3.5 py-1.5 text-[12px] font-semibold text-white transition hover:bg-[#D93F06] disabled:opacity-60"
              >
                {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                Enregistrer les modifications
              </button>
            </div>
          </>
        ) : (
          <>
            <span
              className={`text-[12px] font-medium ${
                isReadyOrBeyond ? "text-[#059669]" : "text-[#6C6962]"
              }`}
            >
              {isReadyOrBeyond
                ? "● Synchronisé avec le cockpit Staffing Manager"
                : activeReq
                  ? "○ Complète dans le chat ou directement ici"
                  : "○ En attente de ton premier message"}
            </span>
            {activeReq && project && isReadyOrBeyond && (
              <button
                type="button"
                onClick={() => onJumpToSM(project.id, activeReq.id)}
                className="inline-flex items-center gap-1 rounded-lg border border-[#E6E2D8] bg-white px-2.5 py-1 text-[11.5px] font-semibold text-[#141413] hover:border-[#D2CDC0] hover:bg-[#F6F4EE]"
              >
                Voir côté SM
                <ArrowRight className="h-3.5 w-3.5" />
              </button>
            )}
          </>
        )}
      </div>
    </section>
  );
}

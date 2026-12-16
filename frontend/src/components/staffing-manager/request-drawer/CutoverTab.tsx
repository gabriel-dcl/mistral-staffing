import { useEffect, useState } from "react";
import { Loader2, Zap } from "lucide-react";
import { api } from "../../../api/client";
import type { ApplyChangeResponse } from "../../../types";

interface CutoverTabProps {
  projectId: string;
  requestId: string;
  onRefreshAll: () => void;
  onToast: (text: string, kind?: "ok" | "error") => void;
}

const PRESETS = [
  "Le client décale le démarrage de 2 semaines — vérifie si un upgrade zéro-relais est dispo",
  "Réduis la charge à 50% FTE à partir de lundi prochain",
  "Le client annule la mission",
];

function formatActionDetails(act: Record<string, unknown>): string {
  const detailKeys = [
    "target_person_name",
    "target_req_id",
    "effective_date",
    "cutover_date",
    "new_start_date",
    "new_end_date",
    "new_fte",
    "new_headcount",
    "new_work_mode",
    "new_city",
    "new_kind",
    "new_adhoc_hours",
    "new_contract_value_usd",
    "new_exclusive_focus",
    "replaced_job_slug",
  ];
  const parts: string[] = [];
  for (const k of detailKeys) {
    const v = act[k];
    if (v !== null && v !== undefined && v !== "") {
      parts.push(`${k.replace(/^new_|^target_/, "")}=${String(v)}`);
    }
  }
  for (const listKey of ["added_skills", "removed_skills", "replaced_skills"]) {
    const arr = act[listKey];
    if (Array.isArray(arr) && arr.length > 0) {
      parts.push(`${listKey}=${arr.join(",")}`);
    }
  }
  return parts.join(" · ");
}

export function CutoverTab({ projectId, requestId, onRefreshAll, onToast }: CutoverTabProps) {
  const [t2Input, setT2Input] = useState("");
  const [t2Result, setT2Result] = useState<ApplyChangeResponse | null>(null);
  const [applying, setApplying] = useState(false);

  // Reset transient T2 result ONLY when switching to a different request (never wipe on SSE/refresh)
  useEffect(() => {
    setT2Result(null);
  }, [requestId]);

  const handleApplyT2 = async () => {
    if (!t2Input.trim()) return;
    setApplying(true);
    try {
      const res = await api.applyChangeOnProject(projectId, t2Input.trim());
      setT2Result(res);
      setT2Input("");
      const ev = res.evaluated;
      const didApply = Boolean(res.applied?.applied === true);
      if (didApply) {
        onToast("Changement de plan appliqué (historique passé préservé) !");
      } else if (ev.overall_status === "needs_info" || ev.clarification_question) {
        onToast("Clarification requise avant d'appliquer le changement.", "error");
      } else {
        onToast("Analyse terminée — aucune modification appliquée.");
      }
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur changement de plan", "error");
    } finally {
      setApplying(false);
    }
  };

  const renderResult = () => {
    if (!t2Result) return null;
    const ev = t2Result.evaluated;
    const applied = t2Result.applied;
    const actions = (ev.actions || []) as unknown as Array<Record<string, unknown>>;
    const warnings = Array.isArray((ev as unknown as { warnings?: string[] }).warnings)
      ? ((ev as unknown as { warnings?: string[] }).warnings as string[])
      : [];
    const clarification = ev.clarification_question || null;
    const assistantReply = ev.assistant_reply || null;
    const intent = ev.intent || "change_of_plan";
    const regime = ev.timing_regime || "—";
    const cutover = ev.cutover_date || "immédiat";
    const isApplied = Boolean(applied?.applied === true);

    return (
      <div className="space-y-3 rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] p-3.5 text-[12.5px]">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span
            className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
              isApplied ? "bg-[#ECFDF5] text-[#047857]" : "bg-[#FFFBEB] text-[#B45309]"
            }`}
          >
            {isApplied ? "✓ Changement appliqué" : "⏳ Clarification / Sans mutation"}
          </span>
          <span className="font-mono-num text-[11px] text-[#6C6962]">
            {intent} · {regime} · cutover {cutover}
          </span>
        </div>

        {(clarification || assistantReply) && (
          <div className="rounded-lg border border-[#FDE68A] bg-[#FFFBEB] px-3 py-2 text-[12px] text-[#92400E]">
            {clarification || assistantReply}
          </div>
        )}

        {actions.length > 0 && (
          <div className="space-y-1">
            <div className="text-[11px] font-semibold uppercase tracking-wide text-[#6C6962]">
              Actions extraites ({actions.length})
            </div>
            <ul className="space-y-1">
              {actions.map((act, idx) => (
                <li
                  key={idx}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[#E6E2D8] bg-white px-2.5 py-1.5 text-[12px]"
                >
                  <span className="font-mono-num font-semibold text-[#141413]">
                    {String(act.action_type || "action")}
                  </span>
                  <span className="truncate text-[11.5px] text-[#6C6962]">
                    {formatActionDetails(act)}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}

        {warnings.length > 0 && (
          <div className="space-y-1 rounded-lg border border-[#FDE68A] bg-[#FFFBEB] p-2.5 text-[11.5px] text-[#92400E]">
            {warnings.map((w, idx) => (
              <div key={idx}>⚠️ {w}</div>
            ))}
          </div>
        )}

        <details className="text-[11px] text-[#6C6962]">
          <summary className="cursor-pointer select-none font-medium hover:text-[#141413]">
            Voir la trace JSON brute
          </summary>
          <pre className="font-mono-num mt-2 max-h-56 overflow-auto rounded-lg border border-[#E6E2D8] bg-white p-2.5 text-[10.5px] text-[#383733]">
            {JSON.stringify(t2Result, null, 2)}
          </pre>
        </details>
      </div>
    );
  };

  return (
    <div className="space-y-4">
      <p className="text-[12.5px] text-[#6C6962]">
        Instruction en langage naturel pour ajuster le staffing en cours tout en préservant
        l&apos;historique déjà réalisé.
      </p>

      <div className="flex flex-wrap gap-1.5">
        {PRESETS.map((preset, i) => (
          <button
            key={i}
            type="button"
            onClick={() => setT2Input(preset)}
            className="rounded-full border border-[#F3D4C5] bg-[#FFF9F6] px-2.5 py-1 text-[11px] text-[#9A3412] hover:bg-[#FFF1EB]"
          >
            ✦ {preset}
          </button>
        ))}
      </div>

      <textarea
        rows={4}
        value={t2Input}
        onChange={(e) => setT2Input(e.target.value)}
        placeholder="Ex: Claire n'est plus disponible à partir du 6 avril, lance un remplacement sur son slot sans toucher au slot 1..."
        className="w-full rounded-xl border border-[#E6E2D8] p-3 text-[13px] outline-none focus:border-[#FA500F]"
      />

      <div className="flex justify-end">
        <button
          type="button"
          disabled={applying || !t2Input.trim()}
          onClick={handleApplyT2}
          className="inline-flex items-center gap-1.5 rounded-xl bg-[#FA500F] px-4 py-2 text-[12.5px] font-semibold text-white hover:bg-[#D93F06] disabled:opacity-50"
        >
          {applying ? <Loader2 className="h-4 w-4 animate-spin" /> : <Zap className="h-4 w-4" />}
          Appliquer le changement
        </button>
      </div>

      {renderResult()}
    </div>
  );
}

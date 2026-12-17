import { useState } from "react";
import { Loader2 } from "lucide-react";
import { api } from "../../../api/client";
import type { ProjectQueueItem } from "../../../types";

const BRIEF_ROLE_LABELS: Record<string, string> = {
  client_external: "Brief client",
  staff_mission: "Brief mission",
  staff_handover: "Brief passation",
};

interface BriefsTabProps {
  project: ProjectQueueItem;
  onRefreshAll: () => void;
  onToast: (text: string, kind?: "ok" | "error") => void;
}

export function BriefsTab({ project, onRefreshAll, onToast }: BriefsTabProps) {
  const [briefLang, setBriefLang] = useState<"fr" | "en">("fr");
  const [generating, setGenerating] = useState(false);

  const handleGenerateBriefs = async () => {
    setGenerating(true);
    try {
      await api.generateProjectBriefs(project.id, briefLang);
      onToast("Briefs générés.");
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur génération briefs", "error");
    } finally {
      setGenerating(false);
    }
  };

  return (
    <div className="space-y-3.5">
      <div className="flex items-center justify-between gap-2">
        <div className="inline-flex rounded-lg border border-[#E6E2D8] bg-[#F3F1EA] p-0.5">
          {(["fr", "en"] as const).map((l) => (
            <button
              key={l}
              type="button"
              onClick={() => setBriefLang(l)}
              className={`rounded-md px-2.5 py-1 text-[11px] font-semibold uppercase ${
                briefLang === l ? "bg-white text-[#141413] shadow-xs" : "text-[#6C6962]"
              }`}
            >
              {l}
            </button>
          ))}
        </div>
        <button
          type="button"
          disabled={generating}
          onClick={handleGenerateBriefs}
          className="inline-flex items-center gap-1.5 rounded-xl bg-[#141413] px-3.5 py-1.5 text-[12px] font-semibold text-white hover:bg-[#FA500F] disabled:opacity-50"
        >
          {generating && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
          Générer / Mettre à jour
        </button>
      </div>

      {(project.briefs || []).length === 0 ? (
        <div className="rounded-xl border border-dashed border-[#E6E2D8] p-6 text-center text-[12.5px] text-[#6C6962]">
          Aucun brief encore généré pour {project.customer_name}.
        </div>
      ) : (
        project.briefs.map((b) => (
          <div key={b.id} className="rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] p-3.5">
            <div className="mb-2 flex items-center justify-between gap-2">
              <span className="text-[12.5px] font-bold text-[#141413]">
                {BRIEF_ROLE_LABELS[b.recipient_role] ?? b.recipient_role}
                {b.recipient_name ? ` — ${b.recipient_name}` : ""}
              </span>
              <span
                className={`font-mono-num rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                  b.audience_visibility === "external_safe"
                    ? "bg-[#ECFDF5] text-[#047857]"
                    : "bg-[#EFF6FF] text-[#1D4ED8]"
                }`}
              >
                {b.audience_visibility === "external_safe" ? "Externe" : "Interne"}
              </span>
            </div>
            <div className="whitespace-pre-wrap text-[12.5px] leading-relaxed text-[#383733]">
              {b.content_md}
            </div>
          </div>
        ))
      )}
    </div>
  );
}

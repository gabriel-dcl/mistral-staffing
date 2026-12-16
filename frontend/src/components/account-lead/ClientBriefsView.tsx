import { useState } from "react";
import { Copy, Loader2, Sparkles } from "lucide-react";
import { api } from "../../api/client";
import type { ProjectQueueItem } from "../../types";

interface ClientBriefsViewProps {
  projects: ProjectQueueItem[];
  onRefreshAll: () => void;
  onToast: (text: string, kind?: "ok" | "error") => void;
}

export function ClientBriefsView({ projects, onRefreshAll, onToast }: ClientBriefsViewProps) {
  const [genProjectId, setGenProjectId] = useState<string | null>(null);
  const [lang, setLang] = useState<"fr" | "en">("fr");

  const activeProjects = projects.filter((p) => p.commercial_stage !== "cancelled");

  const handleGenerate = async (projectId: string) => {
    setGenProjectId(projectId);
    try {
      await api.generateProjectBriefs(projectId, lang, "", false);
      onToast("Brouillon client prêt à relire (cloisonné externe) !");
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur génération du brief", "error");
    } finally {
      setGenProjectId(null);
    }
  };

  const handleCopy = (text: string) => {
    navigator.clipboard.writeText(text);
    onToast("Brouillon copié dans le presse-papiers !");
  };

  return (
    <div className="max-w-4xl space-y-4">
      <div className="flex items-center justify-between gap-3">
        <p className="text-[13px] text-[#6C6962]">
          Cloisonnement confidentiel actif : seuls les brouillons prêts à partager au client sont
          visibles ici (zéro donnée financière interne, client concurrent ou note RH).
        </p>
        <div className="inline-flex rounded-lg border border-[#E6E2D8] bg-[#F3F1EA] p-0.5">
          {(["fr", "en"] as const).map((l) => (
            <button
              key={l}
              type="button"
              onClick={() => setLang(l)}
              className={`rounded-md px-2.5 py-1 text-[11.5px] font-semibold uppercase ${
                lang === l ? "bg-white text-[#141413] shadow-xs" : "text-[#6C6962]"
              }`}
            >
              {l}
            </button>
          ))}
        </div>
      </div>

      {activeProjects.map((project) => {
        const externalBriefs = (project.briefs || []).filter(
          (b) => b.audience_visibility === "external_safe"
        );
        const isGen = genProjectId === project.id;
        return (
          <article
            key={project.id}
            className="rounded-2xl border border-[#E6E2D8] bg-white p-5"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="font-display text-[15.5px] font-bold text-[#141413]">
                  {project.customer_name} — {project.title}
                </h3>
                <div className="font-mono-num text-[11px] text-[#6C6962]">
                  {project.requests.length} besoin(s) · {externalBriefs.length} brouillon(s) externe(s)
                </div>
              </div>
              <button
                type="button"
                disabled={isGen}
                onClick={() => handleGenerate(project.id)}
                className="inline-flex items-center gap-1.5 rounded-xl bg-[#141413] px-3.5 py-1.5 text-[12px] font-semibold text-white transition hover:bg-[#FA500F] disabled:opacity-50"
              >
                {isGen ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Sparkles className="h-3.5 w-3.5" />
                )}
                Générer brouillon client ({lang.toUpperCase()})
              </button>
            </div>

            {externalBriefs.length > 0 ? (
              <div className="mt-3.5 space-y-3">
                {externalBriefs.map((b) => (
                  <div
                    key={b.id}
                    className="rounded-xl border border-[#E6E2D8] bg-[#F6F4EE] p-4"
                  >
                    <div className="mb-2 flex items-center justify-between">
                      <span className="font-mono-num rounded-full bg-[#ECFDF5] px-2 py-0.5 text-[10px] font-semibold text-[#047857]">
                        Brouillon client vérifié
                      </span>
                      <button
                        type="button"
                        onClick={() => handleCopy(b.content_md)}
                        className="inline-flex items-center gap-1 rounded-lg border border-[#E6E2D8] bg-white px-2.5 py-1 text-[11.5px] font-semibold text-[#141413] hover:bg-[#FAF9F5]"
                      >
                        <Copy className="h-3.5 w-3.5" />
                        Copier
                      </button>
                    </div>
                    <div className="whitespace-pre-wrap text-[13px] leading-relaxed text-[#383733]">
                      {b.content_md}
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <div className="mt-3 rounded-xl border border-dashed border-[#E6E2D8] px-4 py-3 text-[12.5px] text-[#6C6962]">
                Aucun brouillon client encore généré pour ce projet.
              </div>
            )}
          </article>
        );
      })}
    </div>
  );
}

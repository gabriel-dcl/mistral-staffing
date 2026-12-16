import { useEffect, useMemo, useState } from "react";
import { Loader2, Zap } from "lucide-react";
import { api } from "../../../api/client";
import type {
  PatchRequestPayload,
  ProjectQueueItem,
  RegionCode,
  RequestItem,
  TaxonomySkill,
  WorkMode,
} from "../../../types";

interface PatchTabProps {
  project: ProjectQueueItem;
  request: RequestItem;
  skillsCatalog: TaxonomySkill[];
  onClose: () => void;
  onOpenCutoverTab: () => void;
  onRefreshAll: () => void;
  onToast: (text: string, kind?: "ok" | "error") => void;
}

export function PatchTab({
  project,
  request,
  skillsCatalog,
  onClose,
  onOpenCutoverTab,
  onRefreshAll,
  onToast,
}: PatchTabProps) {
  const [pCustomer, setPCustomer] = useState("");
  const [pStart, setPStart] = useState("");
  const [pEnd, setPEnd] = useState("");
  const [pHc, setPHc] = useState(1);
  const [pFte, setPFte] = useState(1.0);
  const [pAdhocHours, setPAdhocHours] = useState(0);
  const [pRegion, setPRegion] = useState("");
  const [pMode, setPMode] = useState("");
  const [pCity, setPCity] = useState("");
  const [pSkills, setPSkills] = useState<string[]>([]);
  const [isPatchDirty, setIsPatchDirty] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    setIsPatchDirty(false);
  }, [request.id]);

  const initialSkills = useMemo(() => {
    const expSkills = [
      ...(request.search_expansion?.explicit_primary_skills ?? []),
      ...(request.search_expansion?.emerging_skills ?? []),
    ];
    return expSkills.length > 0
      ? Array.from(new Set(expSkills))
      : (request.skills_summary || "")
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean);
  }, [request.search_expansion, request.skills_summary]);

  useEffect(() => {
    if (isPatchDirty) return;
    setPCustomer(project.customer_name || "");
    setPStart(request.start_date || "");
    setPEnd(request.end_date || "");
    setPHc(request.headcount_needed || 1);
    setPFte(request.fte_per_slot ?? 1.0);
    setPAdhocHours(request.adhoc_hours ?? 0);
    setPRegion(request.region || "");
    setPMode(request.work_mode || "");
    setPCity(request.city || "");
    setPSkills(initialSkills);
  }, [
    isPatchDirty,
    project.customer_name,
    request.id,
    request.updated_at,
    request.start_date,
    request.end_date,
    request.headcount_needed,
    request.fte_per_slot,
    request.adhoc_hours,
    request.region,
    request.work_mode,
    request.city,
    initialSkills,
  ]);

  const availableSkills = useMemo(
    () => skillsCatalog.filter((s) => !pSkills.includes(s.slug)),
    [skillsCatalog, pSkills]
  );

  const handleSavePatch = async () => {
    const payload: PatchRequestPayload = {};
    const origCustomer = (project.customer_name || "").trim();
    if (pCustomer.trim() && pCustomer.trim() !== origCustomer) {
      payload.customer_name = pCustomer.trim();
    }
    const origStart = (request.start_date || "").slice(0, 10);
    if ((pStart || "") !== origStart) {
      payload.start_date = pStart || null;
    }
    const origEnd = (request.end_date || "").slice(0, 10);
    if ((pEnd || "") !== origEnd) {
      payload.end_date = pEnd || null;
    }
    if (pHc !== (request.headcount_needed || 1)) {
      payload.headcount_needed = pHc;
    }
    if (request.kind === "workshop") {
      if (Math.abs(pAdhocHours - (request.adhoc_hours || 1)) > 1e-4) {
        payload.adhoc_hours = pAdhocHours;
      }
    } else if (Math.abs(pFte - (request.fte_per_slot ?? 1)) > 1e-4) {
      payload.fte_per_slot = pFte;
    }
    if ((pRegion || "") !== (request.region || "")) {
      payload.region = (pRegion || null) as RegionCode | null;
    }
    if ((pMode || "") !== (request.work_mode || "")) {
      payload.work_mode = (pMode || null) as WorkMode | null;
    }
    const nextCity = pMode === "remote_ok" ? "" : pCity.trim();
    if (nextCity !== (request.city || "")) {
      payload.city = nextCity || null;
    }
    if (
      pSkills.length !== initialSkills.length ||
      pSkills.some((sk, idx) => sk !== initialSkills[idx])
    ) {
      payload.primary_skill_slugs = pSkills;
    }

    if (Object.keys(payload).length === 0) {
      setIsPatchDirty(false);
      onToast("Aucune modification à enregistrer.");
      return;
    }

    setSaving(true);
    try {
      await api.patchRequest(request.id, payload);
      setIsPatchDirty(false);
      onToast("Demande mise à jour !");
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur lors de la mise à jour", "error");
    } finally {
      setSaving(false);
    }
  };

  if (request.status === "confirmed" || request.status === "partial") {
    return (
      <div className="space-y-3.5">
        <div className="rounded-2xl border border-amber-300 bg-[#FFFBEB] p-4 text-[13px] text-[#92400E]">
          <div className="font-bold">
            Demande déjà {request.status === "partial" ? "en cours (relai partiel)" : "confirmée"} —
            édition directe verrouillée
          </div>
          <p className="mt-1 text-[12.5px]">
            Pour modifier dates, charge, mode ou profil sans casser l&apos;historique confirmé,
            utilise l&apos;onglet <strong>Changement de plan</strong>.
          </p>
          <button
            type="button"
            onClick={onOpenCutoverTab}
            className="mt-3 inline-flex items-center gap-1.5 rounded-xl bg-[#FA500F] px-3.5 py-1.5 text-[12px] font-semibold text-white hover:bg-[#D93F06]"
          >
            <Zap className="h-3.5 w-3.5" />
            Ouvrir Changement de plan →
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-3.5">
      <p className="text-[12.5px] text-[#6C6962]">
        Édition directe de la fiche — recalcule automatiquement la complétude et retire les plans
        devenus obsolètes si nécessaire.
      </p>

      <div>
        <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">Client</label>
        <input
          value={pCustomer}
          onChange={(e) => {
            setIsPatchDirty(true);
            setPCustomer(e.target.value);
          }}
          className="w-full rounded-lg border border-[#E6E2D8] px-3 py-2 text-[13px] outline-none focus:border-[#FA500F]"
        />
      </div>

      <div className="grid grid-cols-2 gap-3">
        <div>
          <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">Date début</label>
          <input
            type="date"
            value={pStart}
            onChange={(e) => {
              setIsPatchDirty(true);
              setPStart(e.target.value);
            }}
            className="font-mono-num w-full rounded-lg border border-[#E6E2D8] px-3 py-2 text-[13px] outline-none focus:border-[#FA500F]"
          />
        </div>
        <div>
          <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">Date fin</label>
          <input
            type="date"
            value={pEnd}
            onChange={(e) => {
              setIsPatchDirty(true);
              setPEnd(e.target.value);
            }}
            className="font-mono-num w-full rounded-lg border border-[#E6E2D8] px-3 py-2 text-[13px] outline-none focus:border-[#FA500F]"
          />
        </div>
      </div>

      <div className="grid grid-cols-2 gap-3">
        <div>
          <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
            Effectif (Headcount)
          </label>
          <input
            type="number"
            min={1}
            value={pHc}
            onChange={(e) => {
              setIsPatchDirty(true);
              setPHc(Math.max(1, Number(e.target.value)));
            }}
            className="font-mono-num w-full rounded-lg border border-[#E6E2D8] px-3 py-2 text-[13px] outline-none focus:border-[#FA500F]"
          />
        </div>
        {request.kind === "workshop" ? (
          <div>
            <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
              Durée Workshop (heures)
            </label>
            <input
              type="number"
              step={0.5}
              min={0.5}
              max={8}
              value={pAdhocHours}
              onChange={(e) => {
                setIsPatchDirty(true);
                setPAdhocHours(Number(e.target.value));
              }}
              className="font-mono-num w-full rounded-lg border border-[#E6E2D8] px-3 py-2 text-[13px] outline-none focus:border-[#FA500F]"
            />
          </div>
        ) : (
          <div>
            <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
              FTE par poste
            </label>
            <input
              type="number"
              step={0.1}
              min={0}
              max={1}
              value={pFte}
              onChange={(e) => {
                setIsPatchDirty(true);
                setPFte(Number(e.target.value));
              }}
              className="font-mono-num w-full rounded-lg border border-[#E6E2D8] px-3 py-2 text-[13px] outline-none focus:border-[#FA500F]"
            />
          </div>
        )}
      </div>

      <div className="grid grid-cols-3 gap-3">
        <div>
          <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">Région</label>
          <select
            value={pRegion}
            onChange={(e) => {
              setIsPatchDirty(true);
              setPRegion(e.target.value);
            }}
            className="w-full rounded-lg border border-[#E6E2D8] px-2.5 py-2 text-[13px] outline-none focus:border-[#FA500F]"
          >
            <option value="">—</option>
            {["EMEA", "NA", "APAC", "LATAM", "GLOBAL"].map((rg) => (
              <option key={rg} value={rg}>
                {rg}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">Mode</label>
          <select
            value={pMode}
            onChange={(e) => {
              setIsPatchDirty(true);
              setPMode(e.target.value);
            }}
            className="w-full rounded-lg border border-[#E6E2D8] px-2.5 py-2 text-[13px] outline-none focus:border-[#FA500F]"
          >
            <option value="">—</option>
            <option value="remote_ok">Remote OK</option>
            <option value="hybrid">Hybride</option>
            <option value="hard_onsite">Sur site</option>
          </select>
        </div>
        <div>
          <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">Ville</label>
          <input
            value={pMode === "remote_ok" ? "" : pCity}
            disabled={pMode === "remote_ok"}
            onChange={(e) => {
              setIsPatchDirty(true);
              setPCity(e.target.value);
            }}
            placeholder="Paris, Berlin..."
            className="w-full rounded-lg border border-[#E6E2D8] px-3 py-2 text-[13px] outline-none focus:border-[#FA500F] disabled:opacity-50"
          />
        </div>
      </div>

      <div>
        <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
          Skills canoniques
        </label>
        <div className="flex flex-wrap items-center gap-1.5 rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] p-2.5">
          {pSkills.map((sk) => (
            <span
              key={sk}
              className="font-mono-num inline-flex items-center gap-1 rounded-md border border-[#D2CDC0] bg-white px-2 py-0.5 text-[11px]"
            >
              {sk}
              <button
                type="button"
                onClick={() => {
                  setIsPatchDirty(true);
                  setPSkills(pSkills.filter((s) => s !== sk));
                }}
                className="text-[#6C6962] hover:text-[#E11D48]"
              >
                ×
              </button>
            </span>
          ))}
          <select
            value=""
            onChange={(e) => {
              if (e.target.value) {
                setIsPatchDirty(true);
                setPSkills([...pSkills, e.target.value]);
              }
            }}
            className="font-mono-num rounded-md border border-dashed border-[#D2CDC0] bg-transparent px-2 py-0.5 text-[11px] font-medium text-[#FA500F] outline-none"
          >
            <option value="">+ Skill</option>
            {availableSkills.map((s) => (
              <option key={s.slug} value={s.slug}>
                {s.display_name} ({s.slug})
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="flex justify-end gap-2 pt-2">
        <button
          type="button"
          onClick={onClose}
          className="rounded-xl border border-[#E6E2D8] bg-white px-3.5 py-2 text-[12.5px] font-semibold text-[#383733]"
        >
          Fermer
        </button>
        <button
          type="button"
          disabled={saving}
          onClick={handleSavePatch}
          className="inline-flex items-center gap-1.5 rounded-xl bg-[#FA500F] px-4 py-2 text-[12.5px] font-semibold text-white hover:bg-[#D93F06] disabled:opacity-50"
        >
          {saving && <Loader2 className="h-4 w-4 animate-spin" />}
          Enregistrer les modifications
        </button>
      </div>
    </div>
  );
}

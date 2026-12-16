import { useEffect, useState } from "react";
import { Loader2, Search, UserCheck } from "lucide-react";
import { api } from "../../api/client";
import type { PersonSummary } from "../../types";

interface TalentDirectoryViewProps {
  onImpersonateSpecialist: (person: { id: string; name: string }) => void;
}

const PAGE_STEP = 50;

export function TalentDirectoryView({ onImpersonateSpecialist }: TalentDirectoryViewProps) {
  const [region, setRegion] = useState("ALL");
  const [search, setSearch] = useState("");
  const [people, setPeople] = useState<PersonSummary[]>([]);
  const [totalActive, setTotalActive] = useState(0);
  const [totalMatching, setTotalMatching] = useState(0);
  const [visibleCount, setVisibleCount] = useState(PAGE_STEP);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    setVisibleCount(PAGE_STEP);
    const tmr = setTimeout(() => {
      setLoading(true);
      api
        .listPeople({ region, search: search.trim() || undefined, limit: 450 })
        .then((res) => {
          setPeople(res.people);
          setTotalActive(res.total_active);
          setTotalMatching(res.total_matching);
        })
        .catch(() => {})
        .finally(() => setLoading(false));
    }, 150);
    return () => clearTimeout(tmr);
  }, [region, search]);

  const displayed = people.slice(0, visibleCount);
  const remaining = Math.max(0, people.length - displayed.length);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="relative w-full max-w-sm">
          <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-[#6C6962]" />
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder={`Rechercher parmi ${totalActive || 420} profils (nom, rôle, ville)...`}
            className="w-full rounded-xl border border-[#E6E2D8] bg-white py-2 pl-9 pr-3 text-[13px] outline-none focus:border-[#FA500F]"
          />
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <div className="inline-flex rounded-xl border border-[#E6E2D8] bg-[#F3F1EA] p-0.5">
            {["ALL", "EMEA", "NA", "APAC", "LATAM"].map((rg) => (
              <button
                key={rg}
                type="button"
                onClick={() => setRegion(rg)}
                className={`rounded-lg px-3 py-1 text-[12px] font-semibold transition ${
                  region === rg ? "bg-white text-[#141413] shadow-xs" : "text-[#6C6962]"
                }`}
              >
                {rg === "ALL" ? "Toutes" : rg}
              </button>
            ))}
          </div>
          <span className="font-mono-num text-[11.5px] text-[#6C6962]">
            {displayed.length} affichés · {totalMatching} / {totalActive}
          </span>
        </div>
      </div>

      {loading ? (
        <div className="flex items-center gap-2 rounded-2xl border border-[#E6E2D8] bg-white p-6 text-[13px] text-[#6C6962]">
          <Loader2 className="h-4 w-4 animate-spin text-[#FA500F]" />
          Chargement du vivier...
        </div>
      ) : (
        <>
          <div className="space-y-2">
            {displayed.map((p) => (
              <div
                key={p.id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[#E6E2D8] bg-white px-4 py-3 transition hover:border-[#C7C1B5]"
              >
                <div>
                  <div className="flex items-center gap-2">
                    <strong className="text-[13.5px] text-[#141413]">{p.full_name}</strong>
                    <span className="font-mono-num rounded bg-[#F6F4EE] px-1.5 py-0.5 text-[10.5px] uppercase text-[#6C6962]">
                      {p.seniority}
                    </span>
                    {(p.pending_options_count ?? 0) > 0 && (
                      <span className="font-mono-num rounded-full bg-[#FFF1EB] px-2 py-0.5 text-[10px] font-semibold text-[#C23B07]">
                        {p.pending_options_count} option(s) en attente
                      </span>
                    )}
                  </div>
                  <div className="text-[12px] text-[#6C6962]">
                    {p.role_title} · {p.city} ({p.region})
                    {p.open_to_adhoc ? " · Open Workshops" : ""}
                  </div>
                </div>

                <button
                  type="button"
                  onClick={() => onImpersonateSpecialist({ id: p.id, name: p.full_name })}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] px-3 py-1.5 text-[12px] font-semibold text-[#141413] transition hover:border-[#059669] hover:bg-[#ECFDF5] hover:text-[#047857]"
                >
                  <UserCheck className="h-3.5 w-3.5" />
                  Incarner ce specialist
                </button>
              </div>
            ))}
          </div>

          {remaining > 0 && (
            <div className="flex items-center justify-center gap-2.5 pt-2">
              <button
                type="button"
                onClick={() => setVisibleCount((n) => n + PAGE_STEP)}
                className="rounded-xl border border-[#E6E2D8] bg-white px-4 py-2 text-[12.5px] font-semibold text-[#141413] transition hover:border-[#D2CDC0] hover:bg-[#F6F4EE]"
              >
                Afficher +{Math.min(PAGE_STEP, remaining)} ({remaining} restants)
              </button>
              <button
                type="button"
                onClick={() => setVisibleCount(people.length)}
                className="rounded-xl bg-[#141413] px-4 py-2 text-[12.5px] font-semibold text-white transition hover:bg-[#FA500F]"
              >
                Tout afficher ({people.length})
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

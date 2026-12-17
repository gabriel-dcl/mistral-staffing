import { useEffect, useState } from "react";
import { Calendar, Check, Download, ExternalLink, Loader2, ShieldAlert, X } from "lucide-react";
import { api } from "../../api/client";
import type { SpecialistInboxData, UnavailabilityReason } from "../../types";
import { StatusPill } from "../ui/StatusPill";

interface SpecialistStudioProps {
  activePage: string;
  personId: string;
  refreshTick: number;
  onRefreshAll: () => void;
  onToast: (text: string, kind?: "ok" | "error") => void;
}

export function SpecialistStudio({
  activePage,
  personId,
  refreshTick,
  onRefreshAll,
  onToast,
}: SpecialistStudioProps) {
  const [data, setData] = useState<SpecialistInboxData | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [declineTargetId, setDeclineTargetId] = useState<string | null>(null);
  const [declineNote, setDeclineNote] = useState("");

  // R7 Unavailability form
  const [unavailProjectId, setUnavailProjectId] = useState("");
  const [unavailDate, setUnavailDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [unavailReason, setUnavailReason] = useState<UnavailabilityReason>("pto");

  useEffect(() => {
    setLoading(true);
    api
      .getSpecialistInbox(personId)
      .then((res) => {
        setData(res);
        const firstConfirmed = res.allocations.find((a) => a.status === "confirmed");
        if (firstConfirmed?.project_id) {
          setUnavailProjectId((prev) => prev || firstConfirmed.project_id || "");
        }
      })
      .catch((err) => onToast(err instanceof Error ? err.message : "Erreur inbox", "error"))
      .finally(() => setLoading(false));
  }, [personId, refreshTick, onToast]);

  const handleCheckin = async (
    allocId: string,
    decision: "approved" | "declined_with_constraint"
  ) => {
    setBusyId(allocId);
    try {
      const res = await api.staffCheckin(
        allocId,
        decision,
        decision === "declined_with_constraint"
          ? declineNote.trim() || "Indisponibilité personnelle"
          : undefined
      );
      setDeclineTargetId(null);
      setDeclineNote("");
      if (decision === "approved") {
        if (res.auto_confirmed) {
          onToast("🎉 Mission confirmée automatiquement dans ton planning !");
        } else if (res.promoted_to_al) {
          onToast("✓ Équipe 100 % OK — plan envoyé automatiquement à l'Account Lead !");
        } else {
          onToast("✓ Accord enregistré — en attente des autres spécialistes du plan.");
        }
      } else {
        onToast("Option déclinée — soft-hold libéré et remplaçant recalculé côté SM !");
      }
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur check-in", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleUnavailability = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!unavailProjectId || !unavailDate) return;
    setBusyId("r7");
    try {
      const result = await api.reportUnavailability(personId, unavailProjectId, unavailDate, unavailReason);
      if (!result.applied.applied) {
        onToast(result.evaluated.clarification_question || "Indisponibilité non enregistrée. Vérifie le projet et la date.", "error");
        return;
      }
      onToast("Indisponibilité enregistrée. Les missions concernées ont été mises à jour.");
      onRefreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Erreur lors du signalement d'indisponibilité", "error");
    } finally {
      setBusyId(null);
    }
  };

  if (loading && !data) {
    return (
      <div className="flex items-center gap-2 rounded-2xl border border-[#E6E2D8] bg-white p-6 text-[13px] text-[#6C6962]">
        <Loader2 className="h-4 w-4 animate-spin text-[#FA500F]" />
        Chargement de l&apos;espace specialist...
      </div>
    );
  }
  if (!data) return null;

  const proposedAllocs = data.allocations.filter((a) => a.status === "proposed");
  const confirmedAllocs = data.allocations.filter(
    (a) => a.status === "confirmed" || a.status === "completed"
  );
  const confirmedProjectsMap = new Map<string, string>();
  for (const a of data.allocations) {
    if (a.status === "confirmed" && a.project_id) {
      confirmedProjectsMap.set(a.project_id, `${a.customer_name} — ${a.project_title}`);
    }
  }
  const confirmedProjects = Array.from(confirmedProjectsMap.entries());

  if (activePage === "schedule") {
    return (
      <div className="grid max-w-5xl grid-cols-1 gap-4 lg:grid-cols-[1.25fr_1fr]">
        <section className="rounded-2xl border border-[#E6E2D8] bg-white p-5">
          <h3 className="font-display text-[15px] font-bold text-[#141413]">
            Missions confirmées de {data.person.full_name}
          </h3>
          <div className="mt-3 space-y-2.5">
            {confirmedAllocs.length === 0 ? (
              <p className="text-[13px] text-[#6C6962]">Aucune mission confirmée pour l&apos;instant.</p>
            ) : (
              confirmedAllocs.map((a) => (
                <div
                  key={a.id}
                  className="rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] p-3.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <strong className="text-[13.5px] text-[#141413]">
                      {a.customer_name} — {a.project_title}
                    </strong>
                    <StatusPill status={a.status} />
                  </div>
                  <div className="font-mono-num mt-1 text-[11.5px] text-[#6C6962]">
                    {a.start_date} → {a.end_date} ·{" "}
                    {a.kind === "workshop" && a.allocated_fte <= 0
                      ? `Workshop ${a.adhoc_hours || 1}h`
                      : `${Math.round(a.allocated_fte * 100)}% FTE`}{" "}
                    · {a.role_in_slot}
                  </div>
                  <div className="mt-2.5 flex flex-wrap gap-2">
                    {a.ics_url && (
                      <a
                        href={a.ics_url}
                        className="inline-flex items-center gap-1 rounded-lg border border-[#E6E2D8] bg-white px-2.5 py-1 text-[11.5px] font-semibold text-[#141413] hover:bg-[#F6F4EE]"
                      >
                        <Download className="h-3.5 w-3.5" />
                        Exporter .ics
                      </a>
                    )}
                    {a.google_calendar_url && (
                      <a
                        href={a.google_calendar_url}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 rounded-lg border border-[#E6E2D8] bg-white px-2.5 py-1 text-[11.5px] font-semibold text-[#141413] hover:bg-[#F6F4EE]"
                      >
                        <ExternalLink className="h-3.5 w-3.5" />
                        Google Calendar
                      </a>
                    )}
                  </div>
                </div>
              ))
            )}
          </div>
        </section>

        <section className="rounded-2xl border border-[#FDE68A] bg-[#FFFBF5] p-5">
          <div className="flex items-center gap-2 text-[#B45309]">
            <ShieldAlert className="h-4 w-4" />
            <h3 className="font-display text-[15px] font-bold text-[#141413]">
              Signaler une indisponibilité imprévue
            </h3>
          </div>
          <p className="mt-1.5 text-[12.5px] text-[#6C6962]">
            Ton absence s’applique à toutes tes missions sur la période restante de l’affectation
            sélectionnée. Les jours déjà travaillés et les affectations de tes collègues sont conservés.
          </p>

          <form onSubmit={handleUnavailability} className="mt-4 space-y-3">
            <div>
              <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
                Projet confirmé concerné
              </label>
              <select
                value={unavailProjectId}
                onChange={(e) => setUnavailProjectId(e.target.value)}
                className="w-full rounded-lg border border-[#E6E2D8] bg-white px-3 py-2 text-[13px] outline-none focus:border-[#FA500F]"
              >
                <option value="">— Sélectionner un projet —</option>
                {confirmedProjects.map(([pid, label]) => (
                  <option key={pid} value={pid}>
                    {label}
                  </option>
                ))}
              </select>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
                  À partir du
                </label>
                <input
                  type="date"
                  value={unavailDate}
                  onChange={(e) => setUnavailDate(e.target.value)}
                  className="font-mono-num w-full rounded-lg border border-[#E6E2D8] bg-white px-3 py-2 text-[13px] outline-none focus:border-[#FA500F]"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11.5px] font-semibold text-[#6C6962]">
                  Catégorie
                </label>
                <select
                  value={unavailReason}
                  onChange={(e) => setUnavailReason(e.target.value as UnavailabilityReason)}
                  className="w-full rounded-lg border border-[#E6E2D8] bg-white px-3 py-2 text-[13px] outline-none focus:border-[#FA500F]"
                >
                  <option value="pto">pto (Congés)</option>
                  <option value="sick">sick (Arrêt)</option>
                  <option value="training">training (Formation)</option>
                  <option value="unavailable">unavailable (Autre)</option>
                </select>
              </div>
            </div>

            <button
              type="submit"
              disabled={!unavailProjectId || busyId === "r7"}
              className="inline-flex w-full items-center justify-center gap-1.5 rounded-xl bg-[#141413] px-4 py-2 text-[12.5px] font-semibold text-white transition hover:bg-[#FA500F] disabled:opacity-45"
            >
              {busyId === "r7" && <Loader2 className="h-4 w-4 animate-spin" />}
              Signaler mon absence
            </button>
          </form>
        </section>
      </div>
    );
  }

  if (activePage === "mybriefs") {
    return (
      <div className="max-w-3xl space-y-3">
        {data.briefs.length === 0 ? (
          <div className="rounded-2xl border border-[#E6E2D8] bg-white p-8 text-center text-[13px] text-[#6C6962]">
            Aucun brief mission ou handover généré pour {data.person.full_name}.
          </div>
        ) : (
          data.briefs.map((b) => (
            <article key={b.id} className="rounded-2xl border border-[#E6E2D8] bg-white p-5">
              <div className="mb-2 flex items-center justify-between gap-2">
                <h3 className="font-display text-[15px] font-bold text-[#141413]">
                  {b.customer_name || b.project_id} — {b.recipient_role}
                </h3>
                <span className="font-mono-num rounded-full bg-[#ECFDF5] px-2.5 py-0.5 text-[10.5px] font-semibold text-[#047857]">
                  {b.recipient_role} · Cloisonné
                </span>
              </div>
              <div className="whitespace-pre-wrap text-[13px] leading-relaxed text-[#383733]">
                {b.content_md}
              </div>
            </article>
          ))
        )}
      </div>
    );
  }

  if (activePage === "profile") {
    const avail = data.current_month_availability;
    return (
      <div className="max-w-3xl space-y-4">
        <div className="rounded-2xl border border-[#E6E2D8] bg-white p-5">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h3 className="font-display text-[18px] font-bold text-[#141413]">
                {data.person.full_name}
              </h3>
              <p className="text-[13px] text-[#6C6962]">
                {data.person.role_title} ({data.person.seniority}) · {data.person.city},{" "}
                {data.person.region}
              </p>
            </div>
            <span className="font-mono-num rounded-full bg-[#ECFDF5] px-3 py-1 text-[11px] font-semibold text-[#047857]">
              {data.person.open_to_adhoc ? "Open Workshops Ad-Hoc (R4)" : "Delivery Focus"}
            </span>
          </div>

          <div className="mt-4 grid grid-cols-3 gap-3 rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] p-3.5">
            <div>
              <div className="text-[11px] text-[#6C6962]">Mois analysé</div>
              <div className="font-mono-num text-[15px] font-bold text-[#141413]">
                {data.availability_month}
              </div>
            </div>
            <div>
              <div className="text-[11px] text-[#6C6962]">Charge max réservée</div>
              <div className="font-mono-num text-[15px] font-bold text-[#141413]">
                {Math.round(avail.max_booked_fte * 100)}% FTE
              </div>
            </div>
            <div>
              <div className="text-[11px] text-[#6C6962]">Capacité libre moy.</div>
              <div className="font-mono-num text-[15px] font-bold text-[#059669]">
                {Math.round(avail.avg_free_fte * 100)}% FTE
              </div>
            </div>
          </div>

          <h4 className="mt-5 text-[12.5px] font-bold text-[#141413]">
            Compétences vérifiées ({data.skills.length})
          </h4>
          <div className="mt-2.5 grid grid-cols-1 gap-2 sm:grid-cols-2">
            {data.skills.map((s) => (
              <div
                key={s.slug}
                className="flex items-center justify-between rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] px-3 py-2"
              >
                <div>
                  <div className="text-[12.5px] font-semibold text-[#141413]">{s.display_name}</div>
                  <div className="font-mono-num text-[10.5px] text-[#6C6962]">{s.slug}</div>
                </div>
                <span className="font-mono-num rounded-md bg-white px-2 py-0.5 text-[11px] font-semibold text-[#141413] border border-[#E6E2D8]">
                  {s.proficiency}/5
                </span>
              </div>
            ))}
          </div>
        </div>
      </div>
    );
  }

  // Default page: INBOX
  return (
    <div className="max-w-3xl space-y-4">
      <div className="flex items-center justify-between rounded-2xl border border-[#E6E2D8] bg-white px-4 py-3 text-[12.5px]">
        <span>
          Connecté en tant que <strong>{data.person.full_name}</strong> ({data.person.role_title})
        </span>
        <span className="font-mono-num text-[#6C6962]">
          Charge {data.availability_month} :{" "}
          <strong>{Math.round(data.current_month_availability.max_booked_fte * 100)}% FTE</strong>
        </span>
      </div>

      {proposedAllocs.length === 0 ? (
        <div className="rounded-2xl border border-[#E6E2D8] bg-white p-8 text-center">
          <div className="font-display text-[15.5px] font-bold text-[#141413]">
            Boîte de réception à jour
          </div>
          <p className="mt-1 text-[13px] text-[#6C6962]">
            Aucune option proposée en attente de réponse pour {data.person.full_name}.
          </p>
        </div>
      ) : (
        proposedAllocs.map((a) => {
          const isBusy = busyId === a.id;
          return (
            <article
              key={a.id}
              className="rounded-2xl border border-[#FA500F]/50 bg-white p-5 shadow-sm"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <StatusPill status={a.staff_approval_status} label={`CHECK-IN · ${a.staff_approval_status.toUpperCase()}`} />
                <span className="font-mono-num text-[11.5px] text-[#6C6962]">
                  {a.start_date} → {a.end_date} ·{" "}
                  {a.kind === "workshop" && a.allocated_fte <= 0
                    ? `Workshop ${a.adhoc_hours || 1}h`
                    : `${Math.round(a.allocated_fte * 100)}% FTE`}
                </span>
              </div>
              <h3 className="font-display mt-2 text-[16px] font-bold text-[#141413]">
                {a.customer_name} — {a.project_title}
              </h3>
              <p className="mt-1 text-[12.5px] text-[#6C6962]">
                Rôle : <strong>{a.role_in_slot}</strong> · Mode : {a.work_mode || "—"}
                {a.city ? ` (${a.city})` : ""} · Skills : {a.skills_summary || "—"}
              </p>

              {declineTargetId === a.id && (
                <div className="mt-3 flex flex-wrap gap-2">
                  <input
                    value={declineNote}
                    onChange={(e) => setDeclineNote(e.target.value)}
                    placeholder="Contrainte confidentielle (visible Staffing Manager uniquement, jamais le client)..."
                    className="flex-1 rounded-lg border border-[#E6E2D8] px-3 py-1.5 text-[12.5px] outline-none focus:border-[#FA500F]"
                  />
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() => handleCheckin(a.id, "declined_with_constraint")}
                    className="rounded-lg bg-[#E11D48] px-3 py-1.5 text-[12px] font-semibold text-white hover:bg-[#BE123C]"
                  >
                    Confirmer déclin
                  </button>
                </div>
              )}

              <div className="mt-4 flex flex-wrap items-center gap-2">
                {a.staff_approval_status !== "approved" && (
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() => handleCheckin(a.id, "approved")}
                    className="inline-flex items-center gap-1.5 rounded-xl bg-[#FA500F] px-4 py-2 text-[12.5px] font-semibold text-white hover:bg-[#D93F06] disabled:opacity-50"
                  >
                    {isBusy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />}
                    Accepter cette mission
                  </button>
                )}
                <button
                  type="button"
                  disabled={isBusy}
                  onClick={() => setDeclineTargetId(declineTargetId === a.id ? null : a.id)}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-[#E6E2D8] bg-white px-3.5 py-2 text-[12.5px] font-semibold text-[#141413] hover:bg-[#F6F4EE]"
                >
                  <X className="h-4 w-4" />
                  Décliner avec contrainte
                </button>
                {a.ics_url && (
                  <a
                    href={a.ics_url}
                    className="inline-flex items-center gap-1 rounded-xl border border-[#E6E2D8] bg-[#FAF9F5] px-3 py-2 text-[12px] font-semibold text-[#383733] hover:bg-[#F3F1EA]"
                  >
                    <Calendar className="h-3.5 w-3.5" />
                    .ics
                  </a>
                )}
              </div>
            </article>
          );
        })
      )}

      {data.recent_declines.length > 0 && (
        <div className="rounded-2xl border border-[#E6E2D8] bg-white p-4">
          <div className="text-[12px] font-bold text-[#6C6962]">Déclins récents enregistrés</div>
          <div className="mt-2 space-y-1.5">
            {data.recent_declines.map((d) => (
              <div key={d.id} className="text-[12.5px] text-[#383733]">
                <strong>{d.customer_name}</strong> ({d.start_date} → {d.end_date})
                {d.staff_feedback ? ` — « ${d.staff_feedback} »` : ""}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

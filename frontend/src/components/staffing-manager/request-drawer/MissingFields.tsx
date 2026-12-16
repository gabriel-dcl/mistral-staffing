const FIELD_LABELS: Record<string, string> = {
  start_date: "Date de début",
  end_date: "Date de fin",
  workshop_datetime_iso: "Date de l’atelier",
  adhoc_hours: "Durée de l’atelier",
  region: "Région",
  city: "Ville",
  work_mode: "Mode de travail",
  skills: "Compétences",
  fte_per_slot: "Charge par personne",
  headcount_needed: "Nombre de personnes",
  customer_name: "Client",
};

export function MissingFields({ fields, onEdit }: { fields: string[]; onEdit?: () => void }) {
  return (
    <section className="mb-4 rounded-xl border border-amber-200 bg-[#FFFBEB] p-4 text-sm text-[#92400E]">
      <h3 className="font-semibold">Informations à compléter avant la recherche</h3>
      <ul className="mt-1 list-inside list-disc">
        {fields.map((field) => <li key={field}>{FIELD_LABELS[field] ?? field}</li>)}
      </ul>
      {onEdit && (
        <button type="button" className="mt-3 font-semibold underline" onClick={onEdit}>
          Compléter la demande
        </button>
      )}
    </section>
  );
}

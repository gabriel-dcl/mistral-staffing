import type { PatchRequestPayload, RegionCode, RequestItem, WorkMode } from "../types";

export function extractRequestSkills(req: Pick<RequestItem, "search_expansion" | "skills_summary">): string[] {
  const explicit = [
    ...(req.search_expansion?.explicit_primary_skills ?? []),
    ...(req.search_expansion?.emerging_skills ?? []),
  ];
  const skills = explicit.length ? explicit : (req.skills_summary || "").split(",");
  return [...new Set(skills.map((skill) => skill.trim()).filter(Boolean))];
}

export function staffingDraft(customer: string, request: RequestItem) {
  return {
    customer: customer.trim(),
    start: (request.start_date || "").slice(0, 10),
    end: (request.end_date || "").slice(0, 10),
    hc: request.headcount_needed || 1,
    fte: request.fte_per_slot ?? 1,
    adhocHours: request.adhoc_hours ?? 0,
    region: request.region || "",
    mode: request.work_mode || "",
    city: request.work_mode === "remote_ok" ? "" : (request.city || "").trim(),
    skills: extractRequestSkills(request),
    kind: request.kind,
  };
}

export type StaffingDraft = ReturnType<typeof staffingDraft>;

// Diff the exact view the manager edited. The full summary can also include
// implicit skills supplied by a job, which a skills PATCH would overwrite.
export function buildStaffingPatch(base: StaffingDraft, edited: StaffingDraft): PatchRequestPayload {
  const patch: PatchRequestPayload = {};
  const name = edited.customer.trim();
  if (name && name !== base.customer) patch.customer_name = name;
  if (edited.start !== base.start) patch.start_date = edited.start || null;
  if (edited.end !== base.end) patch.end_date = edited.end || null;
  if (edited.hc !== base.hc) patch.headcount_needed = edited.hc;
  if (base.kind === "workshop") {
    if (Math.abs(edited.adhocHours - base.adhocHours) > 1e-4) patch.adhoc_hours = edited.adhocHours;
  } else if (Math.abs(edited.fte - base.fte) > 1e-4) {
    patch.fte_per_slot = edited.fte;
  }
  if (edited.region !== base.region) patch.region = (edited.region || null) as RegionCode | null;
  if (edited.mode !== base.mode) patch.work_mode = (edited.mode || null) as WorkMode | null;
  const city = edited.mode === "remote_ok" ? "" : edited.city.trim();
  if (city !== base.city) patch.city = city || null;
  if (edited.skills.length !== base.skills.length || edited.skills.some((s) => !base.skills.includes(s))) {
    patch.primary_skill_slugs = edited.skills;
  }
  return patch;
}

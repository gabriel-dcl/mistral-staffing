/* Typed HTTP API client for Mistral Staffing FastAPI backend. */

import type {
  ApplyChangeResponse,
  AssignReplacementResponse,
  ComputedPlanOption,
  ConfirmPlanResponse,
  DemoScenario,
  HealthInfo,
  LeadershipDashboardData,
  LeadershipQAResponse,
  PatchRequestPayload,
  PatchRequestResponse,
  PersonSummary,
  PlansResponse,
  ProjectQueueItem,
  ReplacementCandidatesResponse,
  SpecialistInboxData,
  TaxonomyJob,
  TaxonomySkill,
  ThreadItem,
  ThreadMessageResponse,
  UnavailabilityReason,
} from "../types";

export async function apiJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    ...init,
  });
  if (!res.ok) {
    const body = await res.text();
    let msg = body;
    try {
      const parsed = JSON.parse(body);
      if (typeof parsed.detail === "string") {
        msg = parsed.detail;
      } else if (Array.isArray(parsed.detail)) {
        msg = parsed.detail.map((d: { msg?: string }) => d.msg || JSON.stringify(d)).join("; ");
      }
    } catch {
      /* keep raw text */
    }
    throw new Error(msg || `HTTP ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  getHealth: () => apiJson<HealthInfo>("/api/health"),

  // Taxonomy
  getTaxonomySkills: () =>
    apiJson<{ count: number; categories: string[]; skills: TaxonomySkill[] }>("/api/taxonomy/skills"),
  getTaxonomyJobs: () =>
    apiJson<{ count: number; jobs: TaxonomyJob[]; languages: { code: string; display_name: string }[] }>(
      "/api/taxonomy/jobs"
    ),

  // Intake & Threads (Account Lead)
  listThreads: () => apiJson<{ threads: ThreadItem[] }>("/api/intake/threads"),
  getThread: (threadId: string) => apiJson<ThreadItem>(`/api/intake/threads/${encodeURIComponent(threadId)}`),
  createThread: (accountLeadName = "Gabriel Moreau (Account Lead)") =>
    apiJson<{ thread_id: string; account_lead_name: string; messages: [] }>("/api/intake/threads", {
      method: "POST",
      body: JSON.stringify({ account_lead_name: accountLeadName }),
    }),
  sendThreadMessage: (threadId: string, message: string, senderName = "Gabriel Moreau (Account Lead)") =>
    apiJson<ThreadMessageResponse>(`/api/intake/threads/${encodeURIComponent(threadId)}/message`, {
      method: "POST",
      body: JSON.stringify({ message, sender_name: senderName }),
    }),

  // Staffing Queue, Matching, Patch, Propose, Approvals, Confirm, Cutover
  getQueue: (opts?: { includeSeed?: boolean; includeInternalBriefs?: boolean }) => {
    const q = new URLSearchParams();
    if (opts?.includeSeed) q.set("include_seed", "true");
    if (opts?.includeInternalBriefs === false) q.set("include_internal_briefs", "false");
    const qs = q.toString();
    return apiJson<{ projects: ProjectQueueItem[] }>(`/api/staffing/queue${qs ? `?${qs}` : ""}`);
  },
  patchRequest: (requestId: string, payload: PatchRequestPayload) =>
    apiJson<PatchRequestResponse>(`/api/staffing/requests/${encodeURIComponent(requestId)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  getRequestPlans: (requestId: string, upgrade = false) =>
    apiJson<PlansResponse>(
      `/api/staffing/requests/${encodeURIComponent(requestId)}/plans${upgrade ? "?upgrade=true" : ""}`
    ),
  proposePlan: (requestId: string, plan: ComputedPlanOption, sendToAl = false) =>
    apiJson<{ plan_id: string; status: string; al_approval_status: string }>(
      `/api/staffing/requests/${encodeURIComponent(requestId)}/propose`,
      {
        method: "POST",
        body: JSON.stringify({ plan, send_to_al: sendToAl }),
      }
    ),
  escalateUnfilled: (requestId: string, reason: string) =>
    apiJson<Record<string, unknown>>(`/api/staffing/requests/${encodeURIComponent(requestId)}/escalate-unfilled`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  decidePlanByAL: (planId: string, decision: "approved" | "rejected", reason?: string) =>
    apiJson<{
      plan_id: string;
      al_approval_status: string;
      auto_confirmed?: boolean;
      auto_confirm_error?: string | null;
    }>(`/api/staffing/plans/${encodeURIComponent(planId)}/al-decision`, {
      method: "POST",
      body: JSON.stringify({ decision, reason: reason || null }),
    }),
  withdrawPlan: (planId: string, reason?: string) =>
    apiJson<Record<string, unknown>>(`/api/staffing/plans/${encodeURIComponent(planId)}/withdraw`, {
      method: "POST",
      body: JSON.stringify({ reason: reason || null }),
    }),
  confirmPlan: (planId: string, forceStaffApproval = false) =>
    apiJson<ConfirmPlanResponse>(`/api/staffing/plans/${encodeURIComponent(planId)}/confirm`, {
      method: "POST",
      body: JSON.stringify({ force_staff_approval: forceStaffApproval }),
    }),
  getReplacementCandidates: (requestId: string) =>
    apiJson<ReplacementCandidatesResponse>(
      `/api/staffing/requests/${encodeURIComponent(requestId)}/replacement-candidates`
    ),
  assignReplacement: (payload: {
    request_id: string;
    slot_index: number;
    person_id: string;
    start_date: string;
    end_date: string;
    allocated_fte: number;
  }) =>
    apiJson<AssignReplacementResponse>("/api/staffing/assign-replacement", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  applyChangeOnProject: (projectId: string, message: string) =>
    apiJson<ApplyChangeResponse>(`/api/staffing/projects/${encodeURIComponent(projectId)}/apply-change`, {
      method: "POST",
      body: JSON.stringify({ message }),
    }),

  // Briefs (T4)
  generateProjectBriefs: (
    projectId: string,
    outputLanguage: "fr" | "en" = "fr",
    freeTextNotes = "",
    includeInternal = true
  ) =>
    apiJson<Record<string, unknown>>(
      `/api/briefs/projects/${encodeURIComponent(projectId)}/generate-all${includeInternal ? "" : "?include_internal=false"}`,
      {
        method: "POST",
        body: JSON.stringify({ output_language: outputLanguage, free_text_notes: freeTextNotes }),
      }
    ),

  // Talent & Specialist
  listPeople: (params?: { region?: string; search?: string; limit?: number }) => {
    const q = new URLSearchParams();
    if (params?.region && params.region !== "ALL") q.set("region", params.region);
    if (params?.search) q.set("search", params.search);
    q.set("limit", String(params?.limit ?? 60));
    return apiJson<{ total_active: number; total_matching: number; people: PersonSummary[] }>(
      `/api/talent/people?${q.toString()}`
    );
  },
  getSpecialistInbox: (personId: string) =>
    apiJson<SpecialistInboxData>(`/api/talent/people/${encodeURIComponent(personId)}/inbox`),
  staffCheckin: (allocationId: string, decision: "approved" | "declined_with_constraint", feedback?: string) =>
    apiJson<{
      allocation_id: string;
      staff_approval_status: string;
      promoted_to_al?: boolean;
      auto_confirmed?: boolean;
      plan_superseded?: boolean;
    }>(`/api/staffing/allocations/${encodeURIComponent(allocationId)}/staff-checkin`, {
      method: "POST",
      body: JSON.stringify({ decision, feedback: feedback || null }),
    }),
  reportUnavailability: (personId: string, projectId: string, effectiveDate: string, reason: UnavailabilityReason) =>
    apiJson<Pick<ApplyChangeResponse, "applied" | "evaluated">>(`/api/talent/people/${encodeURIComponent(personId)}/unavailability`, {
      method: "POST",
      body: JSON.stringify({ project_id: projectId, effective_date: effectiveDate, reason }),
    }),

  // Leadership Analytics (R8 / R9 / T5) & Demo Reset
  getDashboard: (month?: string, region?: string) => {
    const q = new URLSearchParams();
    if (month) q.set("month", month);
    if (region && region !== "ALL") q.set("region", region);
    const qs = q.toString();
    return apiJson<LeadershipDashboardData>(`/api/analytics/dashboard${qs ? `?${qs}` : ""}`);
  },
  askLeadershipQA: (question: string) =>
    apiJson<LeadershipQAResponse>("/api/analytics/qa", {
      method: "POST",
      body: JSON.stringify({ question }),
    }),
  actionAlertDirective: (alertId: string, directiveNote: string, status: "acknowledged" | "actioned" = "actioned") =>
    apiJson<Record<string, unknown>>(`/api/analytics/alerts/${encodeURIComponent(alertId)}/directive`, {
      method: "POST",
      body: JSON.stringify({ status, directive_note: directiveNote }),
    }),
  resetDemo: (scenario: DemoScenario) =>
    apiJson<{ scenario: string; stats: Record<string, unknown> }>("/api/demo/reset", {
      method: "POST",
      body: JSON.stringify({ scenario }),
    }),
};

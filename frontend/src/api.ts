/* Typed API client for Mistral Staffing FastAPI backend + SSE live sync. */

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
      msg = parsed.detail || body;
    } catch {
      /* keep raw */
    }
    throw new Error(msg || `HTTP ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export interface HealthInfo {
  status: string;
  env: string;
  mistral_configured: boolean;
  channel?: { active_adapter: string; slack_enabled: boolean };
  database?: { people: number; skills: number; projects: number; allocations: number };
}

export interface ThreadMessageItem {
  id: string;
  thread_id: string;
  sender_role: string;
  sender_name: string;
  content: string;
  structured_payload?: Record<string, unknown> | null;
  created_at?: string;
}

export interface ThreadItem {
  id: string;
  project_id: string | null;
  customer_name?: string | null;
  project_title?: string | null;
  contract_value_usd?: number | null;
  messages: ThreadMessageItem[];
}

export interface AllocationItem {
  id: string;
  request_id: string;
  plan_id?: string | null;
  slot_index: number;
  person_id: string;
  person_name?: string;
  role_title?: string;
  person_city?: string;
  person_region?: string;
  start_date: string;
  end_date: string;
  allocated_fte: number;
  adhoc_hours: number;
  role_in_slot: string;
  is_handover_overlap: boolean | number;
  status: string;
  staff_approval_status: string;
  staff_feedback?: string | null;
  kind?: string;
  work_mode?: string;
  city?: string | null;
  region?: string | null;
  skills_summary?: string;
  project_id?: string;
  customer_name?: string;
  project_title?: string;
  ics_url?: string;
  google_calendar_url?: string;
}

export interface PlanRecord {
  id: string;
  request_id: string;
  strategy: string;
  title: string;
  rationale_md: string;
  proposed_start_date?: string | null;
  proposed_end_date?: string | null;
  fit_score: number;
  al_approval_status: string;
  al_rejection_reason?: string | null;
}

export interface DeclinedAllocationItem {
  id: string;
  request_id: string;
  plan_id?: string | null;
  slot_index: number;
  person_id: string;
  person_name: string;
  role_title?: string;
  person_city?: string;
  person_region?: string;
  start_date: string;
  end_date: string;
  staff_approval_status: string;
  staff_feedback?: string | null;
  updated_at?: string | null;
}

export interface StaffCheckinResponse {
  allocation_id: string;
  request_id: string;
  plan_id?: string | null;
  person_id?: string;
  person_name?: string;
  staff_approval_status: string;
  feedback?: string | null;
  plan_superseded: boolean;
  request_status?: string | null;
  replacement_plans_count?: number;
  is_unfilled?: boolean;
  top_replacement?: {
    plan_id: string;
    strategy: string;
    title: string;
    fit_score: number;
    person_names: string[];
  } | null;
}

export interface RejectedPlanNotice {
  plan_id: string;
  strategy: string;
  title: string;
  al_rejection_reason?: string | null;
  decided_at?: string | null;
}

export interface CollisionSupersededNotice {
  person_name?: string | null;
  winner_customer?: string | null;
  winner_request_id?: string | null;
  created_at?: string | null;
}

export interface PartialCutoverInfo {
  request_id: string;
  customer_name: string;
  slot_index: number;
  cutover_date: string;
  end_date: string;
  allocated_fte: number;
  outgoing_person_id?: string | null;
  outgoing_person_name?: string | null;
  reason: string;
}

export interface ReplacementCandidatesResponse extends PartialCutoverInfo {
  candidates: CandidateMatchItem[];
  is_unfilled: boolean;
}

export interface RequestItem {
  id: string;
  project_id: string;
  kind: string;
  commercial_scope: string;
  status: string;
  headcount_needed: number;
  fte_per_slot: number;
  adhoc_hours: number;
  start_date?: string | null;
  end_date?: string | null;
  workshop_datetime_iso?: string | null;
  workshop_datetime_utc?: string | null;
  region?: string | null;
  city?: string | null;
  work_mode?: string | null;
  skills_summary: string;
  missing_blocking_fields: string[];
  assumed_defaults: Record<string, unknown>;
  non_blocking_warnings: string[];
  plans: PlanRecord[];
  allocations: AllocationItem[];
  declined_allocations?: DeclinedAllocationItem[];
  latest_rejected_plan?: RejectedPlanNotice | null;
  collision_superseded_notice?: CollisionSupersededNotice | null;
  partial_cutover?: PartialCutoverInfo | null;
  dates_out_of_sync?: boolean;
}

export interface BriefRecord {
  id: string;
  project_id: string;
  recipient_role: string;
  recipient_name?: string | null;
  audience_visibility: string;
  content_md: string;
  created_at?: string;
}

export interface ProjectQueueItem {
  id: string;
  customer_name: string;
  title: string;
  account_lead_name: string;
  commercial_stage: string;
  contract_value_usd?: number | null;
  exclusive_focus: boolean | number;
  requests: RequestItem[];
  briefs: BriefRecord[];
}

export interface ComputedPlanOption {
  plan_id: string;
  strategy: string;
  title: string;
  rationale_md: string;
  proposed_start_date: string;
  proposed_end_date: string;
  fit_score: number;
  meets_original_deadline: boolean;
  overlap_working_days: number;
  handover_fte_overhead_first_month: number;
  slots: {
    slot_index: number;
    person_id: string;
    person_name: string;
    role_title: string;
    region: string;
    city: string;
    start_date: string;
    end_date: string;
    allocated_fte: number;
    adhoc_hours: number;
    role_in_slot: string;
    is_handover_overlap: boolean;
    warnings: string[];
  }[];
  pros: string[];
  cons: string[];
  warnings: string[];
}

export interface CandidateMatchItem {
  person_id: string;
  full_name: string;
  role_title: string;
  seniority: string;
  region: string;
  city: string;
  fit_score: number;
  skill_score: number;
  availability_status: string;
  min_free_fte: number;
  explanation: string[];
  warnings: string[];
}

export interface PlansResponse {
  request_id: string;
  customer_name: string;
  excluded_declined_names?: string[];
  is_unfilled: boolean;
  unfilled_reason?: string | null;
  plans: ComputedPlanOption[];
  candidates: CandidateMatchItem[];
}

export interface PersonSummary {
  id: string;
  full_name: string;
  email: string;
  role_title: string;
  seniority: string;
  region: string;
  city: string;
  open_to_adhoc: boolean | number;
  pending_options_count?: number;
}

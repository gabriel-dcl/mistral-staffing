/* Authoritative TypeScript types mirroring Mistral Staffing FastAPI contracts. */

export type AccountRole = "al" | "sm" | "staff" | "lead";

export type DemoScenario = "golden_1b" | "golden_1a" | "golden_2b";

export type RegionCode = "EMEA" | "NA" | "APAC" | "LATAM" | "GLOBAL";
export type WorkMode = "remote_ok" | "hybrid" | "hard_onsite";
export type SeniorityLevel = "mid" | "senior" | "staff" | "principal";
export type UnavailabilityReason = "pto" | "sick" | "training" | "unavailable";

export interface HealthInfo {
  status: string;
  env: string;
  mistral_configured: boolean;
  channel?: { active_adapter: string; slack_enabled: boolean };
  database?: { people: number; skills: number; projects: number; allocations: number };
}

export interface TaxonomySkill {
  id: string;
  slug: string;
  display_name: string;
  category: string;
  is_canonical: boolean;
}

export interface TaxonomyJob {
  slug: string;
  display_name: string;
  aliases: string[];
  skills: { slug: string; weight: number }[];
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
  created_at?: string;
  messages: ThreadMessageItem[];
}

export interface EvaluatedChangeActionItem {
  action_type: string;
  target_req_id?: string | null;
  target_person_name?: string | null;
  cutover_date?: string | null;
  new_start_date?: string | null;
  new_end_date?: string | null;
  new_fte?: number | null;
  new_headcount?: number | null;
  new_kind?: string | null;
  new_work_mode?: string | null;
  new_city?: string | null;
  new_region?: string | null;
  reason_summary?: string | null;
}

export interface EvaluatedChangeSummary {
  intent: string;
  overall_status: string;
  timing_regime?: string | null;
  cutover_date?: string | null;
  actions: EvaluatedChangeActionItem[];
  missing_blocking_fields?: string[];
  clarification_question?: string | null;
  assistant_reply?: string | null;
  requires_handover_brief?: boolean;
  upgrade_opportunity_check?: boolean;
}

export interface AppliedChangeSummary {
  applied: boolean;
  status: string;
  action_results?: Array<{
    action_type: string;
    status: "applied" | "blocked";
    reason?: "capacity";
  }>;
  timing_regime?: string | null;
  cutover_date?: string | null;
  completed_allocation_ids?: string[];
  released_allocation_ids?: string[];
  preserved_allocation_ids?: string[];
  requires_handover_brief?: boolean;
  upgrade_opportunity_check?: boolean;
  replan_options?: Record<string, unknown>;
}

export interface ApplyChangeResponse {
  model: string;
  latency_ms: number;
  evaluated: EvaluatedChangeSummary;
  applied: AppliedChangeSummary;
}

export interface ConfirmPlanResponse {
  plan_id: string;
  request_id: string;
  project_id: string;
  status: string;
  already_confirmed?: boolean;
  al_approval_status?: string;
  previous_al_approval_status?: string;
  forced_al_approval?: boolean;
  forced_staff_approval?: boolean;
  overridden_pending_allocation_ids?: string[];
  confirmed_allocation_ids: string[];
  released_old_ids: string[];
  superseded_collisions: Record<string, unknown>[];
}

export interface PatchRequestResponse {
  request_id: string;
  project_id: string;
  status: string;
  missing_blocking_fields: string[];
}

export interface AssignReplacementResponse {
  allocation_id: string;
  status: string;
  staff_approval_status: "pending";
  al_approval_status: "bypassed_by_sm";
  role_in_slot: string;
  request_status: string;
  superseded_collisions: Record<string, unknown>[];
}

export interface ThreadMessageResponse {
  route: string;
  project_id: string | null;
  bot_message: ThreadMessageItem;
  evaluated: Record<string, unknown>;
  persisted?: { project_id?: string; request_ids?: string[]; status?: string } | null;
  applied?: AppliedChangeSummary | null;
  model: string;
  latency_ms: number;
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
  is_handover_overlap: boolean;
  status: string;
  staff_approval_status: string;
  staff_feedback?: string | null;
  kind?: string;
  work_mode?: string;
  city?: string | null;
  region?: string | null;
  skills_summary?: string;
  workshop_datetime_iso?: string | null;
  project_id?: string;
  customer_name?: string;
  project_title?: string;
  project_exclusive?: boolean;
  ics_url?: string;
  google_calendar_url?: string;
}

export interface PlanRecord {
  id: string;
  request_id: string;
  strategy: string;
  title: string;
  rationale_md: string;
  requested_start_date?: string | null;
  requested_end_date?: string | null;
  proposed_start_date?: string | null;
  proposed_end_date?: string | null;
  fit_score: number;
  al_approval_status: string;
  al_rejection_reason?: string | null;
  decided_at?: string | null;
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

export interface RequestSearchExpansion {
  explicit_primary_skills?: string[];
  emerging_skills?: string[];
  weighted_skills?: Record<string, number>;
  expanded_from_jobs?: string[];
  [key: string]: unknown;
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
  region?: string | null;
  city?: string | null;
  work_mode?: string | null;
  min_seniority?: string | null;
  updated_at?: string | null;
  exclusive_focus: boolean;
  skills_summary: string;
  search_expansion: RequestSearchExpansion;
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
  recipient_person_id?: string | null;
  recipient_name?: string | null;
  audience_visibility: string;
  content_md: string;
  customer_name?: string;
  created_at?: string;
}

export interface ProjectQueueItem {
  id: string;
  customer_name: string;
  title: string;
  account_lead_name: string;
  commercial_stage: string;
  contract_value_usd?: number | null;
  exclusive_focus: boolean;
  requests: RequestItem[];
  briefs: BriefRecord[];
}

export interface ComputedPlanSlot {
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
}

export interface ComputedPlanOption {
  plan_id: string;
  strategy: string;
  title: string;
  rationale_md: string;
  requested_start_date?: string | null;
  requested_end_date?: string | null;
  proposed_start_date: string;
  proposed_end_date: string;
  fit_score: number;
  meets_original_deadline: boolean;
  overlap_working_days: number;
  handover_fte_overhead_first_month: number;
  slots: ComputedPlanSlot[];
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

export interface ReplacementCandidatesResponse extends PartialCutoverInfo {
  candidates: CandidateMatchItem[];
  is_unfilled: boolean;
}

export interface PatchRequestPayload {
  customer_name?: string | null;
  project_title?: string | null;
  contract_value_usd?: number | null;
  headcount_needed?: number;
  fte_per_slot?: number;
  adhoc_hours?: number;
  start_date?: string | null;
  end_date?: string | null;
  workshop_datetime_iso?: string | null;
  region?: RegionCode | null;
  city?: string | null;
  work_mode?: WorkMode | null;
  min_seniority?: SeniorityLevel | null;
  exclusive_focus?: boolean;
  primary_skill_slugs?: string[];
}

export interface PersonSummary {
  id: string;
  full_name: string;
  email: string;
  role_title: string;
  seniority: string;
  region: string;
  city: string;
  timezone_offset_utc?: number;
  open_to_adhoc: boolean;
  pending_options_count?: number;
}

export interface SpecialistInboxData {
  person: PersonSummary & { is_active: boolean };
  skills: { slug: string; display_name: string; proficiency: number }[];
  availability_month: string;
  current_month_availability: {
    min_free_fte: number;
    avg_free_fte: number;
    max_booked_fte: number;
    has_exclusive_focus: boolean;
  };
  allocations: AllocationItem[];
  recent_declines: {
    id: string;
    request_id: string;
    customer_name: string;
    project_title: string;
    start_date: string;
    end_date: string;
    staff_feedback?: string | null;
    updated_at?: string | null;
  }[];
  briefs: BriefRecord[];
}

export interface LeadershipAlert {
  id: string;
  alert_type: string;
  region?: string | null;
  severity?: string;
  skill_slug?: string | null;
  project_id?: string | null;
  summary?: string;
  summary_md?: string;
  metrics_snapshot_json?: string | null;
  revenue_at_risk_usd?: number | null;
  status: "open" | "acknowledged" | "actioned";
  directive_note?: string | null;
  created_at?: string;
}

export interface LeadershipDashboardData {
  month: string;
  staffing_kpis: {
    month: string;
    region_filter: string;
    working_days_in_month: number;
    active_headcount: number;
    staffed_headcount_on_contracts: number;
    staffed_fte_on_contracts: number;
    utilization_pct: number;
    active_customer_projects_count: number;
    total_contract_value_usd: number;
    monthly_prorated_contract_value_usd: number;
    annualized_acv_usd: number;
    contract_value_per_fte_monthly_usd: number;
    contract_value_per_fte_annual_usd: number;
    by_region: {
      region: string;
      active_headcount: number;
      staffed_headcount: number;
      staffed_fte: number;
      bench_fte: number;
      utilization_pct: number;
    }[];
  };
  unfilled_demand: {
    total_unfilled_fte: number;
    total_nominal_unfilled_fte?: number;
    total_revenue_at_risk_usd: number;
    open_requests_count: number;
    by_region: {
      region: string;
      unfilled_fte: number;
      nominal_unfilled_fte?: number;
      open_requests: number;
      revenue_at_risk_usd: number;
    }[];
    by_skill: {
      skill_slug: string;
      category: string;
      unfilled_fte: number;
      nominal_unfilled_fte?: number;
      open_requests: number;
    }[];
    open_requests: {
      request_id: string;
      customer_name: string;
      status: string;
      region: string;
      city?: string | null;
      work_mode?: string | null;
      start_date?: string | null;
      end_date?: string | null;
      open_fte: number;
      nominal_open_fte?: number;
      contract_value_usd: number;
      skills: string[];
    }[];
  };
  systemic_latency: {
    avg_hours_intake_to_ready: number;
    avg_hours_ready_to_proposed: number;
    avg_hours_proposed_to_confirmed: number;
    avg_total_hours_by_region: Record<string, number>;
    commercial_stages: Record<string, number>;
    closing_conversion_pct: number;
    governance_note: string;
  };
  alerts: LeadershipAlert[];
}

export interface LeadershipQAResponse {
  result: {
    intent: "kpi_answer" | "anti_flicage_refusal" | "out_of_scope" | "unsafe_or_rejected";
    answer_md: string;
    policy_flags: string[];
    cited_tools: string[];
  };
  tool_calls: { name: string; arguments?: Record<string, unknown> }[];
  model: string;
  latency_ms: number;
  cost_usd: number;
}

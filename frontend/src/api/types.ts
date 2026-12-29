export type Priority = "low" | "medium" | "high" | "critical";
export type GoalStatus = "active" | "paused" | "completed" | "archived";
export type ProjectStatus = "active" | "paused" | "completed" | "archived";
export type TaskStatus = "pending" | "in_progress" | "completed" | "cancelled";

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface AuthStatus {
  initialized: boolean;
  bootstrap_enabled: boolean;
}

export interface UserProfile {
  id: string;
  email: string;
  display_name: string;
  role: string;
  status: string;
  identity_principles: string[];
  preferences: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface AuthResponse {
  user: UserProfile;
  csrf_token: string;
}

export interface Goal {
  id: string;
  user_id: string;
  title: string;
  description: string;
  category: string;
  status: GoalStatus;
  priority: Priority;
  target_date: string | null;
  progress: number;
  measurable?: boolean;
  progress_state?: "not_yet_measurable" | "in_progress" | "completed";
  completion_percentage?: number | null;
  evidence_completeness?: number | null;
  dependency_readiness?: number | null;
  version?: number;
  created_at: string;
  updated_at: string;
}

export interface Project {
  id: string;
  user_id: string;
  goal_id: string | null;
  name: string;
  description: string;
  status: ProjectStatus;
  priority: Priority;
  start_date: string | null;
  target_date: string | null;
  created_at: string;
  updated_at: string;
}

export interface Task {
  id: string;
  user_id: string;
  project_id: string | null;
  goal_id: string | null;
  title: string;
  description: string;
  status: TaskStatus;
  priority: Priority;
  due_date: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface AuditEvent {
  id: string;
  actor_id: string | null;
  event_type: string;
  entity_type: string;
  entity_id: string | null;
  metadata_json: Record<string, unknown>;
  created_at: string;
}

export interface DashboardSummary {
  active_goals_count: number;
  active_projects_count: number;
  pending_tasks_count: number;
  completed_tasks_count: number;
  overdue_tasks_count: number;
  active_goals: Goal[];
  active_projects: Project[];
  todays_tasks: Task[];
  overdue_tasks: Task[];
  upcoming_deadlines: Task[];
  recent_activity: AuditEvent[];
}

export interface WorkflowEvent {
  id: string;
  workflow_id: string;
  from_state: string | null;
  to_state: string;
  event_type: string;
  reason: string;
  metadata_json: Record<string, unknown>;
  created_at: string;
}

export interface AgentRun {
  id: string;
  workflow_id: string;
  agent_role: string;
  model_provider: string;
  model_name: string;
  schema_version: string;
  status: string;
  token_usage_json: Record<string, unknown>;
  error_message: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface PlanStep {
  id: string;
  step_key: string;
  step_order: number;
  title: string;
  description: string;
  dependencies_json: string[];
  required_capability: string;
  risk_class: string;
  expected_output: string;
  verification_criteria: string;
  tool_name: string;
  policy_decision: string | null;
  policy_reason: string | null;
  status: string;
}

export interface Plan {
  id: string;
  workflow_id: string;
  goal: string;
  validation_status: string;
  validation_errors_json: string[];
  created_at: string;
  steps: PlanStep[];
}

export interface ExecutionRecord {
  id: string;
  plan_id: string | null;
  plan_step_id: string;
  attempt_number: number;
  idempotency_key: string;
  tool_name: string;
  input_payload_hash: string;
  status: string;
  verification_status: string | null;
  output_json: Record<string, unknown> | null;
  error_message: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface ApprovalRequest {
  id: string;
  workflow_id: string;
  plan_id: string | null;
  plan_step_id: string;
  user_id: string;
  capability: string;
  risk_class: string;
  action_payload_json: Record<string, unknown>;
  payload_hash: string;
  reason: string;
  status: "PENDING" | "APPROVED" | "REJECTED" | "EXPIRED" | "REVOKED" | "CONSUMED";
  decision: string | null;
  decided_by_user_id: string | null;
  expires_at: string | null;
  created_at: string;
  resolved_at: string | null;
  revoked_at: string | null;
  consumed_at: string | null;
}

export interface VerificationRecord {
  id: string;
  plan_step_id: string;
  expected_result: string;
  actual_result: string;
  status: string;
  evidence_json: Record<string, unknown>;
  failure_explanation: string | null;
  verified_at: string;
}

export interface Workflow {
  id: string;
  user_id: string;
  goal_id: string | null;
  original_request: string;
  intent_classification: string | null;
  state: string;
  state_version: number;
  current_step: string | null;
  retry_count: number;
  failure_info_json: { error_class?: string; reason?: string } | null;
  metadata_json: Record<string, unknown>;
  summary: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface WorkflowDetail extends Workflow {
  agent_runs: AgentRun[];
  execution_records: ExecutionRecord[];
  verification_records: VerificationRecord[];
}

export interface ProviderStatus {
  provider: string;
  model: string;
  configured: boolean;
  last_test_ok: boolean | null;
  last_test_message: string | null;
  last_tested_at: string | null;
}

export type MemoryCategory = "semantic" | "episodic" | "procedural" | "project" | "goal" | "working";
export type MemoryStatus = "pending" | "active" | "superseded" | "archived";
export type MemoryConfirmationStatus = "confirmed" | "unconfirmed" | "rejected";
export type MemoryProvenanceType =
  | "user_stated"
  | "user_confirmed"
  | "document_derived"
  | "workflow_derived"
  | "external_import"
  | "ai_inferred";

export interface MemorySummaryCounts {
  total_count: number;
  active_count: number;
  pending_count: number;
  archived_count: number;
  conflicting_count: number;
}

export interface MemoryRevisionItem {
  id: string;
  revision_number: number;
  previous_content: string | null;
  updated_content: string;
  change_source: string;
  actor_type: string;
  source_ref: string | null;
  created_at: string;
}

export interface MemoryRelationshipItem {
  id: string;
  source_memory_id: string;
  target_memory_id: string;
  relation_type: string;
  created_at: string;
}

export interface MemoryItem {
  id: string;
  category: MemoryCategory;
  title: string;
  content: string;
  provenance_type: MemoryProvenanceType;
  source_trust: string;
  source_ref: string | null;
  project_id: string | null;
  goal_id: string | null;
  confidence: number;
  confirmation_status: MemoryConfirmationStatus;
  status: MemoryStatus;
  revision_number: number;
  is_expired: boolean;
  retrieval_eligible: boolean;
  exclusion_reasons: string[];
  has_conflict: boolean;
  conflicting_memory_ids: string[];
  last_accessed_at: string | null;
  expires_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface MemoryDetail extends MemoryItem {
  revisions: MemoryRevisionItem[];
  relationships: MemoryRelationshipItem[];
}

export interface MemorySearchHit {
  item: MemoryItem;
  score: number;
  retrieval_explanation: string;
}

export interface MemorySearchResponse {
  hits: MemorySearchHit[];
  considered_count: number;
  outcome: string;
  reason: string | null;
}

export interface IdentityProfileOverview {
  configured: boolean;
  version: number | null;
  preferred_name: string | null;
  background_summary: string;
  skills: string[];
  principles: string[];
  preferences: Record<string, unknown>;
  constraints: Record<string, unknown>;
  reserved_decisions: string[];
  updated_at: string | null;
}

export type ContextScope =
  | "unified"
  | "career"
  | "learning"
  | "projects"
  | "personal"
  | "unclassified";
export type DomainName = "career" | "learning" | "projects" | "personal" | "unclassified";

export interface ContextProvenanceMetadata {
  source_entity_type: string;
  source_id: string;
  provenance_type: string;
  source_trust: string | null;
  confirmation_state: string;
  confidence: number | null;
  updated_at: string | null;
  eligibility_reason: string | null;
}

export interface UnifiedIdentityContext {
  configured: boolean;
  user_id: string;
  preferred_name: string;
  version: number | null;
  background_summary: string;
  skills: string[];
  principles: string[];
  preferences: Record<string, unknown>;
  constraints: Record<string, unknown>;
  reserved_decisions: string[];
  provenance: ContextProvenanceMetadata;
}

export interface DomainContextSummary {
  domain: DomainName;
  goal_count: number;
  milestone_count: number;
  project_count: number;
  task_count: number;
  decision_count: number;
  memory_count: number;
  has_sufficient_context: boolean;
}

export interface ContextGoalItem {
  id: string;
  title: string;
  description: string;
  category: string;
  domain: DomainName;
  status: string;
  priority: string;
  progress: number;
  measurable?: boolean;
  progress_state?: "not_yet_measurable" | "in_progress" | "completed";
  completion_percentage?: number | null;
  target_date: string | null;
  provenance: ContextProvenanceMetadata;
}

export interface ContextMilestoneItem {
  id: string;
  goal_id: string;
  title: string;
  status: string;
  position: number;
  target_date: string | null;
  completed_at: string | null;
  provenance: ContextProvenanceMetadata;
}

export interface ContextProjectItem {
  id: string;
  name: string;
  description: string;
  goal_id: string | null;
  domain: DomainName;
  status: string;
  priority: string;
  start_date: string | null;
  target_date: string | null;
  architecture_summary: string | null;
  technology_stack: string[];
  current_blockers: string[];
  next_actions: string[];
  provenance: ContextProvenanceMetadata;
}

export interface ContextDecisionItem {
  id: string;
  project_id: string;
  title: string;
  description: string;
  rationale: string;
  status: string;
  decided_at: string | null;
  source_ref: string | null;
  provenance: ContextProvenanceMetadata;
}

export interface ContextTaskItem {
  id: string;
  title: string;
  description: string;
  status: string;
  priority: string;
  project_id: string | null;
  goal_id: string | null;
  domain: DomainName;
  due_date: string | null;
  completed_at: string | null;
  provenance: ContextProvenanceMetadata;
}

export interface ContextMemoryItem {
  id: string;
  category: string;
  title: string;
  content: string;
  domain: DomainName;
  project_id: string | null;
  goal_id: string | null;
  has_conflict: boolean;
  conflicting_memory_ids: string[];
  retrieval_score: number | null;
  provenance: ContextProvenanceMetadata;
}

export interface MissingInformationItem {
  area: string;
  domain: DomainName | null;
  reason: string;
}

export interface ContextContradictionItem {
  memory_id: string;
  conflicting_memory_id: string;
  memory_title: string;
  conflicting_memory_title: string;
  relation_type: string;
  resolution_status: string;
}

export interface ContextLimitsMetadata {
  max_items_per_section: number;
  max_serialized_bytes: number;
  serialized_bytes: number;
  omitted_counts: Record<string, number>;
  omission_reasons: string[];
  truncated_for_size: boolean;
}

export interface PersonalContextSnapshot {
  schema_version: string;
  generated_at: string;
  read_only: boolean;
  untrusted_memory_notice: string;
  requested_scope: ContextScope;
  selected_domains: DomainName[];
  identity: UnifiedIdentityContext;
  domain_summaries: DomainContextSummary[];
  active_goals: ContextGoalItem[];
  relevant_milestones: ContextMilestoneItem[];
  associated_projects: ContextProjectItem[];
  relevant_decisions: ContextDecisionItem[];
  relevant_tasks: ContextTaskItem[];
  relevant_memories: ContextMemoryItem[];
  missing_information: MissingInformationItem[];
  unresolved_contradictions: ContextContradictionItem[];
  limits: ContextLimitsMetadata;
}

export type GoalHealthState =
  | "HEALTHY"
  | "AT_RISK"
  | "BLOCKED"
  | "OVERDUE"
  | "COMPLETED"
  | "NEEDS_INFORMATION";

export type GoalProposalStatus =
  | "DRAFTED"
  | "VALIDATING"
  | "READY_FOR_REVIEW"
  | "APPROVED"
  | "REJECTED"
  | "EXPIRED"
  | "APPLIED"
  | "FAILED";

export type MilestoneStatus = "pending" | "in_progress" | "blocked" | "completed" | "skipped";

export interface SuccessCriterion {
  criterion_id: string;
  criterion_type: "boolean" | "numeric" | "count" | "date" | "evidence";
  description: string;
  metric_name?: string | null;
  target_value?: number | null;
  unit?: string | null;
  target_date?: string | null;
  required_evidence?: string | null;
}

export interface ProposedMilestone {
  proposal_milestone_id: string;
  title: string;
  description: string;
  parent_proposal_milestone_id: string | null;
  position: number;
  weight: number;
  success_criteria: SuccessCriterion[];
  evidence_requirements: string[];
  target_date: string | null;
  estimated_effort_hours: number | null;
  depends_on: string[];
  provenance_type: string;
  confidence: number | null;
}

export interface GoalProposal {
  id: string;
  goal_id: string;
  goal_version_at_creation: number;
  proposal_version: number;
  status: GoalProposalStatus;
  model_provider: string;
  model_name: string;
  proposal_json: {
    outcome_summary?: string;
    milestones?: ProposedMilestone[];
    missing_information?: string[];
    risks_and_blockers?: string[];
  };
  validation_summary_json: Record<string, unknown>;
  missing_information_json: string[];
  failure_reason: string | null;
  expires_at: string;
  approved_at: string | null;
  applied_at: string | null;
  created_at: string;
  updated_at: string;
  is_stale: boolean;
}

export interface GoalProgress {
  goal_id: string;
  measurable: boolean;
  progress_state: "not_yet_measurable" | "in_progress" | "completed";
  completion_percentage: number | null;
  evidence_completeness: number | null;
  dependency_readiness: number | null;
  total_milestones: number;
  completed_count: number;
  in_progress_count: number;
  blocked_count: number;
  pending_count: number;
  skipped_count: number;
  awaiting_evidence_count: number;
  ready_for_review_count: number;
  formula_note: string;
}

export interface GoalHealth {
  goal_id: string;
  health_state: GoalHealthState;
  explanation: string;
  underlying_facts: string[];
  affected_milestone_ids: string[];
}

export type PrimaryDomain = "career" | "learning" | "projects" | "personal";

export interface DomainBlockerItem {
  entity_type: "goal_milestone" | "goal" | "task" | "memory_conflict";
  entity_id: string;
  title: string;
  reason: string;
  severity: "blocked" | "overdue" | "at_risk" | "conflict";
}

export interface DomainCommitmentItem {
  entity_type: "task" | "milestone" | "goal";
  entity_id: string;
  title: string;
  status: string;
  due_or_target_date: string | null;
  priority: string | null;
}

export interface DomainObservation {
  kind: "deterministic_fact" | "ai_recommendation";
  provenance_type: "user_stated" | "system_derived" | "ai_inferred";
  title: string;
  detail: string;
  confidence: number | null;
  supporting_entity_ids: string[];
}

export interface DomainSummaryItem {
  domain: PrimaryDomain;
  goal_count: number;
  measurable_goal_count: number;
  average_completion_percentage: number | null;
  milestone_count: number;
  project_count: number;
  task_count: number;
  decision_count: number;
  memory_count: number;
  blocker_count: number;
  commitment_count: number;
  has_sufficient_context: boolean;
  missing_information_count: number;
}

export interface DomainListResponse {
  schema_version: "1.0";
  generated_at: string;
  read_only: true;
  domains: DomainSummaryItem[];
  unclassified_counts: DomainContextSummary;
}

export type DomainFocus =
  | {
      domain: "career";
      target_roles: string[];
      skills: string[];
      certifications_and_credentials: string[];
      career_projects: string[];
      identified_skill_gaps: DomainObservation[];
    }
  | {
      domain: "learning";
      active_subjects_and_courses: string[];
      assessments_and_deadlines: DomainCommitmentItem[];
      evidence_backed_milestones: number;
      mastery_disclaimer: string;
      identified_knowledge_gaps: DomainObservation[];
    }
  | {
      domain: "projects";
      project_count: number;
      technical_decisions_count: number;
      repository_and_resource_refs: string[];
      active_blockers_count: number;
    }
  | {
      domain: "personal";
      preferences_and_constraints: Record<string, unknown>;
      routines_and_commitments_count: number;
      privacy_boundary_note: string;
    };

export interface DomainContextResponse {
  schema_version: "1.0";
  domain: PrimaryDomain;
  generated_at: string;
  read_only: true;
  untrusted_data_notice: string;
  identity_summary: UnifiedIdentityContext;
  goals: ContextGoalItem[];
  goal_health: GoalHealth[];
  milestones: ContextMilestoneItem[];
  milestone_dependencies: MilestoneDependencyGraph[];
  projects: ContextProjectItem[];
  tasks: ContextTaskItem[];
  decisions: ContextDecisionItem[];
  memories: ContextMemoryItem[];
  outstanding_commitments: DomainCommitmentItem[];
  blockers: DomainBlockerItem[];
  unresolved_contradictions: ContextContradictionItem[];
  missing_information: MissingInformationItem[];
  deterministic_observations: DomainObservation[];
  ai_recommendations: DomainObservation[];
  provider_status: "not_requested" | "succeeded" | "unavailable_fallback_deterministic";
  domain_focus: DomainFocus;
  limits: ContextLimitsMetadata;
}

export interface GoalMilestoneDetail {
  id: string;
  goal_id: string;
  parent_milestone_id: string | null;
  title: string;
  description: string;
  status: MilestoneStatus;
  weight: number;
  success_criteria_json: SuccessCriterion[];
  evidence_status: "none" | "awaiting_evidence" | "ready_for_review" | "verified";
  evidence_json: Array<{ summary: string; reference?: string | null; submitted_at: string }>;
  estimated_effort_hours: number | null;
  provenance_type: string;
  target_date: string | null;
  completed_at: string | null;
  position: number;
  depends_on_milestone_ids: string[];
}

export interface MilestoneDependencyGraph {
  goal_id: string;
  milestones: GoalMilestoneDetail[];
  edges: Array<{ id: string; milestone_id: string; depends_on_milestone_id: string }>;
  topological_order: string[];
  has_cycle: boolean;
}

export type PlanningHorizon = "daily" | "weekly" | "goal" | "domain" | "cross_domain";
export type PlanStatus =
  | "DRAFT"
  | "READY_FOR_REVIEW"
  | "APPROVED"
  | "REJECTED"
  | "SUPERSEDED"
  | "EXPIRED"
  | "STALE";
export type PlanBucket = "must_do" | "should_do" | "optional" | "deferred" | "blocked";

export interface PlanningCapacityState {
  capacity_configured: boolean;
  timezone: string;
  weekday_capacity_hours: number | null;
  weekend_capacity_hours: number | null;
  weekly_capacity_hours: number | null;
  buffer_ratio: number;
  max_domain_share_ratio: number;
  existing_commitments_hours_per_day: Record<string, number>;
  day_off_dates: string[];
  version: number | null;
}

export interface PlanningProposalItem {
  id: string;
  task_id: string | null;
  task_title: string;
  milestone_id: string | null;
  goal_id: string | null;
  domain: string;
  scheduled_date: string | null;
  bucket: PlanBucket;
  rank_position: number;
  priority_score: number;
  estimated_hours: number | null;
  is_user_pinned: boolean;
  score_breakdown: Record<string, unknown>;
  explanation: {
    top_factors?: string[];
    deadline_and_dependency_note?: string;
    comparison_note?: string;
    postponement_impact?: string;
    assumptions?: string[];
  };
  blocker_reasons: string[];
}

export interface PlanningProposal {
  id: string;
  user_id: string;
  horizon: PlanningHorizon;
  scope_domain: PrimaryDomain | null;
  scope_goal_id: string | null;
  start_date: string;
  end_date: string;
  status: PlanStatus;
  plan_version: number;
  supersedes_plan_id: string | null;
  source_state_hash: string;
  scoring_model_version: string;
  is_stale: boolean;
  is_expired: boolean;
  freshness_reason: string | null;
  capacity_snapshot: Record<string, unknown>;
  capacity_summary: {
    capacity_configured?: boolean;
    total_net_available_hours?: number | null;
    total_scheduled_hours?: number;
    total_remaining_hours?: number | null;
    overcommitted?: boolean;
    overcommitment_hours?: number;
    daily_windows?: Array<{
      plan_date: string;
      is_day_off: boolean;
      net_available_hours: number | null;
      scheduled_hours: number;
      remaining_hours: number | null;
    }>;
  };
  cross_domain_summary: Record<string, unknown>;
  missing_information: Array<{ code: string; title: string; reason: string }>;
  metadata: Record<string, unknown>;
  approval_note: string | null;
  rejection_reason: string | null;
  stale_reason: string | null;
  expires_at: string;
  approved_at: string | null;
  rejected_at: string | null;
  stale_at: string | null;
  superseded_at: string | null;
  created_at: string;
  updated_at: string;
  items: PlanningProposalItem[];
}

export interface PlanningProposalListResponse {
  items: PlanningProposal[];
  total: number;
}
export interface PlanningExecutionItem {
  id: string;
  planning_plan_item_id: string;
  task_id: string | null;
  milestone_id: string | null;
  workflow_id: string | null;
  execution_status: string;
  execution_outcome: string;
  verification_outcome: string;
  attempt_number: number;
  evidence_submitted: boolean;
  blocker_reason: string | null;
  pending_approval_id: string | null;
  pending_approval: {
    id: string;
    capability: string;
    risk_class: string;
    reason: string;
    payload_hash: string;
  } | null;
}

export interface PlanningExecutionBatch {
  id: string;
  planning_plan_id: string;
  planning_plan_version: number;
  retry_of_batch_id: string | null;
  status: string;
  total_items: number;
  eligible_items: number;
  blocked_items: number;
  failure_reason: string | null;
  created_at: string;
  updated_at: string;
  items: PlanningExecutionItem[];
}

export interface PlanningExecutionChunk {
  batch_id: string;
  batch_status: string;
  processed_in_chunk: number;
  remaining_ready_items: number;
  has_more_items: boolean;
  fenced_out: boolean;
}

export interface PlanningReport {
  proposal_id: string;
  filename: string;
  media_type: string;
  markdown: string;
}

export interface ExecutionReport {
  batch_id: string;
  filename: string;
  media_type: string;
  markdown: string;
}

export type ReportKind = "planning" | "execution";
export type ReportJobStatus = "QUEUED" | "COMPLETED" | "FAILED";
export interface ReportJob {
  id: string;
  kind: ReportKind;
  source_id: string;
  status: ReportJobStatus;
  filename: string | null;
  markdown: string | null;
  error_message: string | null;
  created_at: string;
  completed_at: string | null;
}

export interface ExecutionBudgets {
  max_batch_items: number;
  max_chunk_items: number;
  daily_token_budget: number | null;
}

export interface ToolControlItem {
  tool_name: string;
  enabled: boolean;
}

export interface ExecutionPauseState {
  paused: boolean;
  reason: string | null;
  updated_at: string | null;
}

export interface SystemUsageSummary {
  total_agent_runs: number;
  completed_agent_runs: number;
  failed_agent_runs: number;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  total_tokens: number;
  avg_latency_ms: number | null;
  runs_by_provider: Record<string, number>;
  execution_batches_total: number;
  execution_batches_succeeded: number;
  report_jobs_queued: number;
  report_jobs_completed: number;
  report_jobs_failed: number;
}

export interface ResolveUncertainRequest {
  resolution_outcome: "STILL_UNKNOWN" | "CONFIRMED_NOT_EXECUTED" | "CONFIRMED_EXECUTED";
  evidence_type: string;
  proof_ref: string;
  evidence_json: Record<string, unknown>;
  supersession_reason?: string;
}

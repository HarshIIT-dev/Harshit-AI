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

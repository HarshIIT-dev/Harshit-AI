import { API_BASE_URL } from "../config";
import type {
  ApprovalRequest,
  AuthResponse,
  AuthStatus,
  AuditEvent,
  ContextScope,
  DashboardSummary,
  DomainContextResponse,
  DomainListResponse,
  ExecutionReport,
  Goal,
  GoalHealth,
  GoalMilestoneDetail,
  ExecutionBudgets,
  ExecutionPauseState,
  GoalProgress,
  GoalProposal,
  GoalStatus,
  IdentityProfileOverview,
  MemoryCategory,
  MemoryConfirmationStatus,
  MemoryDetail,
  MemoryItem,
  MemoryProvenanceType,
  MemorySearchResponse,
  MemoryStatus,
  MemorySummaryCounts,
  MilestoneDependencyGraph,
  MilestoneStatus,
  PaginatedResponse,
  PersonalContextSnapshot,
  Plan,
  PlanningCapacityState,
  PlanningExecutionBatch,
  PlanningExecutionChunk,
  PlanningHorizon,
  PlanningProposal,
  PlanningProposalListResponse,
  PlanningReport,
  PrimaryDomain,
  Priority,
  Project,
  ProjectStatus,
  ProviderStatus,
  ResolveUncertainRequest,
  ReportJob,
  ReportJobStatus,
  ReportKind,
  SystemUsageSummary,
  Task,
  TaskStatus,
  ToolControlItem,
  UserProfile,
  Workflow,
  WorkflowDetail,
  WorkflowEvent,
} from "./types";

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

let inMemoryCsrfToken: string | null = null;
let unauthorizedHandler: (() => void) | null = null;

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

function readCookie(name: string): string | null {
  const prefix = `${name}=`;
  const parts = document.cookie.split(";");
  for (const part of parts) {
    const trimmed = part.trim();
    if (trimmed.startsWith(prefix)) {
      return decodeURIComponent(trimmed.slice(prefix.length));
    }
  }
  return null;
}

export function setCsrfToken(token: string | null): void {
  inMemoryCsrfToken = token;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase();
  const headers = new Headers(init.headers);
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    const csrfToken = inMemoryCsrfToken ?? readCookie("paios_csrf");
    if (csrfToken) {
      headers.set("X-CSRF-Token", csrfToken);
    }
  }

  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    method,
    headers,
    credentials: "include",
  });

  if (!response.ok) {
    let message = `Request failed with status ${response.status}`;
    try {
      const errorBody = (await response.json()) as { detail?: string };
      if (typeof errorBody.detail === "string" && errorBody.detail.trim()) {
        message = errorBody.detail;
      }
    } catch {
      // keep generic fallback message
    }
    if (response.status === 401 && path !== "/api/v1/auth/login" && path !== "/api/v1/auth/bootstrap") {
      setCsrfToken(null);
      unauthorizedHandler?.();
    }
    throw new ApiError(response.status, message);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export const api = {
  getAuthStatus: () => request<AuthStatus>("/api/v1/auth/status"),

  bootstrap: async (payload: {
    email: string;
    display_name: string;
    password: string;
    bootstrap_secret?: string;
  }): Promise<AuthResponse> => {
    const res = await request<AuthResponse>("/api/v1/auth/bootstrap", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    setCsrfToken(res.csrf_token);
    return res;
  },

  login: async (payload: { email: string; password: string }): Promise<AuthResponse> => {
    const res = await request<AuthResponse>("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    setCsrfToken(res.csrf_token);
    return res;
  },

  logout: async (): Promise<void> => {
    await request<void>("/api/v1/auth/logout", { method: "POST" });
    setCsrfToken(null);
  },

  getMe: () => request<UserProfile>("/api/v1/auth/me"),

  updateMe: (payload: {
    display_name?: string;
    identity_principles?: string[];
    preferences?: Record<string, unknown>;
  }) =>
    request<UserProfile>("/api/v1/auth/me", {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  getDashboardSummary: () => request<DashboardSummary>("/api/v1/dashboard/summary"),

  listGoals: (params?: { status?: GoalStatus; limit?: number; offset?: number }) => {
    const search = new URLSearchParams();
    if (params?.status) search.set("status", params.status);
    if (params?.limit) search.set("limit", String(params.limit));
    if (params?.offset) search.set("offset", String(params.offset));
    const qs = search.toString();
    return request<PaginatedResponse<Goal>>(`/api/v1/goals${qs ? `?${qs}` : ""}`);
  },

  getGoal: (id: string) => request<Goal>(`/api/v1/goals/${id}`),

  createGoal: (payload: {
    title: string;
    description?: string;
    category?: string;
    status?: GoalStatus;
    priority?: Priority;
    target_date?: string | null;
  }) =>
    request<Goal>("/api/v1/goals", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  updateGoal: (
    id: string,
    payload: Partial<{
      title: string;
      description: string;
      category: string;
      status: GoalStatus;
      priority: Priority;
      target_date: string | null;
    }>,
  ) =>
    request<Goal>(`/api/v1/goals/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  deleteGoal: (id: string) =>
    request<void>(`/api/v1/goals/${id}`, {
      method: "DELETE",
    }),

  listProjects: (params?: { status?: ProjectStatus; limit?: number; offset?: number }) => {
    const search = new URLSearchParams();
    if (params?.status) search.set("status", params.status);
    if (params?.limit) search.set("limit", String(params.limit));
    if (params?.offset) search.set("offset", String(params.offset));
    const qs = search.toString();
    return request<PaginatedResponse<Project>>(`/api/v1/projects${qs ? `?${qs}` : ""}`);
  },

  createProject: (payload: {
    name: string;
    description?: string;
    status?: ProjectStatus;
    priority?: Priority;
    goal_id?: string | null;
    start_date?: string | null;
    target_date?: string | null;
  }) =>
    request<Project>("/api/v1/projects", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  updateProject: (
    id: string,
    payload: Partial<{
      name: string;
      description: string;
      status: ProjectStatus;
      priority: Priority;
      goal_id: string | null;
      start_date: string | null;
      target_date: string | null;
    }>,
  ) =>
    request<Project>(`/api/v1/projects/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  deleteProject: (id: string) =>
    request<void>(`/api/v1/projects/${id}`, {
      method: "DELETE",
    }),

  listTasks: (params?: {
    status?: TaskStatus;
    project_id?: string;
    goal_id?: string;
    limit?: number;
    offset?: number;
  }) => {
    const search = new URLSearchParams();
    if (params?.status) search.set("status", params.status);
    if (params?.project_id) search.set("project_id", params.project_id);
    if (params?.goal_id) search.set("goal_id", params.goal_id);
    if (params?.limit) search.set("limit", String(params.limit));
    if (params?.offset) search.set("offset", String(params.offset));
    const qs = search.toString();
    return request<PaginatedResponse<Task>>(`/api/v1/tasks${qs ? `?${qs}` : ""}`);
  },

  createTask: (payload: {
    title: string;
    description?: string;
    status?: TaskStatus;
    priority?: Priority;
    project_id?: string | null;
    goal_id?: string | null;
    due_date?: string | null;
  }) =>
    request<Task>("/api/v1/tasks", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  updateTask: (
    id: string,
    payload: Partial<{
      title: string;
      description: string;
      status: TaskStatus;
      priority: Priority;
      project_id: string | null;
      goal_id: string | null;
      due_date: string | null;
    }>,
  ) =>
    request<Task>(`/api/v1/tasks/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  deleteTask: (id: string) =>
    request<void>(`/api/v1/tasks/${id}`, {
      method: "DELETE",
    }),

  listActivity: (params?: { entity_type?: string; limit?: number; offset?: number }) => {
    const search = new URLSearchParams();
    if (params?.entity_type) search.set("entity_type", params.entity_type);
    if (params?.limit) search.set("limit", String(params.limit));
    if (params?.offset) search.set("offset", String(params.offset));
    const qs = search.toString();
    return request<PaginatedResponse<AuditEvent>>(`/api/v1/activity${qs ? `?${qs}` : ""}`);
  },

  submitWorkflow: (payload: { request: string; goal_id?: string | null }) =>
    request<WorkflowDetail>("/api/v1/workflows", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  listWorkflows: (params?: { state?: string; limit?: number; offset?: number }) => {
    const search = new URLSearchParams();
    if (params?.state) search.set("state", params.state);
    if (params?.limit) search.set("limit", String(params.limit));
    if (params?.offset) search.set("offset", String(params.offset));
    const qs = search.toString();
    return request<PaginatedResponse<Workflow>>(`/api/v1/workflows${qs ? `?${qs}` : ""}`);
  },

  getWorkflow: (id: string) => request<WorkflowDetail>(`/api/v1/workflows/${id}`),

  cancelWorkflow: (id: string) =>
    request<Workflow>(`/api/v1/workflows/${id}/cancel`, { method: "POST" }),

  getWorkflowEvents: (id: string) =>
    request<WorkflowEvent[]>(`/api/v1/workflows/${id}/events`),

  getWorkflowPlan: (id: string) => request<Plan>(`/api/v1/workflows/${id}/plan`),

  listWorkflowApprovals: (workflowId: string) =>
    request<ApprovalRequest[]>(`/api/v1/workflows/${workflowId}/approvals`),

  resolveWorkflowApproval: (
    workflowId: string,
    approvalId: string,
    decision: "approve" | "reject",
  ) =>
    request<ApprovalRequest>(
      `/api/v1/workflows/${workflowId}/approvals/${approvalId}/resolve`,
      {
        method: "POST",
        body: JSON.stringify({ decision }),
      },
    ),

  revokeWorkflowApproval: (workflowId: string, approvalId: string) =>
    request<ApprovalRequest>(
      `/api/v1/workflows/${workflowId}/approvals/${approvalId}/revoke`,
      { method: "POST" },
    ),

  executeWorkflow: (workflowId: string) =>
    request<WorkflowDetail>(`/api/v1/workflows/${workflowId}/execute`, {
      method: "POST",
    }),

  getProviderStatus: () => request<ProviderStatus>("/api/v1/system/provider"),

  getSystemUsage: () => request<SystemUsageSummary>("/api/v1/system/usage"),

  exportOwnerData: () => request<Record<string, unknown>>("/api/v1/system/export"),

  getExecutionPause: () => request<ExecutionPauseState>("/api/v1/system/execution-pause"),

  setExecutionPause: (paused: boolean, reason?: string) =>
    request<ExecutionPauseState>("/api/v1/system/execution-pause", {
      method: "POST",
      body: JSON.stringify({ paused, reason: reason ?? null }),
    }),

  getToolControls: () => request<ToolControlItem[]>("/api/v1/system/tool-controls"),

  setToolControl: (toolName: string, enabled: boolean) =>
    request<ToolControlItem[]>("/api/v1/system/tool-controls", {
      method: "POST",
      body: JSON.stringify({ tool_name: toolName, enabled }),
    }),

  getBudgets: () => request<ExecutionBudgets>("/api/v1/system/budgets"),

  updateBudgets: (payload: ExecutionBudgets) =>
    request<ExecutionBudgets>("/api/v1/system/budgets", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  testProviderConnection: () =>
    request<ProviderStatus>("/api/v1/system/provider/test", { method: "POST" }),

  getIdentityOverview: () => request<IdentityProfileOverview>("/api/v1/identity"),

  getMemorySummary: () => request<MemorySummaryCounts>("/api/v1/memories/summary"),

  listMemories: (params?: {
    category?: MemoryCategory;
    status?: MemoryStatus;
    confirmation_status?: MemoryConfirmationStatus;
    provenance_type?: MemoryProvenanceType;
    project_id?: string;
    goal_id?: string;
    include_expired?: boolean;
    expired_only?: boolean;
    limit?: number;
    offset?: number;
  }) => {
    const search = new URLSearchParams();
    if (params?.category) search.set("category", params.category);
    if (params?.status) search.set("status", params.status);
    if (params?.confirmation_status) search.set("confirmation_status", params.confirmation_status);
    if (params?.provenance_type) search.set("provenance_type", params.provenance_type);
    if (params?.project_id) search.set("project_id", params.project_id);
    if (params?.goal_id) search.set("goal_id", params.goal_id);
    if (params?.include_expired) search.set("include_expired", "true");
    if (params?.expired_only) search.set("expired_only", "true");
    if (params?.limit !== undefined) search.set("limit", String(params.limit));
    if (params?.offset !== undefined) search.set("offset", String(params.offset));
    const qs = search.toString();
    return request<PaginatedResponse<MemoryItem>>(`/api/v1/memories${qs ? `?${qs}` : ""}`);
  },

  searchMemories: (params: {
    q: string;
    category?: MemoryCategory;
    project_id?: string;
    goal_id?: string;
    limit?: number;
  }) => {
    const search = new URLSearchParams();
    search.set("q", params.q);
    if (params.category) search.set("category", params.category);
    if (params.project_id) search.set("project_id", params.project_id);
    if (params.goal_id) search.set("goal_id", params.goal_id);
    if (params.limit !== undefined) search.set("limit", String(params.limit));
    return request<MemorySearchResponse>(`/api/v1/memories/search?${search.toString()}`);
  },

  getMemoryDetail: (id: string) => request<MemoryDetail>(`/api/v1/memories/${id}`),

  updateMemory: (
    id: string,
    payload: { expected_revision: number; title?: string; content: string },
  ) =>
    request<MemoryItem>(`/api/v1/memories/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  confirmMemory: (id: string, confirm: boolean) =>
    request<MemoryItem>(`/api/v1/memories/${id}/confirm`, {
      method: "POST",
      body: JSON.stringify({ confirm }),
    }),

  archiveMemory: (id: string) =>
    request<MemoryItem>(`/api/v1/memories/${id}/archive`, { method: "POST" }),

  restoreMemory: (id: string) =>
    request<MemoryItem>(`/api/v1/memories/${id}/restore`, { method: "POST" }),

  deleteMemoryPermanently: (id: string) =>
    request<void>(`/api/v1/memories/${id}`, { method: "DELETE" }),

  getPersonalContext: (
    params?: {
      scope?: ContextScope;
      q?: string;
      max_items?: number;
    },
    signal?: AbortSignal,
  ) => {
    const search = new URLSearchParams();
    if (params?.scope) search.set("scope", params.scope);
    if (params?.q) search.set("q", params.q);
    if (params?.max_items !== undefined) search.set("max_items", String(params.max_items));
    const qs = search.toString();
    return request<PersonalContextSnapshot>(
      qs ? `/api/v1/personal-context?${qs}` : "/api/v1/personal-context",
      signal ? { signal } : undefined,
    );
  },

  generateGoalProposal: (goalId: string, additionalContext = "") =>
    request<GoalProposal>(`/api/v1/goals/${goalId}/proposals`, {
      method: "POST",
      body: JSON.stringify({ additional_context: additionalContext }),
    }),

  listGoalProposals: (goalId: string) =>
    request<GoalProposal[]>(`/api/v1/goals/${goalId}/proposals`),

  approveGoalProposal: (goalId: string, proposalId: string, expectedProposalVersion: number) =>
    request<GoalProposal>(`/api/v1/goals/${goalId}/proposals/${proposalId}/approve`, {
      method: "POST",
      body: JSON.stringify({ expected_proposal_version: expectedProposalVersion }),
    }),

  rejectGoalProposal: (
    goalId: string,
    proposalId: string,
    expectedProposalVersion: number,
    reason?: string,
  ) =>
    request<GoalProposal>(`/api/v1/goals/${goalId}/proposals/${proposalId}/reject`, {
      method: "POST",
      body: JSON.stringify({
        expected_proposal_version: expectedProposalVersion,
        reason: reason ?? null,
      }),
    }),

  getGoalProgress: (goalId: string) =>
    request<GoalProgress>(`/api/v1/goals/${goalId}/progress`),

  getGoalHealth: (goalId: string) =>
    request<GoalHealth>(`/api/v1/goals/${goalId}/health`),

  getMilestoneDependencies: (goalId: string) =>
    request<MilestoneDependencyGraph>(`/api/v1/goals/${goalId}/milestones/dependencies`),

  submitMilestoneEvidence: (
    goalId: string,
    milestoneId: string,
    payload: { summary: string; reference?: string; mark_ready_for_review?: boolean },
  ) =>
    request<GoalMilestoneDetail>(
      `/api/v1/goals/${goalId}/milestones/${milestoneId}/evidence`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    ),

  updateMilestoneStatus: (
    goalId: string,
    milestoneId: string,
    status: MilestoneStatus,
    expectedGoalVersion: number,
  ) =>
    request<GoalMilestoneDetail>(
      `/api/v1/goals/${goalId}/milestones/${milestoneId}/status`,
      {
        method: "PATCH",
        body: JSON.stringify({ status, expected_goal_version: expectedGoalVersion }),
      },
    ),

  listDomains: (signal?: AbortSignal) =>
    request<DomainListResponse>("/api/v1/domains", { signal }),

  getDomainContext: (
    domain: PrimaryDomain,
    params?: { q?: string; include_ai?: boolean; max_items?: number },
    signal?: AbortSignal,
  ) => {
    const qs = new URLSearchParams();
    if (params?.q) qs.set("q", params.q);
    if (params?.include_ai) qs.set("include_ai", "true");
    if (params?.max_items) qs.set("max_items", String(params.max_items));
    const query = qs.toString();
    return request<DomainContextResponse>(
      `/api/v1/domains/${domain}/context${query ? `?${query}` : ""}`,
      { signal },
    );
  },

  getPlanningCapacity: (signal?: AbortSignal) =>
    request<PlanningCapacityState>("/api/v1/planning/capacity", { signal }),

  getPlanningReport: (proposalId: string, signal?: AbortSignal) =>
    request<PlanningReport>(`/api/v1/planning/proposals/${proposalId}/report`, { signal }),

  listPlanningExecutions: (proposalId: string, signal?: AbortSignal, offset = 0) =>
    request<PlanningExecutionBatch[]>(
      `/api/v1/planning/proposals/${proposalId}/executions?limit=20&offset=${offset}`,
      { signal },
    ),

  getPlanningExecution: (batchId: string, signal?: AbortSignal) =>
    request<PlanningExecutionBatch>(`/api/v1/planning/executions/${batchId}`, { signal }),

  getExecutionReport: (batchId: string, signal?: AbortSignal) =>
    request<ExecutionReport>(`/api/v1/planning/executions/${batchId}/report`, { signal }),

  createReportJob: (kind: ReportKind, sourceId: string) =>
    request<ReportJob>("/api/v1/report-jobs", {
      method: "POST", body: JSON.stringify({ kind, source_id: sourceId }),
    }),

  getReportJob: (jobId: string, signal?: AbortSignal) =>
    request<ReportJob>(`/api/v1/report-jobs/${jobId}`, { signal }),

  listReportJobs: (
    params?: { kind?: ReportKind; status?: ReportJobStatus; sourceId?: string; limit?: number },
    signal?: AbortSignal,
  ) => {
    const qs = new URLSearchParams();
    if (params?.kind) qs.set("kind", params.kind);
    if (params?.status) qs.set("status", params.status);
    if (params?.sourceId) qs.set("source_id", params.sourceId);
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request<ReportJob[]>(`/api/v1/report-jobs${suffix}`, { signal });
  },

  preparePlanningExecution: (proposalId: string, idempotencyKey: string) =>
    request<PlanningExecutionBatch>(`/api/v1/planning/proposals/${proposalId}/prepare-execution`, {
      method: "POST", body: JSON.stringify({ idempotency_key: idempotencyKey }),
    }),

  runPlanningExecution: (batchId: string) =>
    request<PlanningExecutionChunk>(`/api/v1/planning/executions/${batchId}/run`, {
      method: "POST", body: JSON.stringify({ max_items: 5 }),
    }),

  cancelPlanningExecution: (batchId: string) =>
    request<PlanningExecutionBatch>(`/api/v1/planning/executions/${batchId}/cancel`, { method: "POST" }),

  reconcilePlanningExecution: (batchId: string) =>
    request<PlanningExecutionBatch>(`/api/v1/planning/executions/${batchId}/reconcile`, { method: "POST" }),

  decidePlanningExecutionApproval: (batchId: string, approvalId: string, decision: "approve" | "reject") =>
    request<PlanningExecutionBatch>(`/api/v1/planning/executions/${batchId}/approvals/${approvalId}/resolve`, {
      method: "POST", body: JSON.stringify({ decision }),
    }),

  retryPlanningExecution: (batchId: string, itemId: string, idempotencyKey: string) =>
    request<PlanningExecutionBatch>(`/api/v1/planning/executions/${batchId}/items/${itemId}/retry`, {
      method: "POST", body: JSON.stringify({ idempotency_key: idempotencyKey }),
    }),

  resolveUncertainPlanningExecution: (batchId: string, itemId: string, payload: ResolveUncertainRequest) =>
    request<PlanningExecutionBatch>(`/api/v1/planning/executions/${batchId}/items/${itemId}/resolve-uncertain`, {
      method: "POST", body: JSON.stringify(payload),
    }),

  updatePlanningCapacity: (payload: {
    weekday_capacity_hours?: number | null;
    weekend_capacity_hours?: number | null;
    buffer_ratio?: number;
    max_domain_share_ratio?: number;
    expected_version?: number | null;
  }) =>
    request<PlanningCapacityState>("/api/v1/planning/capacity", {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  generatePlanningProposal: (payload: {
    horizon: PlanningHorizon;
    start_date: string;
    end_date?: string | null;
    scope_domain?: PrimaryDomain | null;
  }) =>
    request<PlanningProposal>("/api/v1/planning/proposals", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  listPlanningProposals: (signal?: AbortSignal) =>
    request<PlanningProposalListResponse>("/api/v1/planning/proposals", { signal }),

  getPlanningProposal: (proposalId: string, signal?: AbortSignal) =>
    request<PlanningProposal>(`/api/v1/planning/proposals/${proposalId}`, { signal }),

  refreshPlanningProposal: (proposalId: string) =>
    request<PlanningProposal>(`/api/v1/planning/proposals/${proposalId}/refresh`, {
      method: "POST",
    }),

  adjustPlanningProposal: (
    proposalId: string,
    payload: {
      expected_version: number;
      item_id: string;
      action: "move_date" | "exclude";
      target_date?: string | null;
      reason?: string;
    },
  ) =>
    request<PlanningProposal>(`/api/v1/planning/proposals/${proposalId}/adjust`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  approvePlanningProposal: (
    proposalId: string,
    payload: { expected_version: number; note?: string | null },
  ) =>
    request<PlanningProposal>(`/api/v1/planning/proposals/${proposalId}/approve`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  rejectPlanningProposal: (
    proposalId: string,
    payload: { expected_version: number; note?: string | null },
  ) =>
    request<PlanningProposal>(`/api/v1/planning/proposals/${proposalId}/reject`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};

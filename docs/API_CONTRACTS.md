# API and Event Contracts

Version all public endpoints under `/api/v1`. JSON request/response. Use authenticated sessions or OAuth/OIDC; exact auth provider is an implementation decision.

## REST endpoints

### Phase 1 implemented (`/api/v1`)
- `GET /health`, `GET /api/v1/health` — liveness metadata (non-sensitive)
- `GET /api/v1/auth/status` — initialization & bootstrap availability
- `POST /api/v1/auth/bootstrap` — controlled one-time owner account creation
- `POST /api/v1/auth/login` — Argon2id login issuing `HttpOnly` session + CSRF cookies
- `POST /api/v1/auth/logout` — revokes server-side session and clears cookies
- `GET /api/v1/auth/me`, `PATCH /api/v1/auth/me` — owner profile & identity principles
- `GET /api/v1/goals`, `POST /api/v1/goals`, `GET /api/v1/goals/{id}`, `PATCH /api/v1/goals/{id}`, `DELETE /api/v1/goals/{id}`
- `GET /api/v1/projects`, `POST /api/v1/projects`, `GET /api/v1/projects/{id}`, `PATCH /api/v1/projects/{id}`, `DELETE /api/v1/projects/{id}`
- `GET /api/v1/tasks`, `POST /api/v1/tasks`, `GET /api/v1/tasks/{id}`, `PATCH /api/v1/tasks/{id}`, `DELETE /api/v1/tasks/{id}`
- `GET /api/v1/dashboard/summary` — live counts, today's/overdue/upcoming tasks, active goals/projects, recent activity
- `GET /api/v1/activity` — paginated, filterable audit event history

### Phase 2 implemented (`/api/v1/workflows`)
- `POST /api/v1/workflows` — submit and run a deterministic orchestration workflow (mock provider in Phase 2)
- `GET /api/v1/workflows` — paginated list of user's workflows (filterable by `state`)
- `GET /api/v1/workflows/{workflow_id}` — workflow detail with `agent_runs`, `execution_records`, and `verification_records`
- `POST /api/v1/workflows/{workflow_id}/cancel` — cancel a non-terminal workflow (`409` if already terminal)
- `GET /api/v1/workflows/{workflow_id}/events` — chronological workflow state transition events
- `GET /api/v1/workflows/{workflow_id}/plan` — validated plan and ordered `plan_steps`

### Phase 3A implemented (`/api/v1/workflows/{workflow_id}/...`)
- `GET /api/v1/workflows/{workflow_id}/approvals` — list approval requests for workflow
- `GET /api/v1/workflows/{workflow_id}/approvals/{approval_id}` — inspect a single approval request
- `POST /api/v1/workflows/{workflow_id}/approvals/{approval_id}/resolve` — approve or reject (`WAITING_APPROVAL` → `READY` or `BLOCKED`) without executing
- `POST /api/v1/workflows/{workflow_id}/approvals/{approval_id}/revoke` — revoke `PENDING` or `APPROVED` approval (→ `BLOCKED`)
- `POST /api/v1/workflows/{workflow_id}/execute` — explicitly execute an approved `READY` workflow

### Planned endpoints (Phase 3B+)
- `GET /api/v1/workflows/{workflow_id}`
- `POST /api/v1/workflows/{workflow_id}/cancel`
- `GET /api/v1/workflows/{workflow_id}/events`
- `GET /api/v1/approvals`
- `POST /api/v1/approvals/{approval_id}/approve`
- `POST /api/v1/approvals/{approval_id}/reject`
- `GET /api/v1/memory`
- `PATCH /api/v1/memory/{memory_id}`
- `DELETE /api/v1/memory/{memory_id}`
- `GET /api/v1/audit`

## Example workflow request
```json
{
  "goal_id": "uuid",
  "objective": "Research and plan a portfolio project",
  "domain": "career",
  "constraints": {
    "max_steps": 20,
    "max_tool_calls": 8,
    "max_duration_seconds": 900,
    "max_cost": 0.50
  },
  "autonomy_profile": "routine"
}
```

## Example action proposal
```json
{
  "tool": "workspace.write_file",
  "tool_version": 1,
  "arguments": {
    "workspace_id": "approved-workspace",
    "relative_path": "docs/plan.md",
    "content_ref": "artifact://uuid"
  },
  "risk_class": "A1",
  "purpose": "Create the accepted project plan",
  "expected_side_effects": ["Create or update one file"],
  "idempotency_key": "uuid"
}
```

## Events
`goal.created`, `task.created`, `workflow.started`, `agent.run.started`, `agent.run.completed`, `tool.action.proposed`, `policy.evaluated`, `approval.requested`, `tool.action.started`, `tool.action.completed`, `tool.action.failed`, `verification.passed`, `verification.failed`, `workflow.completed`, `workflow.blocked`, `workflow.cancelled`.

Events include `event_id`, `event_version`, `occurred_at`, `user_id`, `workflow_id`, `correlation_id` and typed payload.

## API rules
- Validate all inputs server-side.
- Use pagination and filtering for list endpoints.
- Use optimistic concurrency/version fields for mutable records.
- Return stable machine-readable error codes.
- Apply rate limits.
- Never expose provider secrets or raw internal stack traces.
- Require CSRF protection for cookie-authenticated mutations.
- Approval endpoints verify exact payload hash and expiry.

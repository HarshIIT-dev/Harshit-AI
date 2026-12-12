# Initial Data Model

Use PostgreSQL as the system of record. UUID primary keys. UTC timestamps. JSONB only for versioned structured payloads, not as a substitute for relational constraints.

## Core tables

### Phase 1 implemented tables (Alembic `0001_initial_phase1`)
1. **`users`**: `id (UUID PK), email (unique), display_name, password_hash (Argon2id), role, status (active|disabled), identity_principles_json, preferences_json, created_at, updated_at`
   *(Note: In Phase 1, user identity principles and preferences are stored directly on `users` to avoid unnecessary tables before Phase 5's versioned `identity_profiles`.)*
2. **`user_sessions`**: `id (UUID PK), user_id (FK -> users.id CASCADE), session_token_hash (SHA-256 unique), csrf_token_hash (SHA-256), expires_at, revoked_at, last_seen_at, user_agent, ip_address, created_at`
3. **`goals`**: `id (UUID PK), user_id (FK -> users.id CASCADE), title, description, category, status (active|paused|completed|archived), priority (low|medium|high|critical), target_date, progress (0..100), created_at, updated_at`
4. **`projects`**: `id (UUID PK), user_id (FK -> users.id CASCADE), goal_id (FK -> goals.id SET NULL), name, description, status (active|paused|completed|archived), priority (low|medium|high|critical), start_date, target_date, created_at, updated_at`
5. **`tasks`**: `id (UUID PK), user_id (FK -> users.id CASCADE), project_id (FK -> projects.id SET NULL), goal_id (FK -> goals.id SET NULL), title, description, status (pending|in_progress|completed|cancelled), priority (low|medium|high|critical), due_date, completed_at, created_at, updated_at`
6. **`audit_events`**: `id (UUID PK), actor_id (FK -> users.id SET NULL), event_type, entity_type, entity_id, metadata_json, created_at`

### Phase 2 implemented tables (Alembic `0002_phase2_orchestration`)
7. **`workflows`**: `id (UUID PK), user_id (FK -> users.id CASCADE), goal_id (FK -> goals.id SET NULL), original_request, intent_classification, state, state_version, current_step, retry_count, failure_info_json, metadata_json, summary, completed_at, created_at, updated_at`
8. **`workflow_events`**: `id (UUID PK), workflow_id (FK -> workflows.id CASCADE), from_state, to_state, event_type, reason, metadata_json, created_at`
9. **`agent_runs`**: `id (UUID PK), workflow_id (FK -> workflows.id CASCADE), agent_role, model_provider, model_name, schema_version, input_json, output_json, status, token_usage_json, error_message, started_at, finished_at`
10. **`plans`**: `id (UUID PK), workflow_id (FK -> workflows.id CASCADE UNIQUE), goal, validation_status, validation_errors_json, created_at`
11. **`plan_steps`**: `id (UUID PK), plan_id (FK -> plans.id CASCADE), step_key, step_order, title, description, dependencies_json, required_capability, risk_class, expected_output, verification_criteria, tool_name, tool_args_json, policy_decision, policy_reason, status, created_at, updated_at`
12. **`execution_records`**: `id (UUID PK), workflow_id (FK -> workflows.id CASCADE), plan_id (FK -> plans.id CASCADE), plan_step_id (FK -> plan_steps.id CASCADE), attempt_number, idempotency_key (UNIQUE), tool_name, input_payload_hash, status, verification_status, output_json, error_message, started_at, finished_at` (Unique `(plan_step_id, attempt_number)`)
13. **`verification_records`**: `id (UUID PK), workflow_id (FK -> workflows.id CASCADE), plan_step_id (FK -> plan_steps.id CASCADE), expected_result, actual_result, status, evidence_json, failure_explanation, verified_at`
14. **`approval_requests`**: `id (UUID PK), workflow_id (FK -> workflows.id CASCADE), plan_id (FK -> plans.id CASCADE), plan_step_id (FK -> plan_steps.id CASCADE), user_id (FK -> users.id CASCADE), capability, risk_class, action_payload_json, payload_hash, reason, status (PENDING|APPROVED|REJECTED|EXPIRED|REVOKED|CONSUMED), decision, decided_by_user_id, expires_at, created_at, resolved_at, revoked_at, consumed_at`

### Phase 5B implemented tables (Alembic `0006_phase5b_memory_persistence`)
15. **`identity_profiles`**: Versioned user identity snapshots (`user_id`, `version`, `is_active` partial unique index, `preferred_name`, `background_summary`, `skills_json`, `principles_json`, `preferences_json`, `constraints_json`, `reserved_decisions_json`).
16. **`goal_milestones`**: Ordered milestones extending `goals` with composite FK `(goal_id, user_id)`.
17. **`project_contexts`**: Optimistically versioned project architecture/stack/blockers/next-actions extending `projects` with composite FK `(project_id, user_id)`.
18. **`project_decisions`**: Project-level architecture decisions with composite FK `(project_id, user_id)`.
19. **`memory_items`**: Owner-scoped persistent memories (`category`, `provenance_type`, `source_trust`, `confidence`, `confirmation_status`, `status`, `revision_number`, `expires_at` required for `working`).
20. **`memory_revisions`**: Immutable historical revision records with composite FK `(memory_id, user_id)`.
21. **`memory_relationships`**: Directed links (`related_to|derived_from|contradicts|supersedes|belongs_to_project|supports_goal`) with dual composite FKs enforcing same-user isolation.
22. **`memory_access_logs`**: Content-free operation log (`retrieval|creation|update|confirmation|archive|deletion|feedback`).
23. **`memory_feedback`**: User feedback (`correct|incorrect|outdated|not_useful|do_not_use`) with composite FK `(memory_id, user_id)`.

## Planned tables (Phase 3+)
### identity_profiles (Phase 5)
`id, user_id, version, principles_json, preferences_json, constraints_json, reserved_decisions_json, created_at, updated_at`

### goals
`id, user_id, title, description, domain, success_criteria_json, priority, status, target_date, created_at, updated_at`

### projects
`id, user_id, goal_id, name, description, status, workspace_id, created_at, updated_at`

### tasks
`id, user_id, goal_id, project_id, parent_task_id, title, description, domain, status, priority, due_at, dependencies_json, acceptance_criteria_json, risk_class, created_at, updated_at`

### workflows
`id, user_id, goal_id, task_id, template, state, state_version, budget_json, started_at, finished_at, cancel_requested_at`

### agent_runs
`id, workflow_id, task_id, agent_role, model_provider, model_name, schema_version, input_ref, output_ref, status, token_usage_json, cost_estimate, started_at, finished_at`

### tool_actions
`id, workflow_id, agent_run_id, tool_name, tool_version, normalized_args_hash, resource_ref, risk_class, policy_decision, approval_id, idempotency_key, status, result_ref, created_at, finished_at`

### approvals
`id, user_id, action_id, payload_hash, scopes_json, status, expires_at, approved_at, rejected_at`

### memory_records
`id, user_id, type, content, source_type, source_ref, confidence, sensitivity, retention_until, status, version, supersedes_id, created_at, updated_at`

### artifacts
`id, user_id, workflow_id, task_id, storage_key, media_type, checksum, size_bytes, created_at`

### audit_events
`id, user_id, actor_type, actor_id, event_type, resource_type, resource_id, payload_hash, policy_id, outcome, metadata_redacted_json, created_at`

### tool_manifests
`id, name, version, manifest_json, enabled, created_at, updated_at`

## Constraints and indexes
- Unique `(user_id, idempotency_key)` for side-effecting actions where key is supplied.
- Unique `(tool_name, version)` in tool manifests.
- Index tasks by `(user_id, status, due_at)`.
- Index workflows by `(user_id, state, started_at)`.
- Index memory by `(user_id, type, status)`.
- Audit events append-only to application role; no update/delete permissions for runtime role.
- Foreign keys with deliberate deletion policy; preserve audit integrity while honoring data-retention policy.

## Data lifecycle
Use soft-delete/status for operational entities where needed. Personal data deletion must have an explicit cascade plan covering memory indexes, artifacts, caches and backup expiry. Avoid storing raw model prompts/responses indefinitely; store redacted content or references with retention controls.

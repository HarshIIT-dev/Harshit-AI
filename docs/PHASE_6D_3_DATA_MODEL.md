# PAIOS — Phase 6D.3: Planning-to-Execution Data Model

**Status:** Design Only (No migrations created in Phase 6D.3 design)

---

## 1. Design Principle: Minimal Bridge Without Redundant Sources of Truth

Existing tables already own their respective domains:
- `planning_plans` & `planning_plan_items`: immutable schedule snapshot (`6D.1`–`6D.2.2`).
- `tasks`, `goals`, `goal_milestones`, `goal_milestone_dependencies`: operational state (`1`–`6B`).
- `workflows`, `plans`, `plan_steps`, `execution_records`, `verification_records`, `approval_requests`: execution, verification, and approval ledger (`2`–`3A`).

Phase 6D.3 proposes **two** minimal bridge tables (`planning_execution_batches`, `planning_execution_items`) rather than duplicating workflow, step, approval, or task state.

---

## 2. Proposed Tables & Constraints

### 2.1 `planning_execution_batches`
Tracks an explicit user-initiated execution preparation over an `APPROVED` `PlanningPlan`.

| Column | Type | Constraints / Notes |
| --- | --- | --- |
| `id` | `UUID` | PK |
| `user_id` | `UUID` | `FK -> users.id ON DELETE CASCADE`, `NOT NULL` |
| `planning_plan_id` | `UUID` | `NOT NULL`; composite `FK (planning_plan_id, user_id) -> planning_plans(id, user_id) ON DELETE RESTRICT` |
| `planning_plan_version` | `INTEGER` | `NOT NULL` (snapshot of `PlanningPlan.plan_version`) |
| `source_state_hash` | `VARCHAR(64)` | `NOT NULL` (snapshot of `PlanningPlan.source_state_hash`) |
| `status` | `VARCHAR(32)` | `CHECK IN ('PREPARED', 'AWAITING_AUTHORIZATION', 'AUTHORIZED', 'RUNNING', 'PARTIAL_SUCCESS', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'SUPERSEDED_BLOCKED', 'EXPIRED')` |
| `idempotency_key` | `VARCHAR(128)` | `NOT NULL` |
| `total_items` | `INTEGER` | `NOT NULL, CHECK >= 0` |
| `eligible_items` | `INTEGER` | `NOT NULL, CHECK >= 0` |
| `blocked_items` | `INTEGER` | `NOT NULL, CHECK >= 0` |
| `failure_reason` | `TEXT` | `NULL` |
| `created_at`, `updated_at` | `TIMESTAMPTZ` | `server_default=now()` |

- **Unique Constraints:**
  - `uq_planning_exec_batches_id_user` on `(id, user_id)` (for composite owner FKs).
  - `uq_planning_exec_batches_user_idem` on `(user_id, idempotency_key)`.

### 2.2 `planning_execution_items`
Maps each selected `PlanningPlanItem` to its execution `Workflow` and reconciliation state.

| Column | Type | Constraints / Notes |
| --- | --- | --- |
| `id` | `UUID` | PK |
| `user_id` | `UUID` | `FK -> users.id ON DELETE CASCADE`, `NOT NULL` |
| `batch_id` | `UUID` | Composite `FK (batch_id, user_id) -> planning_execution_batches(id, user_id) ON DELETE CASCADE` |
| `planning_plan_item_id` | `UUID` | Composite `FK (planning_plan_item_id, user_id) -> planning_plan_items(id, user_id) ON DELETE RESTRICT` *(requires `uq_planning_items_id_user` on `planning_plan_items`)* |
| `task_id` | `UUID` | `NULL`; composite `FK (task_id, user_id) -> tasks(id, user_id) ON DELETE SET NULL` |
| `goal_id` | `UUID` | `NULL`; composite `FK (goal_id, user_id) -> goals(id, user_id) ON DELETE SET NULL` |
| `milestone_id` | `UUID` | `NULL`; composite `FK (milestone_id, user_id) -> goal_milestones(id, user_id) ON DELETE SET NULL` |
| `workflow_id` | `UUID` | `NULL`; composite `FK (workflow_id, user_id) -> workflows(id, user_id) ON DELETE RESTRICT` |
| `execution_status` | `VARCHAR(32)` | `CHECK IN ('PENDING_ELIGIBILITY', 'BLOCKED', 'SKIPPED', 'WORKFLOW_CREATED', 'AWAITING_APPROVAL', 'READY', 'RUNNING', 'VERIFIED', 'FAILED', 'CANCELLED', 'RECONCILED')` |
| `attempt_number` | `INTEGER` | `NOT NULL, default 1, CHECK >= 1` |
| `idempotency_key` | `VARCHAR(128)` | `NOT NULL, UNIQUE` |
| `evidence_submitted` | `BOOLEAN` | `NOT NULL, default false` |
| `progress_reconciled_at` | `TIMESTAMPTZ` | `NULL` |
| `blocker_reason` | `TEXT` | `NULL` |
| `created_at`, `updated_at` | `TIMESTAMPTZ` | `server_default=now()` |

- **Unique Constraints:**
  - `uq_planning_exec_items_active_plan_item`: PostgreSQL partial unique index on `(planning_plan_item_id) WHERE execution_status NOT IN ('CANCELLED', 'FAILED', 'BLOCKED', 'SKIPPED')` — prevents duplicate active/completed execution of the same `PlanningPlanItem`.
  - `uq_planning_exec_items_workflow`: `UNIQUE (workflow_id)` where `workflow_id IS NOT NULL`.

---

## 3. Entity Relationship Diagram

```mermaid
erDiagram
    users ||--o{ planning_plans : owns
    planning_plans ||--o{ planning_plan_items : contains
    planning_plans ||--o{ planning_execution_batches : "prepared into"
    planning_execution_batches ||--o{ planning_execution_items : contains
    planning_plan_items ||--o{ planning_execution_items : "mapped to"
    tasks ||--o{ planning_execution_items : targets
    workflows ||--o| planning_execution_items : executes
    workflows ||--o{ approval_requests : gates
    workflows ||--o{ execution_records : records
    workflows ||--o{ verification_records : verifies
    goal_milestones ||--o{ planning_execution_items : "receives evidence"
```

---

## 4. Deletion, Immutability & Retention

- `planning_execution_batches` has `ON DELETE RESTRICT` on `planning_plans` (consistent with `6D.2.1` historical plan immutability).
- Once a batch reaches `SUCCEEDED`, `PARTIAL_SUCCESS`, or `RECONCILED`, its `source_state_hash` and `planning_plan_version` remain immutable for auditability.
- `audit_events` records `planning_execution.batch_prepared`, `planning_execution.authorized`, `planning_execution.started`, `planning_execution.superseded_blocked`, `planning_execution.reconciled`, and `planning_execution.cancelled`.

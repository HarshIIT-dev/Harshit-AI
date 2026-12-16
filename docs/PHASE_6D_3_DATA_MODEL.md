# PAIOS — Phase 6D.3: Planning-to-Execution Data Model

**Status:** Design Only (Final Safety & Integrity Remediation — No migrations created in Phase 6D.3 design)

---

## 1. Design Principle: Minimal Bridge Without Redundant Sources of Truth

Existing tables own their respective domains:
- `planning_plans` & `planning_plan_items`: immutable schedule snapshot (`6D.1`–`6D.2.2`).
- `tasks`, `goals`, `goal_milestones`, `goal_milestone_dependencies`: operational state (`1`–`6B`).
- `workflows`, `plans`, `plan_steps`, `execution_records`, `verification_records`, `approval_requests`: execution, verification, and approval ledger (`2`–`3A`).

Phase 6D.3 proposes **two** minimal bridge tables (`planning_execution_batches`, `planning_execution_items`), plus one supporting composite unique constraint on `planning_plan_items`.

---

## 2. Proposed Tables & PostgreSQL 16 DDL

### 2.0 Supporting Constraint on `planning_plan_items`
```sql
ALTER TABLE planning_plan_items
  ADD CONSTRAINT uq_planning_items_id_plan_user UNIQUE (id, plan_id, user_id);
```

### 2.1 `planning_execution_batches`
Tracks an explicit user-initiated execution preparation (or retry batch) over an `APPROVED` `PlanningPlan`. Historical batch counters (`total_items`, `eligible_items`, `blocked_items`) are immutable snapshots of the batch at preparation time.

```sql
CREATE TABLE planning_execution_batches (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    planning_plan_id UUID NOT NULL,
    planning_plan_version INTEGER NOT NULL,
    source_state_hash VARCHAR(64) NOT NULL,
    retry_of_batch_id UUID NULL,
    status VARCHAR(32) NOT NULL,
    idempotency_key VARCHAR(128) NOT NULL,
    total_items INTEGER NOT NULL CHECK (total_items >= 0),
    eligible_items INTEGER NOT NULL CHECK (eligible_items >= 0),
    blocked_items INTEGER NOT NULL CHECK (blocked_items >= 0),
    failure_reason TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_peb_plan_user FOREIGN KEY (planning_plan_id, user_id)
        REFERENCES planning_plans(id, user_id) ON DELETE RESTRICT,
    CONSTRAINT fk_peb_retry_batch_user FOREIGN KEY (retry_of_batch_id, user_id)
        REFERENCES planning_execution_batches(id, user_id) ON DELETE RESTRICT,
    CONSTRAINT uq_planning_exec_batches_id_user UNIQUE (id, user_id),
    CONSTRAINT uq_planning_exec_batches_id_plan_user UNIQUE (id, planning_plan_id, user_id),
    CONSTRAINT uq_planning_exec_batches_user_idem UNIQUE (user_id, idempotency_key),
    CONSTRAINT ck_peb_status CHECK (status IN (
        'PREPARED', 'AWAITING_AUTHORIZATION', 'AUTHORIZED', 'RUNNING',
        'CANCELLING', 'PARTIAL_SUCCESS', 'SUCCEEDED', 'FAILED',
        'CANCELLED', 'SUPERSEDED_BLOCKED', 'EXPIRED'
    ))
);
```

### 2.2 `planning_execution_items`
Maps each selected `PlanningPlanItem` to its execution `Workflow`, attempt lineage, uncertain-outcome resolution metadata, and reconciliation state.

```sql
CREATE TABLE planning_execution_items (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    batch_id UUID NOT NULL,
    planning_plan_id UUID NOT NULL,
    planning_plan_item_id UUID NOT NULL,
    retried_from_item_id UUID NULL,
    task_id UUID NULL,
    goal_id UUID NULL,
    milestone_id UUID NULL,
    workflow_id UUID NULL,
    execution_status VARCHAR(32) NOT NULL,
    execution_outcome VARCHAR(32) NOT NULL DEFAULT 'NOT_STARTED',
    verification_outcome VARCHAR(32) NOT NULL DEFAULT 'NOT_RUN',
    retry_eligible BOOLEAN NOT NULL DEFAULT false,
    resolution_outcome VARCHAR(32) NULL,
    resolution_evidence_json JSONB NULL,
    resolved_at TIMESTAMPTZ NULL,
    attempt_number INTEGER NOT NULL DEFAULT 1 CHECK (attempt_number >= 1),
    idempotency_key VARCHAR(128) NOT NULL UNIQUE,
    evidence_submitted BOOLEAN NOT NULL DEFAULT false,
    evidence_reference VARCHAR(256) NULL,
    progress_reconciled_at TIMESTAMPTZ NULL,
    blocker_reason TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_pei_batch_plan_user FOREIGN KEY (batch_id, planning_plan_id, user_id)
        REFERENCES planning_execution_batches(id, planning_plan_id, user_id) ON DELETE CASCADE,
    CONSTRAINT fk_pei_plan_item_plan_user FOREIGN KEY (planning_plan_item_id, planning_plan_id, user_id)
        REFERENCES planning_plan_items(id, plan_id, user_id) ON DELETE RESTRICT,
    CONSTRAINT fk_pei_retry_item_user FOREIGN KEY (retried_from_item_id, user_id)
        REFERENCES planning_execution_items(id, user_id) ON DELETE RESTRICT,
    CONSTRAINT fk_pei_task_user FOREIGN KEY (task_id, user_id)
        REFERENCES tasks(id, user_id) ON DELETE SET NULL (task_id),
    CONSTRAINT fk_pei_goal_user FOREIGN KEY (goal_id, user_id)
        REFERENCES goals(id, user_id) ON DELETE SET NULL (goal_id),
    CONSTRAINT fk_pei_milestone_user FOREIGN KEY (milestone_id, user_id)
        REFERENCES goal_milestones(id, user_id) ON DELETE SET NULL (milestone_id),
    CONSTRAINT fk_pei_milestone_goal_user FOREIGN KEY (milestone_id, goal_id, user_id)
        REFERENCES goal_milestones(id, goal_id, user_id) ON DELETE SET NULL (milestone_id),
    CONSTRAINT fk_pei_workflow_user FOREIGN KEY (workflow_id, user_id)
        REFERENCES workflows(id, user_id) ON DELETE RESTRICT,
    CONSTRAINT uq_pei_id_user UNIQUE (id, user_id),
    CONSTRAINT uq_pei_retried_from_item UNIQUE (retried_from_item_id),
    CONSTRAINT uq_planning_exec_items_plan_item_attempt UNIQUE (planning_plan_item_id, attempt_number),
    CONSTRAINT ck_pei_status CHECK (execution_status IN (
        'PENDING_ELIGIBILITY', 'BLOCKED', 'SKIPPED', 'WORKFLOW_CREATED',
        'AWAITING_APPROVAL', 'READY', 'CLAIMED', 'RUNNING',
        'OUTCOME_UNCERTAIN', 'VERIFIED', 'FAILED', 'CANCELLED', 'RECONCILED'
    )),
    CONSTRAINT ck_pei_execution_outcome CHECK (execution_outcome IN (
        'NOT_STARTED', 'NOT_EXECUTED', 'EXECUTED', 'UNCERTAIN'
    )),
    CONSTRAINT ck_pei_verification_outcome CHECK (verification_outcome IN (
        'NOT_RUN', 'PASSED', 'FAILED'
    )),
    CONSTRAINT ck_pei_retry_safety CHECK (
        (retry_eligible = false) OR (
            execution_status = 'FAILED' AND execution_outcome = 'NOT_EXECUTED'
        )
    ),
    CONSTRAINT ck_pei_verified_consistency CHECK (
        (execution_status NOT IN ('VERIFIED', 'RECONCILED')) OR (
            execution_outcome = 'EXECUTED'
            AND verification_outcome = 'PASSED'
            AND retry_eligible = false
        )
    ),
    CONSTRAINT ck_pei_uncertain_consistency CHECK (
        (execution_status != 'OUTCOME_UNCERTAIN') OR (
            execution_outcome = 'UNCERTAIN' AND retry_eligible = false
        )
    ),
    CONSTRAINT ck_pei_resolution_outcome CHECK (
        resolution_outcome IS NULL OR resolution_outcome IN (
            'CONFIRMED_NOT_EXECUTED', 'CONFIRMED_EXECUTED', 'STILL_UNKNOWN'
        )
    )
);

CREATE UNIQUE INDEX uq_planning_exec_items_active_plan_item
    ON planning_execution_items (planning_plan_item_id)
    WHERE execution_status NOT IN ('CANCELLED', 'FAILED', 'BLOCKED', 'SKIPPED');

CREATE UNIQUE INDEX uq_planning_exec_items_workflow
    ON planning_execution_items (workflow_id)
    WHERE workflow_id IS NOT NULL;
```

---

## 3. Why This Satisfies Every PostgreSQL 16 `ON DELETE`, `FK`, and `CHECK` Rule

1. **Goal Deletion (`DELETE FROM goals`):**
   - `goals` has `goal_milestones.goal_id -> goals.id ON DELETE CASCADE`.
   - When a `Goal` is deleted, `fk_pei_goal_user` fires `ON DELETE SET NULL (goal_id)` (nulling **only** `goal_id`, leaving `user_id NOT NULL` intact), and `goal_milestones` cascade deletion triggers `fk_pei_milestone_user` + `fk_pei_milestone_goal_user` `ON DELETE SET NULL (milestone_id)` (nulling **only** `milestone_id`).
   - Why no immediate `CHECK (milestone_id IS NULL OR goal_id IS NOT NULL)`? An immediate row-level `CHECK` would fail if `fk_pei_goal_user` nulled `goal_id` before `goal_milestones` cascade nulled `milestone_id`. Instead, `fk_pei_milestone_goal_user` uses PostgreSQL `MATCH SIMPLE` (immediately satisfied once either `goal_id` or `milestone_id` is `NULL`), and a **`DEFERRABLE INITIALLY DEFERRED` constraint trigger** (`trg_pei_milestone_goal_consistent`) validates `milestone_id IS NULL OR goal_id IS NOT NULL` at `COMMIT` time (consistent with `ADR-017`).
2. **Task Deletion (`DELETE FROM tasks`):** `fk_pei_task_user` uses `ON DELETE SET NULL (task_id)`, nulling only `task_id` while preserving `user_id` and historical execution auditability.
3. **Milestone Deletion (`DELETE FROM goal_milestones`):** `fk_pei_milestone_user` and `fk_pei_milestone_goal_user` use `ON DELETE SET NULL (milestone_id)`, nulling only `milestone_id` while preserving `goal_id` and `user_id`.
4. **Planning Plan / Plan Item Deletion (`DELETE FROM planning_plans | planning_plan_items`):** `ON DELETE RESTRICT` on `fk_peb_plan_user` and `fk_pei_plan_item_plan_user` blocks deletion of any plan/item referenced by execution history (complementing `trg_planning_plans_immutable`).
5. **Workflow Deletion (`DELETE FROM workflows`):** `ON DELETE RESTRICT` on `fk_pei_workflow_user` preserves the workflow, execution, and verification ledger.

---

## 4. Database-Enforced vs. Service-Validated Invariants

| Invariant | Enforcement Layer | Mechanism |
| --- | --- | --- |
| Owner isolation across all links | **PostgreSQL 16 DB** | Composite FKs including `user_id` on every parent/child relationship |
| Execution item belongs to batch's exact `PlanningPlan` | **PostgreSQL 16 DB** | Dual 3-column FKs `fk_pei_batch_plan_user` and `fk_pei_plan_item_plan_user` |
| Milestone belongs to `goal_id` without breaking `DELETE FROM goals` | **PostgreSQL 16 DB** | `fk_pei_milestone_goal_user` (`MATCH SIMPLE`) + `DEFERRABLE INITIALLY DEFERRED` trigger `trg_pei_milestone_goal_consistent` |
| No duplicate active/uncertain/verified item execution | **PostgreSQL 16 DB** | Partial unique index `uq_planning_exec_items_active_plan_item` |
| Initial equality of `(task_id, goal_id, milestone_id)` with `PlanningPlanItem` | **Service Validation** | Copied deterministically from `PlanningPlanItem` at preparation time (cannot be a permanent equality constraint because operational FKs may later `SET NULL`) |

---

## 5. Entity Relationship Diagram

```mermaid
erDiagram
    users ||--o{ planning_plans : owns
    planning_plans ||--o{ planning_plan_items : contains
    planning_plans ||--o{ planning_execution_batches : "prepared into (ON DELETE RESTRICT)"
    planning_execution_batches ||--o{ planning_execution_items : "contains (id, planning_plan_id, user_id)"
    planning_execution_batches ||--o| planning_execution_batches : "retry_of_batch_id"
    planning_plan_items ||--o{ planning_execution_items : "mapped to (id, plan_id, user_id)"
    planning_execution_items ||--o| planning_execution_items : "retried_from_item_id"
    tasks ||--o{ planning_execution_items : "ON DELETE SET NULL (task_id)"
    goals ||--o{ planning_execution_items : "ON DELETE SET NULL (goal_id)"
    goal_milestones ||--o{ planning_execution_items : "ON DELETE SET NULL (milestone_id)"
    workflows ||--o| planning_execution_items : "executes (ON DELETE RESTRICT)"
    workflows ||--o{ approval_requests : gates
    workflows ||--o{ execution_records : records
    workflows ||--o{ verification_records : verifies
```

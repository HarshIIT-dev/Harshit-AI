# PAIOS Phase 6D.3 — Final Retry-Safety Consistency Review

**Status:** Design Only (Awaiting Explicit Human Approval)  
**Scope:** Independent consistency review of execution outcome, verification outcome, retry eligibility, retry lineage, batch cancellation, and PostgreSQL 16 deletion semantics. Zero code, models, migrations, APIs, frontend components, or tests were created or modified.

---

## 1. Finding-by-Finding Analysis

1. **Separating Execution Outcome from Verification Outcome:** Previously, `CONFIRMED_NOT_EXECUTED` and `CONFIRMED_EXECUTED` with failed verification both ended in `execution_status = 'FAILED'`, making retry safety dependent on inspecting nullable `resolution_outcome` or logs. **Correction:** Added three orthogonal `NOT NULL` columns (`execution_outcome`, `verification_outcome`, `retry_eligible`) with database `CHECK` constraints (`ck_pei_retry_safety`, `ck_pei_verified_consistency`, `ck_pei_uncertain_consistency`).
2. **Deterministic Retry Eligibility:** `retry()` now cannot infer permission from `execution_status == 'FAILED'`; PostgreSQL `ck_pei_retry_safety` makes `retry_eligible = true` impossible unless `execution_status = 'FAILED' AND execution_outcome = 'NOT_EXECUTED'`, and the service checks `execution_status == 'FAILED'`, `execution_outcome == 'NOT_EXECUTED'`, and `retry_eligible is True`.
3. **Retry Lineage & Competing Attempts:** Added `uq_pei_retried_from_item UNIQUE (retried_from_item_id)` alongside `uq_planning_exec_items_plan_item_attempt` and `uq_planning_exec_items_active_plan_item`, preventing any item from being retried into competing attempts while keeping historical batch counters immutable (`retry_of_batch_id`).
4. **Cancellation & `OUTCOME_UNCERTAIN`:** `CANCELLING` cannot transition to `CANCELLED` while any item is `CLAIMED`, `RUNNING`, or `OUTCOME_UNCERTAIN`, and resolving an `OUTCOME_UNCERTAIN` item as `CONFIRMED_EXECUTED` (even with failed verification) transitions `CANCELLING` to `PARTIAL_SUCCESS` or `FAILED` rather than `CANCELLED`, preserving execution evidence.
5. **PostgreSQL 16 Deletion Semantics *(Proposed — Execution Pending)*:** `trg_goals_clear_pei_refs` (`BEFORE DELETE ON goals`) + `fk_pei_goal_user` (`ON DELETE SET NULL (goal_id)`) + `fk_pei_milestone_goal_user` (`ON DELETE SET NULL (milestone_id)`) + immediate `ck_pei_milestone_requires_goal` deterministically handle `DELETE FROM goals` cascades (canonical inventory in [PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md) §3–4).

---

## 2. Exact State & Field Definitions (`planning_execution_items`)

| Field | Allowed Values | Authority Permitted to Set |
| --- | --- | --- |
| `execution_status` | `PENDING_ELIGIBILITY`, `BLOCKED`, `SKIPPED`, `WORKFLOW_CREATED`, `AWAITING_APPROVAL`, `READY`, `CLAIMED`, `RUNNING`, `OUTCOME_UNCERTAIN`, `VERIFIED`, `FAILED`, `CANCELLED`, `RECONCILED` | Execution coordinator (`Tx1`–`Tx5`, `cancel`, `resolve-uncertain`) |
| `execution_outcome` | `NOT_STARTED`, `NOT_EXECUTED`, `DISPATCHED`, `EXECUTED`, `UNCERTAIN` | Execution coordinator (`Tx4a_start` -> `DISPATCHED`; `Tx4b_finish` / `resolve-uncertain` -> `EXECUTED`/`NOT_EXECUTED`/`UNCERTAIN`) |
| `verification_outcome` | `NOT_RUN`, `PASSED`, `FAILED` | Independent `verifier` / `VerificationRecord` handler (`Tx4` / `resolve-uncertain`) |
| `retry_eligible` | `BOOLEAN` (`true` iff `execution_status = 'FAILED' AND execution_outcome = 'NOT_EXECUTED'`) | Derived by coordinator; enforced by PostgreSQL `ck_pei_retry_safety` |

---

## 3. Retry Eligibility Decision Table

| Scenario | `execution_status` | `execution_outcome` | `verification_outcome` | `retry_eligible` | Retry Allowed? |
| --- | --- | --- | --- | :---: | :---: |
| Pre-invocation failure (proven no tool call) | `FAILED` | `NOT_EXECUTED` | `NOT_RUN` | `true` | **Yes** (if plan still `APPROVED` & fresh) |
| `OUTCOME_UNCERTAIN` -> `CONFIRMED_NOT_EXECUTED` | `FAILED` | `NOT_EXECUTED` | `NOT_RUN` | `true` | **Yes** (if plan still `APPROVED` & fresh) |
| `OUTCOME_UNCERTAIN` -> `CONFIRMED_EXECUTED` (verif. passed) | `VERIFIED` | `EXECUTED` | `PASSED` | `false` | **Never** |
| `OUTCOME_UNCERTAIN` -> `CONFIRMED_EXECUTED` (verif. failed) | `FAILED` | `EXECUTED` | `FAILED` | `false` | **Never** |
| Normal execution succeeded, verification failed | `FAILED` | `EXECUTED` | `FAILED` | `false` | **Never** |
| `OUTCOME_UNCERTAIN` -> `STILL_UNKNOWN` | `OUTCOME_UNCERTAIN` | `UNCERTAIN` | `NOT_RUN` | `false` | **Never** |
| Already retried (`retried_from_item_id` exists) | `FAILED` | `NOT_EXECUTED` | `NOT_RUN` | `true` | **Blocked** (`uq_pei_retried_from_item`) |

---

## 4. PostgreSQL Constraints & Transaction Rules

- **Outcome/Retry Safety Constraints:** `ck_pei_retry_safety` (`retry_eligible = (execution_status = 'FAILED' AND execution_outcome = 'NOT_EXECUTED')`), `ck_pei_claimed_requires_workflow`, `ck_pei_outcome_status_consistency`, `ck_pei_resolution_fields` (`evidence_type`/`proof_ref`), `trg_pei_initial_state_guard` (`BEFORE INSERT`), `trg_pei_state_tuple_guard` + `trg_er_serialize_with_pei` (blocks same-status tuple bypasses, `OUTCOME_UNCERTAIN -> FAILED` without `CONFIRMED_NOT_EXECUTED`, `CLAIMED -> FAILED` if `ExecutionRecord` exists, and rewriting resolved evidence or lineage), and authoritative resolution chain `planning_execution_resolutions` (`uq_per_supersedes`, `trg_per_immutable`, `trg_per_chain_integrity`, `trg_per_sync_with_item`, `trg_pei_require_resolution_history`, `ON DELETE RESTRICT`, `REVOKE TRUNCATE`).
- **Lineage & Concurrency Constraints:** `fk_peb_retry_batch_plan_user`, `fk_pei_retry_item_lineage`, `uq_pei_retried_from_item UNIQUE (retried_from_item_id)`, `uq_planning_exec_items_plan_item_attempt UNIQUE (planning_plan_item_id, attempt_number)`, `trg_pei_retry_lineage_check` (locks batch then source item `FOR SHARE`), `trg_peb_terminal_no_active_items` + `trg_pei_block_active_in_terminal_batch` (serializes on `planning_execution_batches FOR SHARE`), `uq_planning_exec_items_active_plan_item` (`WHERE execution_status NOT IN ('CANCELLED', 'FAILED', 'BLOCKED', 'SKIPPED')`).
- **Retry Transaction:** Locks `original_item FOR UPDATE` -> `_lock_input_fence(user_id)` -> `PlanningPlan FOR UPDATE` -> validates `execution_status == 'FAILED'`, `execution_outcome == 'NOT_EXECUTED'`, `retry_eligible is True`, `PlanningPlan.status == 'APPROVED'`, `now < expires_at`, `source_state_hash == original_batch.source_state_hash` -> creates new `PlanningExecutionBatch` (`retry_of_batch_id`), new `PlanningExecutionItem` (`retried_from_item_id`, `attempt_number + 1`), fresh `Workflow`/`Plan`/`PlanStep`, fresh `evaluate_step_policy()`, and new `ApprovalRequest` if `A2`.
- **PostgreSQL 16 Deletion Semantics (`DELETE FROM goals` — *Proposed, Execution Pending*):**
  1. `trg_goals_clear_pei_refs` (`BEFORE DELETE ON goals`) atomically sets `goal_id = NULL, milestone_id = NULL` (preserving `user_id NOT NULL`) before `goals` is deleted and before `goal_milestones` cascades.
  2. `fk_pei_goal_user` (`ON DELETE SET NULL (goal_id)`) and `fk_pei_milestone_goal_user` (`ON DELETE SET NULL (milestone_id)`) remain valid PG16 column-specific FKs for independent `goals`/`goal_milestones` integrity.
  3. Immediate `ck_pei_milestone_requires_goal` (`milestone_id IS NULL OR goal_id IS NOT NULL`) holds at every instant across direct SQL, ORM, bulk deletes, and `ROLLBACK`. (Canonical inventory in [PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md) §3.)

---

## 5. Adversarial Scenarios & Expected Outcomes

1. **Retry attempted on `FAILED` item whose `execution_outcome = 'EXECUTED'` (failed verification):** Rejected (`409`); `ck_pei_retry_safety` also forbids `retry_eligible = true`.
2. **Concurrent duplicate `retry()` calls on same `FAILED` + `NOT_EXECUTED` item:** `original_item FOR UPDATE` + `uq_pei_retried_from_item` + `uq_planning_exec_items_active_plan_item` allow at most 1 retry; second fails with `409 Conflict`.
3. **`retry()` after `PlanningPlan` became stale or `SUPERSEDED`:** Rejected (`409`); never silently rebases onto a newer plan.
4. **`cancel()` while `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN` exists, followed by `CONFIRMED_EXECUTED` w/ failed verification:** Batch enters `CANCELLING`, then exits to `FAILED` / `PARTIAL_SUCCESS` (never `CANCELLED`), preserving execution evidence.
5. **Bulk `DELETE FROM goals` with `planning_execution_items` referencing both `goal_id` and `milestone_id`:** Both columns become `NULL`, `user_id` remains non-null, and `COMMIT` succeeds cleanly.

---

## 6. Closed Product Decisions & Remaining Limitations

- **Closed Product Decisions (Approved Design Constraints):** (1) `Task.status` is **never** auto-completed on tool return (execution, verification, milestone evidence reconciliation, and task completion remain distinct); (2) `run()` uses bounded synchronous chunked execution (`max_items` cap + duration budget, per-item commit with zero DB locks during tool calls, explicit chunk resumption, and inter-chunk cancellation — no background workers claimed); (3) Phase 6D.3 is strictly scoped to `REGISTERED_MOCK_TOOLS` (`research.mock_search`, `workspace.mock_list`, `task.mock_create_or_update`, `artifact.mock_create`).
- **Remaining Limitation:** External-tool `CONFIRMED_NOT_EXECUTED` / `CONFIRMED_EXECUTED` evidence verification relies on future Phase 6E/7 provider lookup adapters; in Phase 6D.3, only DB-backed `ExecutionRecord` / `VerificationRecord` evidence exists for mock tools.

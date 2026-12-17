# PAIOS Phase 6D.3 — Final Database & Invariant Audit

**Status:** Design Only — Awaiting Human Approval (**Proposed DDL, Execution Pending**)  
**Scope:** Resolves the final PostgreSQL 16 goal-deletion, canonical constraint-inventory, cross-table batch terminal-state, and retry-safety review findings. Zero code, models, migrations, APIs, tests, or DB executions were performed.

---

## 1. Finding-by-Finding Resolution

| Finding | Defect Addressed | Resolution |
| --- | --- | --- |
| **Finding 1: Deterministic PG16 goal deletion** | `ON DELETE SET NULL (goal_id, milestone_id)` on `fk_pei_goal_user` was invalid PG16 syntax because `milestone_id` is not part of that FK. | Replaced with `trg_goals_clear_pei_refs` (`BEFORE DELETE ON goals`), `fk_pei_goal_user` (`ON DELETE SET NULL (goal_id)`), `fk_pei_milestone_goal_user` (`ON DELETE SET NULL (milestone_id)`), and immediate `ck_pei_milestone_requires_goal`. |
| **Finding 2: Canonical schema reconciliation** | Lingering references to removed `fk_pei_milestone_user` and earlier deferred trigger `trg_pei_milestone_goal_consistent`. | Established one canonical FK & constraint inventory in [PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md) §3 and reconciled all Phase 6D.3 documents to match it. |
| **Finding 3: Cross-table batch terminal-state invariant** | Row-level `CHECK` cannot enforce that final/terminal batches (`SUCCEEDED`, `FAILED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED`, `PARTIAL_SUCCESS`) have 0 `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN` items. | Added bidirectional `DEFERRABLE INITIALLY DEFERRED` constraint triggers (`trg_peb_terminal_no_active_items` on `planning_execution_batches` and `trg_pei_block_active_in_terminal_batch` on `planning_execution_items`) plus strict service lock ordering (`planning_input_fences` -> `planning_plans` -> `planning_execution_batches` -> `planning_execution_items ORDER BY id`). |
| **Finding 4: Retry & execution safety** | Reconfirmation of all 10 retry-safety invariants. | Reconfirmed across schema (`ck_pei_retry_safety`, `uq_pei_retried_from_item`, `trg_pei_retry_lineage_check`), `Tx4a_start`, `resolve-uncertain`, and `retry()` service checks. |

---

## 2. Exact Canonical FK & Constraint Inventory

*(Authoritative DDL in [PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md) §2–3; **Proposed — Execution Pending**.)*
- **`planning_plan_items`:** `uq_planning_items_id_plan_user` (`UNIQUE (id, plan_id, user_id)`).
- **`planning_execution_batches`:** `fk_peb_plan_user` (`ON DELETE RESTRICT`), `fk_peb_retry_batch_plan_user` (`(retry_of_batch_id, planning_plan_id, user_id) ON DELETE RESTRICT`), `uq_planning_exec_batches_id_user`, `uq_planning_exec_batches_id_plan_user`, `uq_planning_exec_batches_user_idem`, `ck_peb_status`, `trg_peb_immutable_snapshots`, `trg_peb_terminal_no_active_items`.
- **`planning_execution_items`:** `fk_pei_batch_plan_user` (`ON DELETE CASCADE`), `fk_pei_plan_item_plan_user` (`ON DELETE RESTRICT`), `fk_pei_retry_item_lineage` (`ON DELETE RESTRICT`), `fk_pei_task_user` (`ON DELETE SET NULL (task_id)`), `fk_pei_goal_user` (`ON DELETE SET NULL (goal_id)`), `fk_pei_milestone_goal_user` (`ON DELETE SET NULL (milestone_id)`), `fk_pei_workflow_user` (`ON DELETE RESTRICT`), `uq_pei_id_user`, `uq_pei_lineage_target`, `uq_pei_retried_from_item`, `uq_planning_exec_items_plan_item_attempt`, `uq_planning_exec_items_active_plan_item`, `uq_planning_exec_items_workflow`, `ck_pei_milestone_requires_goal`, `ck_pei_claimed_requires_workflow`, `ck_pei_retry_attempt_match`, `ck_pei_status`, `ck_pei_execution_outcome`, `ck_pei_verification_outcome`, `ck_pei_retry_safety`, `ck_pei_outcome_status_consistency`, `ck_pei_resolution_fields`, `trg_pei_initial_state_guard`, `trg_pei_state_tuple_guard`, `trg_pei_require_resolution_history`, `trg_pei_retry_lineage_check`, `trg_pei_block_active_in_terminal_batch` (plus `trg_goals_clear_pei_refs` on `goals`, `trg_er_serialize_with_pei` on `execution_records`, and authoritative append-only `planning_execution_resolutions` with `uq_per_supersedes`, `trg_per_immutable`, `trg_per_chain_integrity`, `trg_per_sync_with_item`).

---

## 3. Goal-Deletion Semantics & Proposed DDL *(Conceptual PG16 Analysis — Execution Pending)*

```sql
-- On goals:
CREATE TRIGGER trg_goals_clear_pei_refs BEFORE DELETE ON goals FOR EACH ROW EXECUTE FUNCTION fn_goals_clear_pei_refs();
-- On planning_execution_items:
CONSTRAINT fk_pei_goal_user FOREIGN KEY (goal_id, user_id)
    REFERENCES goals(id, user_id) ON DELETE SET NULL (goal_id),
CONSTRAINT fk_pei_milestone_goal_user FOREIGN KEY (milestone_id, goal_id, user_id)
    REFERENCES goal_milestones(id, goal_id, user_id) ON DELETE SET NULL (milestone_id),
CONSTRAINT ck_pei_milestone_requires_goal CHECK (milestone_id IS NULL OR goal_id IS NOT NULL)
```

1. **Goal deletion with both `goal_id` and `milestone_id`:** `trg_goals_clear_pei_refs` (`BEFORE DELETE ON goals`) sets `(goal_id, milestone_id) = (NULL, NULL)` atomically (preserving `user_id NOT NULL`) before `goals` is deleted and before `goal_milestones` cascades, so `ck_pei_milestone_requires_goal` holds at every instant.
2. **Goal deletion with only `goal_id`:** `fk_pei_goal_user` sets `(goal_id, milestone_id) = (NULL, NULL)`; `user_id` preserved.
3. **Milestone deletion independently:** `fk_pei_milestone_goal_user` sets `milestone_id = NULL`; `goal_id` and `user_id` preserved.
4. **Task deletion independently:** `fk_pei_task_user` sets `task_id = NULL`; `user_id` preserved.
5. **ORM, direct SQL, and bulk deletion:** All execute the same PostgreSQL RI triggers; `ck_pei_milestone_requires_goal` holds row-by-row.
6. **Transaction rollback:** Reverts all `SET NULL` updates atomically.
7. **Cross-user reference rejection:** Composite FKs including `user_id` reject cross-user references immediately.
8. **Interaction with `goal_milestones` cascade:** `goal_milestones.goal_id -> goals.id ON DELETE CASCADE` remains unchanged and never conflicts with `fk_pei_goal_user`.

*(Disclaimer: This DDL has not been executed against PostgreSQL 16 because migrations and tests are prohibited in this design-only task; execution is pending implementation approval.)*

---

## 4. Batch Terminal-State Enforcement, Concurrency & Lock Order

- **Database-Enforced Cross-Table Guards:** `trg_peb_terminal_no_active_items` (on `planning_execution_batches`) and `trg_pei_block_active_in_terminal_batch` (on `planning_execution_items`) reject any direct SQL or concurrent transaction attempting to finalize a batch while `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN` items exist, mark a batch `CANCELLED` while `VERIFIED`/`RECONCILED`/`EXECUTED` items exist, or insert/transition an item into `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN` inside an already-final batch (`SQLSTATE 23514`).
- **Service-Layer Lock Order (Deadlock-Free for Service Callers Only):**
  `planning_input_fences (user_id)` -> `planning_plans (id)` -> `planning_execution_batches (id)` -> `planning_execution_items (ordered by id ASC)`.
  *(Note: Arbitrary direct SQL updating `planning_execution_items` without locking `planning_execution_batches` first can deadlock against concurrent batch updates—resolved by PostgreSQL `40P01`; see [PHASE_6D_3_FINAL_POSTGRESQL_CONCURRENCY_REVIEW.md](PHASE_6D_3_FINAL_POSTGRESQL_CONCURRENCY_REVIEW.md) §5.)*

---

## 5. Retry-Safety Confirmation

Confirmed across all documents:
1. Retries always create a new linked batch (`retry_of_batch_id`) and new item (`retried_from_item_id`, `attempt_number + 1`).
2. Original batch counters and historical execution records remain immutable.
3. Retry requires authoritative proof of non-execution (`execution_status = 'FAILED' AND execution_outcome = 'NOT_EXECUTED' AND retry_eligible = true`, enforced by `ck_pei_retry_safety`).
4. `OUTCOME_UNCERTAIN` is never automatically retryable (`ck_pei_retry_safety`).
5. User acknowledgement alone (or generic HTTP `404`/missing receipt) cannot prove non-execution.
6. Retry validates original `PlanningPlan.status == 'APPROVED'`, non-expired, and `source_state_hash == original_batch.source_state_hash`.
7. Retry creates a fresh `Workflow`, `Plan`, `PlanStep`, and execution attempt.
8. `A2` steps require a fresh `ApprovalRequest` bound to the new attempt and payload hash.
9. Concurrent retry requests are serialized by `original_item FOR UPDATE` and blocked from competing attempts by `uq_pei_retried_from_item` + `uq_planning_exec_items_active_plan_item`.
10. Executed operations with failed verification (`execution_outcome = 'EXECUTED'`, `verification_outcome = 'FAILED'`) have `retry_eligible = false` and are never treated as safe retries.

---

## 6. Remaining Limitations & Unresolved Decisions

- **Unexecuted DDL:** All proposed Phase 6D.3 DDL and triggers await PostgreSQL 16 integration verification during Phase 6D.3 implementation.
- **Open Product Decisions (Unchanged):** (1) `Task.status` auto-completion vs. user-confirmed completion during `reconcile`; (2) synchronous vs. chunked `run()` execution cap before Phase 6E workers; (3) Phase 6D.3 scope restricted to `REGISTERED_MOCK_TOOLS`.

---

## 7. Final Document Consistency Matrix

| Document | Canonical FKs & `ck_pei_milestone_requires_goal` | Batch Triggers & `PARTIAL_SUCCESS` Final | 4-Stage Invocation & `ck_pei_retry_safety` | Design-Only Status |
| --- | :---: | :---: | :---: | :---: |
| `PHASE_6D_3_DATA_MODEL.md` | Yes | Yes | Yes | Yes |
| `PHASE_6D_3_STATE_MACHINE.md` | N/A | Yes | Yes | Yes |
| `PHASE_6D_3_API_DESIGN.md` | N/A | Yes | Yes | Yes |
| `PHASE_6D_3_SECURITY_AND_FAILURE_ANALYSIS.md` | Yes | Yes | Yes | Yes |
| `PHASE_6D_3_TEST_STRATEGY.md` | Yes | Yes | Yes | Yes |
| `PHASE_6D_3_RETRY_SAFETY_REVIEW.md` | Yes | Yes | Yes | Yes |
| `PHASE_6D_3_FINAL_CONSISTENCY_AUDIT.md` | Yes | Yes | Yes | Yes |
| `PHASE_6D_3_FINAL_DATABASE_INVARIANT_REVIEW.md` | Yes | Yes | Yes | Yes |

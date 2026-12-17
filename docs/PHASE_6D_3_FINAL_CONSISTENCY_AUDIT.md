# PAIOS Phase 6D.3 — Final Database and State-Machine Consistency Audit

**Status:** Design Only (Final Consistency Remediation — **Proposed DDL, Execution Pending**)  
**Scope:** Eliminates remaining contradictions across execution evidence, retry lineage, retry eligibility, batch terminal states, `PARTIAL_SUCCESS` semantics, and PostgreSQL 16 goal-deletion enforcement. Zero code, models, migrations, APIs, frontend components, or tests were created or modified.

---

## 1. Findings & Resolutions

1. **Finding 1 — Execution evidence must prove non-execution:**
   - Defined an explicit 4-stage invocation lifecycle: (1) Invocation Not Started (`CLAIMED`, no `ExecutionRecord`), (2) Invocation Durably Started (`Tx4a_start` commits `ExecutionRecord(status='started')` and `execution_outcome = 'UNCERTAIN'` **before** `tool_fn(args)`), (3) Invocation Completed (`succeeded`/`failed`), (4) Outcome Uncertain (`OUTCOME_UNCERTAIN`).
   - `ExecutionRecord.status == 'failed'` no longer proves non-execution; any failure after `Tx4a_start` defaults to `OUTCOME_UNCERTAIN` unless authoritative provider/DB evidence bound to `idempotency_key` proves `CONFIRMED_NOT_EXECUTED`. Generic HTTP `404`, missing receipts, and user ack alone are rejected (`422`).
2. **Finding 2 — Enforce retry lineage:**
   - Added composite FKs `fk_peb_retry_batch_plan_user` (`(retry_of_batch_id, planning_plan_id, user_id)`), `fk_pei_retry_item_lineage` (`(retried_from_item_id, planning_plan_item_id, planning_plan_id, user_id)`), `uq_pei_retried_from_item UNIQUE (retried_from_item_id)`, `ck_pei_retry_attempt_match`, and deferred `BEFORE/AFTER INSERT` trigger `trg_pei_retry_lineage_check` enforcing `attempt_number = src.attempt_number + 1`, `src.batch_id = batch.retry_of_batch_id`, and `src.retry_eligible = true`.
3. **Finding 3 — Make retry eligibility consistent:**
   - Replaced loose checks with bi-directional `ck_pei_retry_safety` (`retry_eligible = (execution_status = 'FAILED' AND execution_outcome = 'NOT_EXECUTED')`), `ck_pei_outcome_status_consistency`, and `ck_pei_resolution_fields` across all 7 columns (`execution_status`, `execution_outcome`, `verification_outcome`, `retry_eligible`, `resolution_outcome`, `resolved_at`, `resolution_evidence_json`).
4. **Finding 4 — Strengthen batch terminal-state invariants:**
   - Every terminal/final batch state (`SUCCEEDED`, `FAILED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED`, `PARTIAL_SUCCESS`) requires **0** items in `CLAIMED`, `RUNNING`, or `OUTCOME_UNCERTAIN`.
   - Direct `RUNNING -> CANCELLED` requires `0` items in `CLAIMED`, `RUNNING`, `OUTCOME_UNCERTAIN`, `VERIFIED`, `RECONCILED`, or `execution_outcome = 'EXECUTED'`; otherwise `RUNNING -> CANCELLING`. `VERIFIED` and `RECONCILED` items are preserved untouched during cancellation.
5. **Finding 5 — Resolve `PARTIAL_SUCCESS` semantics:**
   - Defined `PARTIAL_SUCCESS` as an **execution-final result** (no more items in that batch will execute; historical counters are immutable) that permits separate, idempotent evidence reconciliation (`VERIFIED -> RECONCILED`) without changing batch status. Removed `PARTIAL_SUCCESS -> CANCELLING | CANCELLED`. Retries always create a new linked batch (`retry_of_batch_id`).
6. **Finding 6 — Specify PostgreSQL 16 goal-deletion enforcement *(Proposed — Execution Pending)*:**
   - Replaced invalid multi-column `SET NULL` on `fk_pei_goal_user` with `trg_goals_clear_pei_refs` (`BEFORE DELETE ON goals`), `fk_pei_goal_user` (`ON DELETE SET NULL (goal_id)`), `fk_pei_milestone_goal_user` (`ON DELETE SET NULL (milestone_id)`), and immediate `ck_pei_milestone_requires_goal`. See canonical inventory in [PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md) §3.

---

## 2. Database-Enforced vs. Service-Enforced Invariants

| Invariant | Layer | Mechanism |
| --- | --- | --- |
| Owner isolation (`user_id`), same-plan batch/item, retry-batch/item lineage, unique retry | **PostgreSQL 16 DB** | Composite FKs, `uq_pei_retried_from_item`, `uq_planning_exec_items_plan_item_attempt`, `trg_pei_retry_lineage_check` |
| 7-column outcome/verification/retry/resolution consistency | **PostgreSQL 16 DB** | `ck_pei_retry_safety`, `ck_pei_outcome_status_consistency`, `ck_pei_resolution_fields` |
| Milestone-goal consistency across `DELETE FROM goals` cascades | **PostgreSQL 16 DB** | `trg_goals_clear_pei_refs` (`BEFORE DELETE ON goals`) + `fk_pei_goal_user` (`ON DELETE SET NULL (goal_id)`) + `fk_pei_milestone_goal_user` (`ON DELETE SET NULL (milestone_id)`) + `ck_pei_milestone_requires_goal` |
| Cross-table batch terminal-state invariant | **PostgreSQL 16 DB** | `trg_peb_terminal_no_active_items` & `trg_pei_block_active_in_terminal_batch` (`DEFERRABLE INITIALLY DEFERRED`) |
| Initial `(task_id, goal_id, milestone_id)` copy, plan freshness, `A2` approval binding, `Tx4a_start` | **Service Layer** | `_lock_input_fence()` -> `PlanningPlan FOR UPDATE` -> `Tx1`–`Tx4a_start`, `evaluate_step_policy()`, `verify_and_consume_approval()` |

---

## 3. Complete Retry Decision Table & Batch/Item Transitions

- **Retry Decision Table:** Identical to [PHASE_6D_3_STATE_MACHINE.md](PHASE_6D_3_STATE_MACHINE.md#L48-L57) (`retry_eligible = true` iff `execution_status = 'FAILED' AND execution_outcome = 'NOT_EXECUTED'`; `EXECUTED` w/ failed verification, `STILL_UNKNOWN`, `OUTCOME_UNCERTAIN`, `VERIFIED`, `RECONCILED`, and already-retried items are **never** retryable).
- **Batch & Item Transition Tables:** Identical to [PHASE_6D_3_STATE_MACHINE.md](PHASE_6D_3_STATE_MACHINE.md#L22-L35) (`PARTIAL_SUCCESS` execution-final; `CANCELLING` exits to `PARTIAL_SUCCESS | FAILED | CANCELLED` only when `0` `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN` remain).

---

## 4. Proposed PostgreSQL 16 DDL & Verification Status

All DDL (`planning_execution_batches`, `planning_execution_items`, `planning_execution_resolutions`, `trg_per_immutable`, `trg_per_chain_integrity`, `trg_per_sync_with_item`, `trg_pei_require_resolution_history`, `trg_er_serialize_with_pei`, `trg_goals_clear_pei_refs`, `trg_peb_immutable_snapshots`, `trg_pei_initial_state_guard`, `trg_pei_state_tuple_guard`, `ck_pei_milestone_requires_goal`, `ck_pei_claimed_requires_workflow`, `trg_pei_retry_lineage_check`, `trg_peb_terminal_no_active_items`, `trg_pei_block_active_in_terminal_batch`) is documented in [PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md) §2–3 and is explicitly **Proposed / Pending Execution** (not yet executed against PostgreSQL 16 due to strict Design-Only boundaries).

---

## 5. Remaining Limitations & Architectural Trade-offs

1. **External Provider Evidence Guarantees:** Mock tools rely on `ExecutionRecord` pre/post-`Tx4a_start` semantics; future Phase 6E/7 external tools must implement provider-specific `idempotency_key` verification rather than generic `404` checks.
2. **Open Product Decisions (Unchanged):** (a) Whether `reconcile` may auto-complete `Task.status` or keep it user-confirmed; (b) synchronous vs. chunked `run()` execution cap before Phase 6E workers; (c) Phase 6D.3 remaining scoped to `REGISTERED_MOCK_TOOLS`.

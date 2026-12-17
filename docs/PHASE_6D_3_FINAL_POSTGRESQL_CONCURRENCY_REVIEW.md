# PAIOS Phase 6D.3 — Final PostgreSQL 16 DDL and Concurrency Review

**Status:** Design Only — Awaiting Human Approval (**Proposed DDL, Execution Pending**)  
**Scope:** Resolves PostgreSQL 16 `ON DELETE SET NULL` column-list validity, deferred-trigger final-state validation, two-session concurrency/lock-order analysis, and remaining DB-vs-service invariant enforcement. Zero code, models, migrations, APIs, tests, or DB executions were performed.

---

## 1. Finding-by-Finding Resolution

1. **Goal-Deletion Design (`ON DELETE SET NULL`):** Removed invalid `ON DELETE SET NULL (goal_id, milestone_id)` from `fk_pei_goal_user` (`milestone_id` is not part of `(goal_id, user_id)`). Replaced with `trg_goals_clear_pei_refs` (`BEFORE DELETE ON goals`), valid `fk_pei_goal_user` (`ON DELETE SET NULL (goal_id)`), valid `fk_pei_milestone_goal_user` (`ON DELETE SET NULL (milestone_id)`), and immediate `ck_pei_milestone_requires_goal`.
2. **Deferred-Trigger Final-State Validation:** Rewrote `fn_pei_retry_lineage_check()`, `fn_peb_terminal_no_active_items()`, and `fn_pei_block_active_in_terminal_batch()` so they **re-read the current persisted row** at constraint-check time instead of trusting stale `NEW` values from earlier statements in the same transaction, and return `NULL` cleanly if the row was `DELETE`d before `COMMIT`.
3. **Honest Lock-Order & Deadlock Analysis:** Removed `FOR SHARE` from `trg_pei_block_active_in_terminal_batch`, documented the service-layer lock order (`planning_input_fences` -> `planning_plans` -> `planning_execution_batches` -> `planning_execution_items ORDER BY id`), and explicitly scoped deadlock-freedom to the **service protocol** (acknowledging that arbitrary direct SQL or ORM bulk `UPDATE planning_execution_items` without locking the parent batch first can deadlock, resolved by PostgreSQL `40P01`).
4. **Remaining Invariants Enforced in DB:** Added `trg_peb_immutable_snapshots` (`BEFORE UPDATE` on `planning_execution_batches`) and `trg_pei_state_transition_check` (`BEFORE UPDATE OF execution_status` on `planning_execution_items`) so batch counters and item state transitions cannot be bypassed even via direct SQL.

---

## 2. Exact Canonical Proposed DDL

All canonical proposed DDL (`planning_execution_batches`, `planning_execution_items`, `planning_execution_resolutions`, `trg_per_immutable`, `trg_per_chain_integrity`, `trg_per_sync_with_item`, `trg_pei_require_resolution_history`, `trg_er_serialize_with_pei`, `trg_goals_clear_pei_refs`, `trg_peb_immutable_snapshots`, `trg_pei_initial_state_guard`, `trg_pei_state_tuple_guard`, `trg_pei_retry_lineage_check`, `trg_peb_terminal_no_active_items`, `trg_pei_block_active_in_terminal_batch`) resides in [PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md) §2–3 (**Proposed — Execution Pending**).

---

## 3. Goal-Deletion Semantics *(Conceptual PG16 Analysis — Execution Pending)*

1. **Goal + Milestone referenced:** `DELETE FROM goals` fires `trg_goals_clear_pei_refs` (`BEFORE DELETE ON goals`), atomically setting `(goal_id, milestone_id) = (NULL, NULL)` (preserving `user_id NOT NULL`). `ck_pei_milestone_requires_goal` holds immediately. Subsequent `goals` delete and `goal_milestones` cascade (`ON DELETE CASCADE`) find 0 matching rows in `planning_execution_items`.
2. **Goal-only referenced (`milestone_id IS NULL`):** `trg_goals_clear_pei_refs` sets `goal_id = NULL`; `user_id` preserved.
3. **Independent milestone deletion:** `fk_pei_milestone_goal_user` (`ON DELETE SET NULL (milestone_id)`) sets `milestone_id = NULL`; `goal_id` & `user_id` preserved.
4. **Independent task deletion:** `fk_pei_task_user` (`ON DELETE SET NULL (task_id)`) sets `task_id = NULL`; `user_id` preserved.
5. **ORM, direct SQL, and bulk deletion:** All trigger `trg_goals_clear_pei_refs` `FOR EACH ROW` before cascade; `ck_pei_milestone_requires_goal` holds per row.
6. **Rollback:** Reverts `trg_goals_clear_pei_refs` updates and all cascades atomically.
7. **Concurrent goal deletion vs. item update:** `fk_pei_goal_user` acquires `FOR KEY SHARE` on `goals(id)` during item `INSERT`/`UPDATE`, serializing against `DELETE FROM goals`.

---

## 4. Deferred-Trigger Final-State Semantics

When a single transaction performs `UPDATE planning_execution_items SET execution_status = 'CLAIMED'` and then `UPDATE planning_execution_items SET execution_status = 'VERIFIED'` (or `DELETE FROM planning_execution_items`) before `COMMIT`:
- Both deferred trigger invocations run at `COMMIT`, **not** using stale `NEW.execution_status` (`'CLAIMED'`), because `fn_pei_block_active_in_terminal_batch()` queries `SELECT batch_id, execution_status, execution_outcome INTO v_item FROM planning_execution_items WHERE id = NEW.id`.
- If the row was deleted (`NOT FOUND`), it returns `NULL`. Otherwise it validates the final persisted `v_item` state (`'VERIFIED'`) against the final persisted `v_batch_status`. The same pattern applies to `fn_peb_terminal_no_active_items()` and `fn_pei_retry_lineage_check()`.

---

## 5. Lock-Order & Two-Session Concurrency Analysis (`READ COMMITTED`)

**Service-Layer Lock Order:** `planning_input_fences (user_id)` -> `planning_plans (id)` -> `planning_execution_batches (id)` -> `planning_execution_items (ORDER BY id ASC)`.

| Concurrent Scenario | Session A Lock Order | Session B Lock Order | Blocking & Outcome | Deadlock Risk? |
| --- | --- | --- | --- | --- |
| **1. Item transition vs. batch finalization** | Service: `batch FOR UPDATE` -> `item FOR UPDATE` | Service: `batch FOR UPDATE` -> `items FOR UPDATE ORDER BY id` | B blocks on `batch` until A commits; finalizer sees A's committed item state (`READ COMMITTED`). | **No** (under service protocol). Direct SQL updating `item` without locking `batch` first can deadlock (`40P01`), while triggers still block invalid state. |
| **2. Two concurrent item transitions in same batch** | `batch FOR UPDATE` -> `item_1 FOR UPDATE` | `batch FOR UPDATE` -> `item_2 FOR UPDATE` | Serialized at `batch FOR UPDATE`; zero lock-order inversion. | **No** |
| **3. Cancellation vs. in-flight item** | `cancel()`: `batch FOR UPDATE` -> `items ORDER BY id` | `Tx4` completion: `batch FOR UPDATE` -> `item FOR UPDATE` | If `cancel()` runs first, `batch` enters `CANCELLING`; when `Tx4` acquires `batch` next, it updates `item` to `VERIFIED`/`FAILED` and sees `CANCELLING` -> transitions `CANCELLING` when 0 active remain. | **No** |
| **4. Retry vs. source-item resolution** | `retry()`: `fence` -> `plan` -> `orig_batch` -> `orig_item FOR UPDATE` | `resolve-uncertain`: `fence` -> `plan` -> `orig_batch` -> `orig_item FOR UPDATE` | Serialized at `fence`/`orig_batch`; `trg_pei_retry_lineage_check` + `uq_pei_retried_from_item` block competing retries. | **No** |
| **5. Goal deletion vs. item reconciliation** | `DELETE FROM goals`: locks `goals` -> `trg_goals_clear_pei_refs` locks `items` | `reconcile`: `fence` -> `plan` -> `batch` -> `item` -> `goal_milestones` -> `goals` (`lock_goal_for_mutation`) | Opposite lock order (`goals -> items` vs `items -> goals`). | **Possible (`40P01`)** if `DELETE FROM goals` runs concurrently with `reconcile`; PostgreSQL aborts one cleanly and `ROLLBACK` preserves consistency. |

---

## 6. Invariant-to-Enforcement Mapping

| Invariant | Enforcement | Direct SQL Bypassable? |
| --- | --- | :---: |
| Batch counters & provenance immutable after creation | DB trigger `trg_peb_immutable_snapshots` (`BEFORE UPDATE`) | **No** (`23514`) |
| Retry source eligibility cannot race with retry creation | Service `orig_batch`/`orig_item FOR UPDATE` + DB `trg_pei_retry_lineage_check` | **No** (`23514`) |
| Retry lineage (user, plan, plan_item, source_batch, `attempt + 1`, no competing retry) | DB FKs `fk_peb_retry_batch_plan_user`, `fk_pei_retry_item_lineage`, `uq_pei_retried_from_item`, `trg_pei_retry_lineage_check` | **No** (`23503`/`23505`/`23514`) |
| Item state transitions follow state machine | DB trigger `trg_pei_state_tuple_guard` (`BEFORE UPDATE` on all 7 tuple fields) | **No** (`23514`) |
| Terminal batch has 0 active/uncertain items; active/uncertain cannot enter terminal batch | DB triggers `trg_peb_terminal_no_active_items` & `trg_pei_block_active_in_terminal_batch` | **No** (`23514`) |
| `OUTCOME_UNCERTAIN` cannot become retryable without proof | DB `ck_pei_retry_safety` + `ck_pei_resolution_fields` (`resolution_evidence_json NOT NULL`) + service evidence validation | Schema structure **No**; semantic proof quality is **Service-enforced** (acceptable because external provider receipts cannot be verified in SQL) |
| Retry gets fresh workflow & fresh `A2` approval | DB `uq_planning_exec_items_workflow` + service `retry()` + `ApprovalRequest.payload_hash` | Workflow uniqueness **No**; policy/approval creation is **Service-enforced** (acceptable because `execute_plan_step` re-evaluates policy + consumes approval) |

---

## 7. Candid Verdict, Unverified Claims & Remaining Blockers

- **Consistency Verdict:** **Internally Consistent (Design Only).** All contradictions across FKs, triggers, state transitions, retry lineage, cancellation, and outcome fields are resolved across the Phase 6D.3 documentation set.
- **Unverified Until Implementation-Time PG16 Tests:** None of the proposed DDL, `BEFORE DELETE ON goals` (`trg_goals_clear_pei_refs`), deferred constraint triggers, or `READ COMMITTED` concurrency races have been executed against PostgreSQL 16 yet; all remain **Proposed — Execution Pending** until Phase 6D.3 implementation.
- **Remaining Blockers / Open Decisions Before Implementation:** Human confirmation of (1) `Task.status` auto-completion vs. user-confirmed completion during `reconcile`, (2) synchronous vs. chunked `run()` execution cap, and (3) Phase 6D.3 scope remaining `REGISTERED_MOCK_TOOLS` only.

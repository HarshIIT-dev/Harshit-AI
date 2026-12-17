# PAIOS Phase 6D.3 — Final Retry-Safety & Terminal-Batch Serialization Review

**Status:** Design Only — Awaiting Human Approval (**Proposed DDL, Execution Pending**)  
**Scope:** Resolves uncertain-outcome retry bypasses, complete 7-field state-tuple protection, concurrency-safe terminal-batch serialization under PostgreSQL 16 `READ COMMITTED`, and retry-lineage lock ordering. Zero application code, models, migrations, APIs, frontend components, tests, or database changes were made.

---

## 1. Finding-by-Finding Resolution

1. **Close the Uncertain-Outcome Retry Bypass:**
   - *Gap:* `OUTCOME_UNCERTAIN -> FAILED / NOT_EXECUTED / retry_eligible = true` with `resolution_outcome = NULL` was not blocked by `fn_pei_state_transition_check()` or `ck_pei_resolution_fields`.
   - *Resolution:* `fn_pei_state_tuple_guard()` (`BEFORE UPDATE ON planning_execution_items`) strictly requires `NEW.resolution_outcome = 'CONFIRMED_NOT_EXECUTED'`, non-null `resolved_at`, and `resolution_evidence_json` containing `evidence_type` and `proof_ref` (enforced by `ck_pei_resolution_fields`) for any transition from `OUTCOME_UNCERTAIN` to `FAILED / NOT_EXECUTED / retry_eligible = true`. `STILL_UNKNOWN` keeps `OUTCOME_UNCERTAIN / UNCERTAIN / retry_eligible = false`, can be superseded later by `CONFIRMED_NOT_EXECUTED` or `CONFIRMED_EXECUTED`, and once `CONFIRMED_NOT_EXECUTED` or `CONFIRMED_EXECUTED` is set, the outcome and evidence are immutable (`SQLSTATE 23514`).
2. **Protect the Complete Item State Tuple:**
   - *Gap:* Returning early on `NEW.execution_status = OLD.execution_status` allowed same-status updates to rewrite `execution_outcome`, `retry_eligible`, or `resolution_*`.
   - *Resolution:* `trg_pei_state_tuple_guard` fires on **every** `UPDATE` on `planning_execution_items` and validates the full 7-field tuple `(execution_status, execution_outcome, verification_outcome, retry_eligible, resolution_outcome, resolution_evidence_json, resolved_at)`, plus reconciliation evidence immutability (`evidence_submitted = true`).
3. **Concurrency-Safe Terminal-Batch Enforcement (`READ COMMITTED`):**
   - *Gap:* Deferred triggers re-read rows without a shared serialization lock on the parent batch row, allowing two concurrent transactions to each see an old snapshot and commit an invalid terminal-batch/active-item pair.
   - *Resolution:* `fn_pei_block_active_in_terminal_batch()` acquires `SELECT status INTO v_batch_status FROM planning_execution_batches WHERE id = v_item.batch_id FOR SHARE` at deferred constraint-check time, serializing against the exclusive row lock held by any `UPDATE`/`INSERT` on `planning_execution_batches` until `COMMIT`.
4. **Strengthen Retry-Lineage Concurrency Guarantees:**
   - *Resolution:* `fn_pei_retry_lineage_check()` locks `planning_execution_batches` (`FOR SHARE`) then source `planning_execution_items` (`FOR SHARE`) at deferred check time, matching the global lock order (`planning_input_fences -> planning_plans -> planning_execution_batches -> planning_execution_items ORDER BY id -> workflows/approvals`).

---

## 2. Exact Canonical Proposed SQL

Canonical proposed DDL for `planning_execution_batches`, `planning_execution_items`, `ck_pei_resolution_fields`, `fn_pei_state_tuple_guard()`, `fn_pei_retry_lineage_check()`, `fn_peb_terminal_no_active_items()`, and `fn_pei_block_active_in_terminal_batch()` is defined in [PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md) §2–3 (**Proposed — Execution Pending**).

---

## 3. Complete State-Tuple Transition Table (`planning_execution_items`)

| Old `execution_status` | New `execution_status` | New `execution_outcome` | New `verification_outcome` | New `retry_eligible` | New `resolution_outcome` |
| --- | --- | --- | --- | :---: | --- |
| `PENDING_ELIGIBILITY` | `BLOCKED` \| `SKIPPED` \| `WORKFLOW_CREATED` \| `CANCELLED` | `NOT_STARTED` | `NOT_RUN` | `false` | `NULL` |
| `BLOCKED` \| `SKIPPED` | `CANCELLED` | `NOT_STARTED` | `NOT_RUN` | `false` | `NULL` |
| `WORKFLOW_CREATED` | `AWAITING_APPROVAL` \| `READY` \| `BLOCKED` \| `CANCELLED` | `NOT_STARTED` | `NOT_RUN` | `false` | `NULL` |
| `AWAITING_APPROVAL` | `READY` \| `CANCELLED` | `NOT_STARTED` | `NOT_RUN` | `false` | `NULL` |
| `AWAITING_APPROVAL` | `FAILED` | `NOT_EXECUTED` | `NOT_RUN` | `true` | `NULL` |
| `READY` | `CLAIMED` \| `BLOCKED` \| `CANCELLED` | `NOT_STARTED` | `NOT_RUN` | `false` | `NULL` |
| `CLAIMED` | `RUNNING` \| `OUTCOME_UNCERTAIN` | `UNCERTAIN` | `NOT_RUN` | `false` | `NULL` |
| `CLAIMED` | `FAILED` *(pre-`Tx4a_start` only)* | `NOT_EXECUTED` | `NOT_RUN` | `true` | `NULL` |
| `RUNNING` | `VERIFIED` | `EXECUTED` | `PASSED` | `false` | `NULL` |
| `RUNNING` | `FAILED` | `EXECUTED` | `FAILED` | `false` | `NULL` |
| `RUNNING` | `OUTCOME_UNCERTAIN` | `UNCERTAIN` | `NOT_RUN` | `false` | `NULL` |
| `OUTCOME_UNCERTAIN` | `OUTCOME_UNCERTAIN` | `UNCERTAIN` | `NOT_RUN` | `false` | `STILL_UNKNOWN` |
| `OUTCOME_UNCERTAIN` | `FAILED` | `NOT_EXECUTED` | `NOT_RUN` | `true` | `CONFIRMED_NOT_EXECUTED` |
| `OUTCOME_UNCERTAIN` | `VERIFIED` | `EXECUTED` | `PASSED` | `false` | `CONFIRMED_EXECUTED` |
| `OUTCOME_UNCERTAIN` | `FAILED` | `EXECUTED` | `FAILED` | `false` | `CONFIRMED_EXECUTED` |
| `VERIFIED` | `RECONCILED` | `EXECUTED` | `PASSED` | `false` | *(preserved)* |

*(Same-tuple updates are permitted only for non-state metadata, FK `SET NULL` cascades, or first-time `evidence_submitted` reconciliation.)*

---

## 4. Invariant-to-Enforcement & Direct-SQL Bypass Matrix

| Invariant | Enforcement Mechanism | Direct-SQL Bypassable? |
| --- | --- | :---: |
| `OUTCOME_UNCERTAIN -> FAILED/NOT_EXECUTED` requires `CONFIRMED_NOT_EXECUTED` + `resolved_at` + JSON keys | `trg_pei_state_tuple_guard` + `ck_pei_resolution_fields` | **No** (`23514`) |
| Same-status `UPDATE` cannot mutate outcome/retry/resolution | `trg_pei_state_tuple_guard` (checks all 7 tuple fields) | **No** (`23514`) |
| Resolved outcome & evidence immutable once `CONFIRMED_*` | `trg_pei_state_tuple_guard` | **No** (`23514`) |
| Evidence semantic validity (`proof_ref` matches `ExecutionRecord` or signed external guarantee) | **Service layer** (`resolve-uncertain`) | **Yes via raw SQL** (structural JSON/keys only in SQL; semantic provider verification cannot run in SQL) |
| Terminal batch has 0 active/uncertain items (concurrent & direct SQL) | `trg_peb_terminal_no_active_items` + `trg_pei_block_active_in_terminal_batch` (`batch FOR SHARE`) | **No** (`23514`) |
| Retry lineage & source eligibility protected concurrently | `fk_pei_retry_item_lineage`, `uq_pei_retried_from_item`, `trg_pei_retry_lineage_check` (`FOR SHARE`) | **No** (`23503`/`23505`/`23514`) |
| Batch counters immutable | `trg_peb_immutable_snapshots` | **No** (`23514`) |
| Retry creates fresh `PlanningPlan` check, `Workflow`, and `A2` `ApprovalRequest` | `uq_planning_exec_items_workflow` + **Service layer** (`retry()`) | Workflow uniqueness **No**; policy/approval creation is **Service-enforced** |

---

## 5. Two-Session Concurrency Schedules (`READ COMMITTED`)

- **A. Batch finalization (Tx A) vs. item becoming `RUNNING`/`OUTCOME_UNCERTAIN` (Tx B):** Tx A `UPDATE planning_execution_batches SET status='SUCCEEDED'` locks `batch` (`FOR UPDATE`). Tx B's `trg_pei_block_active_in_terminal_batch` executes `SELECT ... FROM planning_execution_batches WHERE id = v_item.batch_id FOR SHARE` at `COMMIT` and **blocks** until Tx A commits `SUCCEEDED`, then reads `SUCCEEDED` and **aborts Tx B (`23514`)**. Conversely, if Tx B commits `RUNNING` first, Tx A's `fn_peb_terminal_no_active_items` reads Tx B's committed `RUNNING` item and **aborts Tx A (`23514`)**. **Neither schedule can commit an invalid combination.**
- **B. Item completion (Tx A) vs. batch cancellation (Tx B):** Service `cancel()` locks `batch FOR UPDATE` -> `items ORDER BY id`; `Tx4` completion locks `batch FOR UPDATE` -> `item FOR UPDATE`. Serialized cleanly at `batch`; zero deadlock under service protocol.
- **C. Two concurrent item transitions in one batch:** Serialized at `batch FOR UPDATE` under service protocol.
- **D. Direct SQL updates bypassing service:** `fn_peb_terminal_no_active_items` reads `items` via plain MVCC `SELECT` (no `FOR SHARE` on `items`), so pure `UPDATE batch` vs `UPDATE item` does not deadlock in the triggers; if a direct-SQL transaction explicitly locks `item` first and then locks `batch`, PostgreSQL detects `40P01` and aborts one cleanly while preserving the invariant.
- **E. Item deletion concurrent with batch finalization:** `fn_peb_terminal_no_active_items` re-reads `items` at `COMMIT` (seeing deleted items as gone); `fn_pei_block_active_in_terminal_batch` sees `NOT FOUND` on deleted item and returns `NULL` cleanly.

---

## 6. Remaining Limitations & Unexecuted DDL Disclaimer

1. **Proposed DDL Unexecuted:** All Phase 6D.3 DDL and triggers remain **Design Only — Pending PostgreSQL 16 Execution** and have not been executed against PostgreSQL 16.
2. **Service-Enforced Semantic Proof:** SQL enforces JSON object structure (`evidence_type`, `proof_ref`) and tuple immutability, while verifying that `proof_ref` corresponds to an authentic `ExecutionRecord` or signed provider guarantee remains service-enforced.
3. **Open Product Decisions (Unchanged):** (a) `Task.status` auto-completion vs. user-confirmed completion; (b) synchronous vs. chunked `run()` cap; (c) `REGISTERED_MOCK_TOOLS`-only scope for Phase 6D.3.

# PAIOS Phase 6D.3 — Final Tx4a Dispatch Fencing and Tx4b Recovery Race Audit

**Status:** Design Only — Awaiting Human Approval  
**Mode:** Strictly Design-Only (zero application code, models, migrations, APIs, frontend components, tests, or database objects modified; no DDL executed).

---

## 1. Lease-Fenced `Tx4a_start` Specification

### 1.1 Exact Transaction Boundary & Lock Order
`Tx4a_start` runs in a dedicated short-lived session (`session_factory()`) immediately before invoking `tool_fn(args)`. Locks are acquired strictly in global partial order:
1. `planning_input_fences FOR UPDATE` (`_lock_input_fence(tx, user_id)`)
2. `planning_plans FOR UPDATE`
3. `planning_execution_batches FOR UPDATE`
4. `planning_execution_items FOR UPDATE`
5. `workflows FOR UPDATE`

### 1.2 Mandatory Fencing Predicates (All Must Hold Under Locks)
1. **Plan & Freshness:** `PlanningPlan.status = 'APPROVED'`, `now() < expires_at`, `source_state_hash = batch.source_state_hash`.
2. **Batch & Chunk Lease:**
   - `batch.status = 'RUNNING'`
   - `batch.active_chunk_token = :expected_token` (non-null)
   - `batch.chunk_owner_id = :expected_runner_id`
   - `batch.chunk_lease_expires_at > now()`
3. **Item & Workflow Consistency:**
   - `item.execution_status = 'CLAIMED'`, `item.execution_outcome = 'NOT_STARTED'`, `item.verification_outcome = 'NOT_RUN'`, `item.retry_eligible = false`
   - `item.batch_id = batch.id`, `item.planning_plan_id = batch.planning_plan_id`, `item.user_id = batch.user_id`
   - `item.workflow_id IS NOT NULL`, `workflow.id = item.workflow_id`, `workflow.user_id = item.user_id`
   - Zero conflicting `execution_records` exist for `workflow_id` (or `(plan_step_id, attempt_number)` / `idempotency_key`).

### 1.3 Atomic Outcome
- **On any check failure:** Roll back `Tx4a_start`, create **zero** `ExecutionRecord`s, leave `item` untouched, and **never** invoke `tool_fn(args)`.
- **On all checks passing:** Atomically update `item` (`CLAIMED / NOT_STARTED -> RUNNING / DISPATCHED`) and insert `ExecutionRecord(status='started')`, then `COMMIT` `Tx4a_start`. Only after `COMMIT` succeeds may `tool_fn(args)` be invoked.

### 1.4 `Tx_lease_recover` vs. `Tx4a_start` Race Analysis (`READ COMMITTED`)
Both transactions acquire `planning_execution_batches FOR UPDATE -> planning_execution_items FOR UPDATE -> workflows` in identical order (zero deadlock risk):
- **Case A (`Tx_lease_recover` locks first):**
  1. `Tx_lease_recover` sees `chunk_lease_expires_at <= now()`, `item.execution_status = 'CLAIMED'`, and `0` `ExecutionRecord`s.
  2. It transitions `CLAIMED -> FAILED / NOT_EXECUTED / retry_eligible = true`, clears all 4 lease columns to `NULL`, and commits.
  3. The stale runner's `Tx4a_start` acquires locks and under `READ COMMITTED` observes `active_chunk_token IS NULL` (`!= expected_token`) and `item.execution_status = 'FAILED'` (`!= 'CLAIMED'`). `Tx4a_start` aborts immediately without inserting an `ExecutionRecord` or invoking `tool_fn(args)`. Even if a retry batch was already created, it uses a new `item_id`/`workflow_id`, so the stale runner cannot dispatch either attempt.
- **Case B (`Tx4a_start` locks first):**
  1. `Tx4a_start` validates the active lease, `CLAIMED`, and `0` `ExecutionRecord`s, then atomically commits `RUNNING / DISPATCHED` + `ExecutionRecord(status='started')`.
  2. `Tx_lease_recover` subsequently acquires locks. If the lease has expired, it observes `item.execution_status = 'RUNNING'` and `ExecutionRecord(status='started')`. `trg_pei_state_tuple_guard` and `Tx_lease_recover` forbid `RUNNING -> FAILED / NOT_EXECUTED / retry_eligible = true`; recovery transitions `RUNNING -> OUTCOME_UNCERTAIN / UNCERTAIN / retry_eligible = false` and clears the lease.
- **Result:** Neither Case A nor Case B permits duplicate dispatch or dispatch of a retryable item by a stale runner.

---

## 2. Recovery-Safe `Tx4b_finish` Specification & Race Analysis

### 2.1 Sequence Under Analysis
1. `Tx4a_start` commits `RUNNING / DISPATCHED` + `ExecutionRecord(status='started')`.
2. `tool_fn(args)` executes with zero DB locks held.
3. Chunk lease expires (`chunk_lease_expires_at <= now()`).
4. `Tx_lease_recover` transitions `RUNNING -> OUTCOME_UNCERTAIN / UNCERTAIN` (`retry_eligible = false`, `resolution_outcome = NULL`) and clears the lease.
5. `tool_fn(args)` later returns a result; original runner attempts `Tx4b_finish`.

### 2.2 `Tx4b_finish` Protocol Under `Batch FOR UPDATE -> Item FOR UPDATE -> Workflow FOR UPDATE`
1. **Normal Path (All 6 Fencing Predicates Must Hold):** Requires `batch.status = 'RUNNING'`, `active_chunk_token = :expected_token`, `chunk_owner_id = :expected_runner_id`, `chunk_lease_expires_at > now()`, `item.execution_status = 'RUNNING'`, and matching `item.workflow_id` / `workflow.id`. Matching token and owner identity **never** override lease expiry. Only when all 6 predicates hold may `Tx4b_finish` commit `RUNNING -> VERIFIED` (`EXECUTED / PASSED / false`) or `RUNNING -> FAILED` (`EXECUTED / FAILED / false`) with `ExecutionRecord` and `VerificationRecord`.
2. **Late / Expired-Lease Default (`Tx4b_finish` exits without overwriting):** If ANY predicate fails—including `chunk_lease_expires_at <= now()`, `active_chunk_token != :expected_token`, or `item.execution_status != 'RUNNING'`—`Tx4b_finish` **must not** use the ordinary completion path. It exits without overwriting the current item state (allowing `Tx_lease_recover` to establish `OUTCOME_UNCERTAIN`), and the runner exits its chunk loop immediately.
3. **Later Atomic Evidence-Backed Resolution (`Tx_resolve_late_executed`):**
   - **Never overwrites `CONFIRMED_*`:** If `item.resolution_outcome IN ('CONFIRMED_NOT_EXECUTED', 'CONFIRMED_EXECUTED')`, `trg_pei_state_tuple_guard` and `trg_per_chain_integrity` forbid mutation.
   - **Single Atomic Transaction for `CONFIRMED_EXECUTED`:** If `item.execution_status = 'OUTCOME_UNCERTAIN'` and `item.resolution_outcome IS NULL OR item.resolution_outcome = 'STILL_UNKNOWN'`, settling a late result as `CONFIRMED_EXECUTED` runs in **one** transaction (`Batch FOR UPDATE -> Item FOR UPDATE -> Workflow FOR UPDATE`) that atomically persists: (a) `ExecutionRecord` completion fields, (b) `VerificationRecord` (where applicable), (c) the append-only `planning_execution_resolutions` entry (`CONFIRMED_EXECUTED`, `evidence_type`, `proof_ref`, `supersedes_resolution_id`), and (d) the materialized `planning_execution_items` state (`VERIFIED` or `FAILED / EXECUTED / FAILED`, `retry_eligible = false`), keeping `trg_per_chain_integrity`, `trg_per_sync_with_item`, and `trg_pei_require_resolution_history` satisfied. Any failure rolls back cleanly.
   - **Insufficient Evidence:** Preserves `OUTCOME_UNCERTAIN / STILL_UNKNOWN` and `retry_eligible = false`.
   - **Batch Cancellation Finalization:** If `batch.status = 'CANCELLING'` and `0` `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN` remain after resolution, `CANCELLING` finalizes to `PARTIAL_SUCCESS` or `FAILED`.

*(Note: `REGISTERED_MOCK_TOOLS` are deterministic in-process tools whose DB-backed `ExecutionRecord`/`VerificationRecord` are authoritative inside PAIOS; future external tools in Phase 6E/7 require provider-side idempotency-key receipts and carry no external exactly-once guarantee.)*

---

## 3. Crash-Point Matrix

| Crash / Race Point | DB State Before Recovery | Recovery / Concurrent Behavior | Retryable? |
| --- | --- | --- | :---: |
| Crash before `Tx4a_start` or before `Tx4a_start` commit | `CLAIMED / NOT_STARTED`, `0` `ExecutionRecord`s | `Tx_lease_recover` transitions `CLAIMED -> FAILED / NOT_EXECUTED`; stale `Tx4a_start` aborts | **Yes** |
| Crash after `Tx4a_start` commits (before/during `tool_fn`, or before `Tx4b_finish` commit) | `RUNNING / DISPATCHED`, `ExecutionRecord(status='started')` | `Tx_lease_recover` transitions `RUNNING -> OUTCOME_UNCERTAIN / UNCERTAIN` | **No** |
| Lease expires while `tool_fn` runs; `Tx4b_finish` arrives (before or after `Tx_lease_recover`) | `RUNNING` (if pre-recovery) or `OUTCOME_UNCERTAIN` | `Tx4b_finish` sees `chunk_lease_expires_at <= now()` / non-`RUNNING`, exits without overwriting; `Tx_lease_recover` establishes `OUTCOME_UNCERTAIN`; later atomic `Tx_resolve_late_executed` settles via `planning_execution_resolutions` | **No** |
| Lease expires + human resolves `CONFIRMED_*`; `Tx4b_finish` arrives later | `FAILED (CONFIRMED_NOT_EXECUTED)` or `VERIFIED/FAILED (CONFIRMED_EXECUTED)` | `Tx4b_finish` blocked from mutating `planning_execution_items` / `planning_execution_resolutions`; exits fenced | **No** |

---

## 4. Required Future Implementation Tests

1. `Tx4a_start` vs `Tx_lease_recover` (`threading.Barrier(2)`): Case A (recovery first -> stale `Tx4a_start` aborts, `0` `ExecutionRecord`s, `tool_fn` not called) and Case B (`Tx4a_start` first -> recovery marks `OUTCOME_UNCERTAIN`, not `FAILED/NOT_EXECUTED`).
2. `Tx4b_finish` vs `Tx_lease_recover`: expired lease (even with matching token/owner) aborts ordinary `Tx4b_finish` without overwriting item state; `Tx_lease_recover` establishes `OUTCOME_UNCERTAIN`; later atomic `CONFIRMED_EXECUTED` resolution persists `ExecutionRecord` + `VerificationRecord` + `planning_execution_resolutions` + `planning_execution_items` together; insufficient evidence preserves `OUTCOME_UNCERTAIN / STILL_UNKNOWN` (`retry_eligible = false`); pre-existing `CONFIRMED_*` resolution is never overwritten.
3. Stale runner exit: after `Tx4b_finish` observes `active_chunk_token != expected_token`, runner does not claim the next `READY` item.

---

## 5. Requirement-by-Requirement PASS/FAIL

| # | Requirement | Verdict | Evidence |
| --- | --- | :---: | --- |
| 1 | Make `Tx4a_start` lease-fenced & analyze Case A / Case B under `READ COMMITTED` | **PASS** | `PHASE_6D_3_ARCHITECTURE.md` §2.4, `PHASE_6D_3_STATE_MACHINE.md` §3.2, §1 above |
| 2 | Make `Tx4b_finish` safe against lease recovery & resolution history | **PASS** | `PHASE_6D_3_ARCHITECTURE.md` §2.4, `PHASE_6D_3_STATE_MACHINE.md` §3.3, §2 above |
| 3 | Distinguish trustworthy mock-tool evidence from future external tools | **PASS** | §2.2 & `PHASE_6D_3_SECURITY_AND_FAILURE_ANALYSIS.md` §1 |
| 4 | Strictly design-only; status **Design Only — Awaiting Human Approval** | **PASS** | Zero code/migration/DB changes; docs-only |

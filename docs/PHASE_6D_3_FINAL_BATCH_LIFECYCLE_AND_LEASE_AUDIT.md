# PAIOS Phase 6D.3 — Final Batch Lifecycle and Chunk-Lease Audit

**Status:** Design Only — Awaiting Human Approval  
**Mode:** Strictly Design-Only (zero application code, models, migrations, APIs, frontend components, tests, or database objects modified; no DDL executed).

---

## 1. Resolution of `PARTIAL_SUCCESS` Lifecycle Semantics

### 1.1 Contradiction Removed
- Earlier remediation text in [PHASE_6D_3_DESIGN_REMEDIATION_REPORT.md](PHASE_6D_3_DESIGN_REMEDIATION_REPORT.md) described `PARTIAL_SUCCESS` as non-terminal while [PHASE_6D_3_STATE_MACHINE.md](PHASE_6D_3_STATE_MACHINE.md) and the cancellation protocol used `CANCELLING -> PARTIAL_SUCCESS` as a finalization outcome.
- **Adopted Decision:** **`PARTIAL_SUCCESS` is terminal for its execution batch.**
  - A batch in `PARTIAL_SUCCESS` cannot return to `RUNNING`, cannot resume, and cannot claim further items (`POST .../run` and `POST .../cancel` return `409 Conflict`).
  - `ck_peb_terminal_no_lease` guarantees `active_chunk_token IS NULL` on `PARTIAL_SUCCESS` and all other terminal batch states.
  - Any retry or continuation must create a **new** batch (`retry_of_batch_id`) with explicit lineage and fresh planning, policy, freshness, and `A2` approval checks.
  - Idempotent evidence reconciliation (`VERIFIED -> RECONCILED`) remains permitted on items inside `PARTIAL_SUCCESS` and `SUCCEEDED` batches without changing batch status.

### 1.2 Explicit Distinction of Batch Final/Transitional States
- **`PARTIAL_SUCCESS` (Terminal):** Some work completed (`VERIFIED`/`RECONCILED`) and some work was unsuccessful, skipped, or cancelled.
- **`FAILED` (Terminal):** Zero successfully completed work and at least one unsuccessful/failed outcome.
- **`CANCELLED` (Terminal):** Cancelled without any executed work (`0` `VERIFIED`/`RECONCILED`/`EXECUTED` items).
- **`CANCELLING` (Non-Terminal):** Transitional state while already-claimed, dispatched, or uncertain work is still being settled; cannot exit until `0` `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN` items remain.

### 1.3 Final Batch State-Transition Table

| Current Status | Allowed Target Statuses | Trigger / Guard | Terminal? |
| --- | --- | --- | :---: |
| `PREPARED` | `AWAITING_AUTHORIZATION`, `AUTHORIZED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` | `AUTHORIZED` directly if all eligible items are `A0`/`A1`; `CANCELLED` only if `0` `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN`/`VERIFIED`/`RECONCILED` | **No** |
| `AWAITING_AUTHORIZATION` | `AUTHORIZED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` | All required `A2` `ApprovalRequest`s `APPROVED` | **No** |
| `AUTHORIZED` | `RUNNING`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` | Explicit `run()` after `_lock_input_fence()` + freshness revalidation + chunk-lease acquisition | **No** |
| `RUNNING` | `RUNNING` (inter-chunk), `SUCCEEDED`, `PARTIAL_SUCCESS`, `FAILED`, `CANCELLING`, `CANCELLED` | Bounded synchronous chunks governed by fenced chunk lease; stays `RUNNING` between chunks with lease cleared; `CANCELLED` directly only if `0` `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN`/`VERIFIED`/`RECONCILED`/`EXECUTED`; otherwise `RUNNING -> CANCELLING` | **No** |
| `CANCELLING` | `CANCELLED`, `PARTIAL_SUCCESS`, `FAILED` | Stops new claims, cancels unstarted items, revokes unconsumed approvals; exits only once `0` `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN` remain | **No** |
| `PARTIAL_SUCCESS` | *(none)* | Terminal batch with >=1 `VERIFIED`/`RECONCILED` and >=1 unsuccessful/skipped/cancelled item; permits `VERIFIED -> RECONCILED` | **Yes** |
| `SUCCEEDED` | *(none)* | Terminal batch with all eligible work `VERIFIED`/`RECONCILED`; permits `VERIFIED -> RECONCILED` | **Yes** |
| `FAILED` | *(none)* | Terminal batch with `0` `VERIFIED`/`RECONCILED` and >=1 unsuccessful/failed outcome | **Yes** |
| `CANCELLED` | *(none)* | Terminal batch cancelled with `0` executed/verified/uncertain work | **Yes** |
| `SUPERSEDED_BLOCKED` | *(none)* | Terminal batch blocked by plan supersession/staleness before completion | **Yes** |
| `EXPIRED` | *(none)* | Terminal batch whose authorization/approval expired | **Yes** |

---

## 2. Crash-Safe Chunk-Lease Lifecycle & Recovery Protocol

*(Note: A chunk lease coordinates runner ownership and crash recovery only; it does **not** solve or guarantee external exactly-once execution.)*

### 2.1 Lease Identity & Ownership (`planning_execution_batches`)
```sql
    active_chunk_token UUID NULL,
    chunk_owner_id VARCHAR(128) NULL,
    chunk_lease_acquired_at TIMESTAMPTZ NULL,
    chunk_lease_expires_at TIMESTAMPTZ NULL,
    CONSTRAINT ck_peb_chunk_lease_consistency CHECK (
        (active_chunk_token IS NULL AND chunk_owner_id IS NULL
         AND chunk_lease_acquired_at IS NULL AND chunk_lease_expires_at IS NULL)
        OR (active_chunk_token IS NOT NULL AND chunk_owner_id IS NOT NULL
            AND chunk_lease_acquired_at IS NOT NULL AND chunk_lease_expires_at IS NOT NULL
            AND chunk_lease_expires_at > chunk_lease_acquired_at)
    ),
    CONSTRAINT ck_peb_terminal_no_lease CHECK (
        status NOT IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'SUPERSEDED_BLOCKED', 'EXPIRED', 'PARTIAL_SUCCESS')
        OR active_chunk_token IS NULL
    )
```
- `active_chunk_token`: unique `UUID` fencing token per chunk invocation.
- `chunk_owner_id`: runner/request ownership identifier (`<process_or_instance>:<request_id>`).
- `chunk_lease_acquired_at`: server `now()` at acquisition.
- `chunk_lease_expires_at`: `now() + interval '60 seconds'` (bounded TTL, renewed per item under `Batch FOR UPDATE`).

### 2.2 Acquisition, Fenced Verification & Renewal
1. **Initial Acquisition (`Tx_chunk_start` / first `Tx3`):**
   - Lock order: `planning_input_fences FOR UPDATE` -> `planning_plans FOR UPDATE` -> `planning_execution_batches FOR UPDATE`.
   - Preconditions: `batch.status IN ('AUTHORIZED', 'RUNNING')` and `batch.active_chunk_token IS NULL`. If `active_chunk_token IS NOT NULL`, reject `409 Conflict` (another active chunk holds the lease, or an expired lease awaits `Tx_lease_recover`).
   - Sets `(active_chunk_token = :new_token, chunk_owner_id = :runner_id, chunk_lease_acquired_at = now(), chunk_lease_expires_at = now() + interval '60 seconds')` and `status = 'RUNNING'` (if `'AUTHORIZED'`).
2. **Fenced Check & Renewal Before Each Subsequent Item (`Tx3`):**
   - Lock order: `planning_input_fences FOR UPDATE` -> `planning_plans FOR UPDATE` -> `planning_execution_batches FOR UPDATE` -> `planning_execution_items FOR UPDATE`.
   - Conditional check under `Batch FOR UPDATE`: `status = 'RUNNING' AND active_chunk_token = :expected_token AND chunk_owner_id = :runner_id AND chunk_lease_expires_at > now()`.
   - If the lease is `NULL`, expired, or replaced, the runner is **fenced out** and aborts without claiming any item. Otherwise `Tx3` renews `chunk_lease_expires_at = now() + interval '60 seconds'` and transitions `READY -> CLAIMED`.
3. **Normal Chunk Finalization (`Tx_chunk_end`):**
   - Lock order: `planning_execution_batches FOR UPDATE` -> `planning_execution_items FOR SHARE`.
   - Verifies `active_chunk_token = :expected_token AND chunk_owner_id = :runner_id`, clears all 4 lease columns to `NULL`, and finalizes `batch.status` if no `READY`/`CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN` items remain (or keeps `RUNNING` with `has_more_items = true` if `READY` items remain).

### 2.3 Atomic Crash-Safe Lease Recovery (`Tx_lease_recover`)
- **Lock Order:** `planning_execution_batches FOR UPDATE` -> `planning_execution_items FOR UPDATE` (ordered by `id`) -> `workflows FOR SHARE` (where `workflow_id IS NOT NULL`).
- **Expired Lease Identification:** Under `Batch FOR UPDATE`, verifies `active_chunk_token IS NOT NULL AND chunk_lease_expires_at <= now()`.
- **Item Inspection & Reconciliation:**
  - `CLAIMED / NOT_STARTED`: Checks `execution_records` for `workflow_id`. Because `trg_er_serialize_with_pei` forbids an `ExecutionRecord` while `CLAIMED`, `0` `ExecutionRecord`s proves `Tx4a_start` never committed -> transitions `CLAIMED -> FAILED / NOT_EXECUTED / retry_eligible = true`.
  - `RUNNING / DISPATCHED`: `Tx4a_start` durably committed `ExecutionRecord(status='started')` -> transitions `RUNNING -> OUTCOME_UNCERTAIN / UNCERTAIN / retry_eligible = false`.
  - `OUTCOME_UNCERTAIN`: Preserved untouched (`retry_eligible = false`).
- **Crash After All Item Work Finishes Before `Tx_chunk_end` Commits:** `Tx_lease_recover` sees `0` `CLAIMED`/`RUNNING` items, clears all 4 lease columns to `NULL`, and finalizes `batch.status` to terminal `SUCCEEDED`, `PARTIAL_SUCCESS`, `FAILED`, or `CANCELLED` if `0` `READY`/`OUTCOME_UNCERTAIN` items remain (or keeps `RUNNING` if `READY` items remain for a new chunk).
- **Atomic Lease Clearing:** All 4 lease columns are cleared to `NULL` in the same `Tx_lease_recover` commit **only after** all `CLAIMED`/`RUNNING` items have been reconciled.

### 2.4 Dispatch Safety Guarantees
- **Lease expiry never authorizes retry by itself.**
- `CLAIMED` becomes retryable **only** when `0` `ExecutionRecord`s exist (`trg_pei_state_tuple_guard` + `trg_er_serialize_with_pei`).
- `RUNNING / DISPATCHED` **always** transitions to `OUTCOME_UNCERTAIN / UNCERTAIN` (`retry_eligible = false`) on recovery.
- `OUTCOME_UNCERTAIN` remains non-retryable until evidence-backed `resolve-uncertain`.
- A stale runner cannot overwrite recovery decisions or claim work because `Tx3`, `Tx4a_start`, `Tx4b_finish`, and `Tx_chunk_end` all require `active_chunk_token = :expected_token AND chunk_owner_id = :runner_id AND chunk_lease_expires_at > now()` under `Batch FOR UPDATE` (matching token/owner never overrides lease expiry; see [PHASE_6D_3_FINAL_TX4_DISPATCH_AND_RECOVERY_AUDIT.md](PHASE_6D_3_FINAL_TX4_DISPATCH_AND_RECOVERY_AUDIT.md) and [PHASE_6D_3_FINAL_TX4B_LEASE_EXPIRY_CLOSURE.md](PHASE_6D_3_FINAL_TX4B_LEASE_EXPIRY_CLOSURE.md)).

---

## 3. Concurrency Scenarios Under PostgreSQL `READ COMMITTED`

| Scenario | Locking & Conditional-Update Behavior (`READ COMMITTED`) | Expected Outcome |
| --- | --- | --- |
| **Runner renewal (`Tx3`) vs. Recovery (`Tx_lease_recover`)** | Both acquire `Batch FOR UPDATE`. | Whichever acquires `Batch FOR UPDATE` first wins. If `Tx_lease_recover` wins and clears the lease, `Tx3` re-reads `active_chunk_token IS NULL != expected_token` and aborts (`409`). If `Tx3` wins while `chunk_lease_expires_at > now()`, it renews `chunk_lease_expires_at` and claims the item; `Tx_lease_recover` then sees `chunk_lease_expires_at > now()` and exits as a no-op. |
| **Two recovery workers racing** | Both acquire `Batch FOR UPDATE`. | Worker 1 reconciles `CLAIMED`/`RUNNING` items, clears the lease, and commits. Worker 2 re-reads `active_chunk_token IS NULL` and exits cleanly as an idempotent no-op. |
| **Cancellation (`Tx_cancel`) vs. Lease Recovery (`Tx_lease_recover`)** | Both lock `Batch FOR UPDATE -> Items FOR UPDATE (ordered by id)`. | Identical lock order prevents deadlocks. `Tx_cancel` cancels `READY` items and sets `CANCELLING` if `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN` exist; `Tx_lease_recover` reconciles `CLAIMED`/`RUNNING`, clears the lease, and finalizes `CANCELLING` if `0` `OUTCOME_UNCERTAIN` remain. |
| **Stale runner attempting new claim after recovery** | Stale runner holds `token_1`; recovery cleared `active_chunk_token` (or new runner holds `token_2`). | Stale runner's `Tx3` locks `Batch FOR UPDATE`, sees `active_chunk_token IS DISTINCT FROM token_1`, and aborts immediately without claiming any item. |

---

## 4. Requirement-by-Requirement PASS/FAIL

| # | Requirement | Verdict | Evidence |
| --- | --- | :---: | --- |
| 1 | Resolve `PARTIAL_SUCCESS` as terminal & remove contradictions | **PASS** | Aligned `PHASE_6D_3_DESIGN_REMEDIATION_REPORT.md`, `PHASE_6D_3_STATE_MACHINE.md`, `PHASE_6D_3_API_DESIGN.md`, `PHASE_6D_3_DATA_MODEL.md` (`ck_peb_terminal_no_lease`) |
| 2 | Specify complete crash-safe chunk-lease identity, acquisition, renewal, fencing & recovery | **PASS** | 4-column lease + `ck_peb_chunk_lease_consistency` + `Tx3`/`Tx_chunk_end`/`Tx_lease_recover` (§2) |
| 3 | Prove lease expiry never makes dispatched/uncertain work retryable | **PASS** | `RUNNING -> OUTCOME_UNCERTAIN (retry_eligible=false)`; `CLAIMED` retryable only if `0` `ExecutionRecord`s (§2.4) |
| 4 | Analyze `READ COMMITTED` concurrency races (renewal vs recovery, dual recovery, cancel vs recovery, stale runner) | **PASS** | `Batch FOR UPDATE -> Items FOR UPDATE` serialization & token fencing (§3) |
| 5 | Strictly design-only; status **Design Only — Awaiting Human Approval** | **PASS** | Zero code/migration/DB changes; `git status --short` docs-only |

---

## 5. Remaining Limitations

- **External Exactly-Once Execution:** The chunk lease coordinates runner ownership and crash recovery only; it cannot determine whether an external side effect occurred after `Tx4a_start` committed.
- **External Provider Evidence Lookup:** Resolving `OUTCOME_UNCERTAIN` for future external tools depends on Phase 6E/7 provider lookup adapters; Phase 6D.3 uses DB-backed `ExecutionRecord`/`VerificationRecord` evidence for `REGISTERED_MOCK_TOOLS`.

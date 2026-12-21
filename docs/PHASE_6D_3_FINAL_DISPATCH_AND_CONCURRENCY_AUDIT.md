# PAIOS Phase 6D.3 — Final Dispatch-Boundary and Concurrency Audit

**Status:** Design Only — Awaiting Human Approval  
**Mode:** Strictly Design-Only (zero Python, models, migrations, APIs, frontend, tests, or database changes; no DDL executed).

---

## 1. Corrected Complete SQL (`PHASE_6D_3_DATA_MODEL.md`)

### 1.1 `planning_execution_batches` Chunk-Concurrency Lease Column
Added `active_chunk_token UUID NULL` to `planning_execution_batches` so concurrent `POST .../run` requests cannot overlap chunks on the same `RUNNING` batch.
### 1.1 `planning_execution_batches` Chunk-Concurrency Lease Columns
Added `active_chunk_token UUID NULL`, `chunk_owner_id VARCHAR(128) NULL`, `chunk_lease_acquired_at TIMESTAMPTZ NULL`, and `chunk_lease_expires_at TIMESTAMPTZ NULL` (with `ck_peb_chunk_lease_consistency` and `ck_peb_terminal_no_lease`) to `planning_execution_batches` so concurrent `POST .../run` requests cannot overlap chunks and crashed leases recover deterministically. (See [PHASE_6D_3_FINAL_BATCH_LIFECYCLE_AND_LEASE_AUDIT.md](PHASE_6D_3_FINAL_BATCH_LIFECYCLE_AND_LEASE_AUDIT.md) for the full lease protocol.)

### 1.2 Corrected `fn_pei_initial_state_guard()` (Null-Safe `IS DISTINCT FROM`)
```sql
CREATE OR REPLACE FUNCTION fn_pei_initial_state_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public
AS $$
BEGIN
    IF NEW.execution_status IS NULL
       OR NEW.execution_status NOT IN ('PENDING_ELIGIBILITY', 'BLOCKED', 'SKIPPED')
       OR NEW.execution_outcome IS DISTINCT FROM 'NOT_STARTED'
       OR NEW.verification_outcome IS DISTINCT FROM 'NOT_RUN'
       OR NEW.retry_eligible IS DISTINCT FROM false
       OR NEW.resolution_outcome IS NOT NULL
       OR NEW.resolution_evidence_json IS NOT NULL
       OR NEW.resolved_at IS NOT NULL
       OR NEW.evidence_submitted IS DISTINCT FROM false
       OR NEW.evidence_reference IS NOT NULL
       OR NEW.progress_reconciled_at IS NOT NULL
    THEN
        RAISE EXCEPTION 'Illegal initial state tuple on INSERT into planning_execution_items (%).', NEW.execution_status
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_pei_initial_state_guard
BEFORE INSERT ON planning_execution_items
FOR EACH ROW
EXECUTE FUNCTION fn_pei_initial_state_guard();
```

### 1.3 Corrected `fn_pei_state_tuple_guard()` (Removed `CLAIMED -> OUTCOME_UNCERTAIN` & Native `JSONB`)
```sql
CREATE OR REPLACE FUNCTION fn_pei_state_tuple_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public
AS $$
DECLARE
    v_tuple_unchanged BOOLEAN;
BEGIN
    -- 1. Enforce immutable retry lineage, identity, and write-once workflow_id
    IF NEW.id != OLD.id
       OR NEW.user_id != OLD.user_id
       OR NEW.batch_id != OLD.batch_id
       OR NEW.planning_plan_id != OLD.planning_plan_id
       OR NEW.planning_plan_item_id != OLD.planning_plan_item_id
       OR NEW.retried_from_item_id IS DISTINCT FROM OLD.retried_from_item_id
       OR NEW.attempt_number != OLD.attempt_number
       OR NEW.idempotency_key != OLD.idempotency_key
       OR (OLD.workflow_id IS NOT NULL AND NEW.workflow_id IS DISTINCT FROM OLD.workflow_id)
    THEN
        RAISE EXCEPTION 'Historical lineage/workflow identity fields on planning_execution_items (%) are immutable.', OLD.id
            USING ERRCODE = '23514';
    END IF;

    -- 2. Prevent reverting or mutating reconciliation evidence once submitted
    IF OLD.evidence_submitted = true AND (
        NEW.evidence_submitted = false
        OR NEW.evidence_reference IS DISTINCT FROM OLD.evidence_reference
        OR NEW.progress_reconciled_at IS DISTINCT FROM OLD.progress_reconciled_at
    ) THEN
        RAISE EXCEPTION 'Reconciled evidence fields on item (%) are immutable.', OLD.id
            USING ERRCODE = '23514';
    END IF;

    v_tuple_unchanged := (
        NEW.execution_status = OLD.execution_status
        AND NEW.execution_outcome = OLD.execution_outcome
        AND NEW.verification_outcome = OLD.verification_outcome
        AND NEW.retry_eligible = OLD.retry_eligible
        AND NEW.resolution_outcome IS NOT DISTINCT FROM OLD.resolution_outcome
        AND NEW.resolution_evidence_json IS NOT DISTINCT FROM OLD.resolution_evidence_json
        AND NEW.resolved_at IS NOT DISTINCT FROM OLD.resolved_at
    );

    IF v_tuple_unchanged THEN
        RETURN NEW;
    END IF;

    -- Once resolved as CONFIRMED_NOT_EXECUTED or CONFIRMED_EXECUTED, resolution & outcome fields are immutable
    IF OLD.resolution_outcome IN ('CONFIRMED_NOT_EXECUTED', 'CONFIRMED_EXECUTED') THEN
        IF NOT (
            OLD.execution_status = 'VERIFIED' AND NEW.execution_status = 'RECONCILED'
            AND NEW.execution_outcome IS NOT DISTINCT FROM OLD.execution_outcome
            AND NEW.verification_outcome IS NOT DISTINCT FROM OLD.verification_outcome
            AND NEW.retry_eligible IS NOT DISTINCT FROM OLD.retry_eligible
            AND NEW.resolution_outcome IS NOT DISTINCT FROM OLD.resolution_outcome
            AND NEW.resolution_evidence_json IS NOT DISTINCT FROM OLD.resolution_evidence_json
            AND NEW.resolved_at IS NOT DISTINCT FROM OLD.resolved_at
        ) THEN
            RAISE EXCEPTION 'Resolved outcome/evidence on item (%) is immutable.', OLD.id
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;

    IF (OLD.execution_status = 'CLAIMED' AND NEW.execution_status = 'FAILED') THEN
        IF OLD.workflow_id IS NOT NULL THEN
            PERFORM 1 FROM workflows WHERE id = OLD.workflow_id FOR SHARE;
            IF EXISTS (SELECT 1 FROM execution_records WHERE workflow_id = OLD.workflow_id) THEN
                RAISE EXCEPTION 'CLAIMED item (%) cannot transition to FAILED/NOT_EXECUTED: ExecutionRecord exists for workflow (%).',
                    OLD.id, OLD.workflow_id USING ERRCODE = '23514';
            END IF;
        END IF;
    END IF;

    -- Legal state-tuple transitions (CLAIMED -> OUTCOME_UNCERTAIN removed)
    IF (OLD.execution_status = 'PENDING_ELIGIBILITY' AND NEW.execution_status IN ('BLOCKED', 'SKIPPED', 'WORKFLOW_CREATED', 'CANCELLED') AND NEW.resolution_outcome IS NULL)
       OR (OLD.execution_status IN ('BLOCKED', 'SKIPPED') AND NEW.execution_status = 'CANCELLED' AND NEW.resolution_outcome IS NULL)
       OR (OLD.execution_status = 'WORKFLOW_CREATED' AND NEW.execution_status IN ('AWAITING_APPROVAL', 'READY', 'BLOCKED', 'CANCELLED') AND NEW.resolution_outcome IS NULL)
       OR (OLD.execution_status = 'AWAITING_APPROVAL' AND NEW.execution_status IN ('READY', 'CANCELLED', 'FAILED') AND NEW.resolution_outcome IS NULL)
       OR (OLD.execution_status = 'READY' AND NEW.execution_status IN ('CLAIMED', 'BLOCKED', 'CANCELLED') AND NEW.resolution_outcome IS NULL)
       OR (OLD.execution_status = 'CLAIMED' AND NEW.execution_status = 'RUNNING' AND NEW.execution_outcome = 'DISPATCHED' AND NEW.resolution_outcome IS NULL)
       OR (OLD.execution_status = 'CLAIMED' AND NEW.execution_status = 'FAILED' AND NEW.execution_outcome = 'NOT_EXECUTED' AND NEW.retry_eligible = true AND NEW.resolution_outcome IS NULL)
       OR (OLD.execution_status = 'RUNNING' AND NEW.execution_status IN ('VERIFIED', 'FAILED', 'OUTCOME_UNCERTAIN') AND NEW.resolution_outcome IS NULL)
       OR (OLD.execution_status = 'VERIFIED' AND NEW.execution_status = 'RECONCILED' AND NEW.resolution_outcome IS NOT DISTINCT FROM OLD.resolution_outcome)
       -- OUTCOME_UNCERTAIN: STILL_UNKNOWN (same-status inspection) or CONFIRMED_NOT_EXECUTED / CONFIRMED_EXECUTED (never NULL resolution)
       OR (OLD.execution_status = 'OUTCOME_UNCERTAIN' AND NEW.execution_status = 'OUTCOME_UNCERTAIN' AND NEW.resolution_outcome = 'STILL_UNKNOWN')
       OR (OLD.execution_status = 'OUTCOME_UNCERTAIN' AND NEW.execution_status = 'FAILED' AND NEW.execution_outcome = 'NOT_EXECUTED' AND NEW.retry_eligible = true AND NEW.resolution_outcome = 'CONFIRMED_NOT_EXECUTED')
       OR (OLD.execution_status = 'OUTCOME_UNCERTAIN' AND NEW.execution_status = 'VERIFIED' AND NEW.execution_outcome = 'EXECUTED' AND NEW.verification_outcome = 'PASSED' AND NEW.retry_eligible = false AND NEW.resolution_outcome = 'CONFIRMED_EXECUTED')
       OR (OLD.execution_status = 'OUTCOME_UNCERTAIN' AND NEW.execution_status = 'FAILED' AND NEW.execution_outcome = 'EXECUTED' AND NEW.verification_outcome = 'FAILED' AND NEW.retry_eligible = false AND NEW.resolution_outcome = 'CONFIRMED_EXECUTED')
    THEN
        RETURN NEW;
    END IF;

    RAISE EXCEPTION 'Illegal planning_execution_items state-tuple transition from (% / % / %) to (% / % / % / res=%).',
        OLD.execution_status, OLD.execution_outcome, OLD.retry_eligible,
        NEW.execution_status, NEW.execution_outcome, NEW.retry_eligible, NEW.resolution_outcome
        USING ERRCODE = '23514';
END;
$$;

CREATE TRIGGER trg_pei_state_tuple_guard
BEFORE UPDATE ON planning_execution_items
FOR EACH ROW
EXECUTE FUNCTION fn_pei_state_tuple_guard();
```

*Semantic Note:* Using native `JSONB` `IS NOT DISTINCT FROM` in both `v_tuple_unchanged` and the immutable confirmed-resolution branch matches `fn_per_sync_with_item` and `fn_pei_require_resolution_history`, avoiding formatting/whitespace sensitivity of `::text`.

---

## 2. Crash-Point Recovery Matrix

| # | Crash Point | Durable DB State at Recovery | Recovery Transition | Retryable? | Notes |
| :---: | --- | --- | --- | :---: | --- |
| 1 | **Before `Tx4a_start` begins** | `CLAIMED / NOT_STARTED / NOT_RUN / retry_eligible=false`, `0` `ExecutionRecord`s | `CLAIMED -> FAILED / NOT_EXECUTED / retry_eligible=true` | **Yes** | `tool_fn(args)` never called; `trg_er_serialize_with_pei` ensures `0` `ExecutionRecord`s. |
| 2 | **During `Tx4a_start` before commit** | `Tx4a_start` rolled back; `CLAIMED / NOT_STARTED`, `0` `ExecutionRecord`s | `CLAIMED -> FAILED / NOT_EXECUTED / retry_eligible=true` | **Yes** | Identical to Case 1; `tool_fn(args)` never called. |
| 3 | **Immediately after `Tx4a_start` commits, before `tool_fn(args)`** | `RUNNING / DISPATCHED`, `ExecutionRecord(status='started')` | `RUNNING -> OUTCOME_UNCERTAIN / UNCERTAIN / retry_eligible=false` | **No** | **Indistinguishable from Cases 4 & 5 at DB boundary without authoritative external evidence.** |
| 4 | **During `tool_fn(args)`** | `RUNNING / DISPATCHED`, `ExecutionRecord(status='started')` | `RUNNING -> OUTCOME_UNCERTAIN / UNCERTAIN / retry_eligible=false` | **No** | **Indistinguishable from Cases 3 & 5 at DB boundary without authoritative external evidence.** |
| 5 | **After `tool_fn(args)` completes, before `Tx4b_finish` commits** | `RUNNING / DISPATCHED`, `ExecutionRecord(status='started')` | `RUNNING -> OUTCOME_UNCERTAIN / UNCERTAIN / retry_eligible=false` | **No** | **Indistinguishable from Cases 3 & 4 at DB boundary without authoritative external evidence.** |
| 6 | **After `Tx4b_finish` commits** | `VERIFIED` (`EXECUTED`/`PASSED`) or `FAILED` (`EXECUTED`/`FAILED`) | *(none — item already resolved)* | **No** | Terminal item state already durable. |

---

## 3. PostgreSQL `READ COMMITTED` Lock-Order & Cancellation/Run Concurrency Analysis

### 3.1 Global Partial Lock Order
All transactions acquire row locks strictly in the following global order (preventing deadlocks):
1. `planning_input_fences` (`FOR UPDATE` via `_lock_input_fence(db, user_id)`)
2. `planning_plans` (`FOR UPDATE`)
3. `planning_execution_batches` (`FOR UPDATE` or `FOR SHARE`)
4. `planning_execution_items` (`FOR UPDATE` ordered by `id`, or `FOR SHARE`)
5. `workflows` / `approval_requests` (`FOR UPDATE` or `FOR SHARE`)

### 3.2 Transaction Boundaries & Exact Locks
- **`Tx3` (`POST .../run` item claim):** Locks `fences -> plan -> batch -> item`. Re-reads committed `batch.status` and `batch.active_chunk_token` under `Batch FOR UPDATE`:
  - Rejects `409 Conflict` if `batch.status NOT IN ('AUTHORIZED', 'RUNNING')` (so `CANCELLING` or terminal batches can **never** claim another item).
  - On chunk start, acquires `active_chunk_token = <uuid>` only if `active_chunk_token IS NULL` (returning `409 Conflict` if another `run()` chunk is already active).
  - Transitions `item`: `READY -> CLAIMED` (`batch`: `AUTHORIZED -> RUNNING`), commits, and releases all locks.
- **`Tx4a_start` (dedicated `session_factory()`):** Locks `fences -> plan -> batch -> item -> workflow`. Transitions `item`: `CLAIMED -> RUNNING / DISPATCHED`, inserts `ExecutionRecord(status='started')`, commits, closes session.
- **Tool invocation (`tool_fn(args)`):** Runs with **zero DB transactions and zero row locks held**.
- **`Tx4b_finish` (dedicated `session_factory()`):** Locks `batch -> item -> workflow`. Commits `VERIFIED` or `FAILED (EXECUTED)` (or `OUTCOME_UNCERTAIN`), even if `batch.status` became `CANCELLING` while `tool_fn` was in flight (`trg_pei_block_active_in_terminal_batch` allows `CANCELLING`).
- **`Tx_chunk_end` (`POST .../run` chunk completion):** Locks `batch FOR UPDATE` (and `items FOR SHARE`), clears `active_chunk_token = NULL`, and if `batch.status == 'CANCELLING'` with `0` `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN` items remaining, transitions `CANCELLING -> PARTIAL_SUCCESS | FAILED | CANCELLED`.
- **`Tx_cancel` (`POST .../cancel`):** Locks `batch FOR UPDATE -> items FOR UPDATE (ordered by id) -> approval_requests FOR UPDATE`.
  - Transitions `PENDING_ELIGIBILITY | BLOCKED | SKIPPED | WORKFLOW_CREATED | AWAITING_APPROVAL | READY` -> `CANCELLED` and revokes unconsumed approvals.
  - **Leaves untouched:** `CLAIMED`, `RUNNING`, `OUTCOME_UNCERTAIN`, `VERIFIED`, `RECONCILED`, and any `EXECUTED` item.
  - Sets `batch.status = 'CANCELLING'` if any `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN` item exists; otherwise transitions to `PARTIAL_SUCCESS` (`>=1` `VERIFIED`/`RECONCILED`), `FAILED` (`0` verified, `>=1` `EXECUTED`), or `CANCELLED` (`0` active/uncertain/executed).

### 3.3 Proven Concurrency Properties under `READ COMMITTED`
1. **No subsequent chunk can claim another item after `cancel` commits:** `Tx_cancel` commits `batch.status = 'CANCELLING'` (or terminal) and `READY -> CANCELLED`. Any subsequent `Tx3` locks `Batch FOR UPDATE`, observes the newly committed `batch.status`, and rejects with `409 Conflict`.
2. **No in-flight dispatched item is falsely marked `CANCELLED`:** `Tx_cancel` only cancels pre-`CLAIMED` items (`READY` and earlier) and leaves `CLAIMED`/`RUNNING` untouched; `Tx4b_finish` commits the item's true outcome.
3. **Existing uncertain outcomes remain uncertain:** `Tx_cancel` leaves `OUTCOME_UNCERTAIN` untouched, and `trg_peb_terminal_no_active_items` blocks exiting `CANCELLING` to any terminal state while `OUTCOME_UNCERTAIN` exists.
4. **Batch cannot become `CANCELLED` while unresolved dispatched/uncertain work remains:** Enforced both by `Tx_cancel` logic and at the database level by deferred constraint triggers `trg_peb_terminal_no_active_items` and `trg_pei_block_active_in_terminal_batch` (`FOR SHARE` on batch).
5. **Concurrent `run` requests cannot execute the same item twice:** `Batch FOR UPDATE` + `active_chunk_token` rejects overlapping `run()` calls with `409 Conflict`, and `Item FOR UPDATE` requires `execution_status == 'READY'` before transitioning to `CLAIMED`.

---

## 4. Retry Lineage & Concurrency Analysis

- **Eligibility Gate:** Both `retry()` and DB constraints (`ck_pei_retry_safety` + `trg_pei_retry_lineage_check`) require `execution_status = 'FAILED'`, `execution_outcome = 'NOT_EXECUTED'`, and `retry_eligible = true`. `DISPATCHED`, `UNCERTAIN`, `STILL_UNKNOWN`, `CONFIRMED_EXECUTED`, `VERIFIED`, and `RECONCILED` all have `retry_eligible = false` and are unconditionally rejected.
- **Immutability & Lineage:** Source item and source batch remain immutable (`trg_peb_immutable_snapshots`, `trg_pei_state_tuple_guard`). Each retry creates a new `PlanningExecutionBatch` (`retry_of_batch_id = src.batch_id`) and new `PlanningExecutionItem` (`retried_from_item_id = src.id`, `attempt_number = src.attempt_number + 1`), enforced by `fk_pei_retry_item_lineage`, `uq_planning_exec_items_plan_item_attempt`, and `trg_pei_retry_lineage_check`.
- **Fresh Validation:** `retry()` acquires `_lock_input_fence` -> `PlanningPlan FOR UPDATE`, revalidates `APPROVED`, `expires_at`, and `source_state_hash`, runs `evaluate_step_policy()`, and creates a fresh `Workflow` and `A2` `ApprovalRequest`.
- **Concurrent Retry Deduplication:** `original_item FOR UPDATE` + `uq_pei_retried_from_item UNIQUE (retried_from_item_id)` + `uq_planning_exec_items_active_plan_item` allow at most one descendant (`409 Conflict` for losing concurrent requests).
- **Linear Retry Chain Clarification:** `uq_pei_retried_from_item` enforces **at most one direct descendant per item**—intentionally forming a **linear singly-linked retry chain** (`attempt 1 -> attempt 2 -> attempt 3`), not a branching tree. If `attempt 2` later fails with a separately confirmed non-execution (`FAILED / NOT_EXECUTED / retry_eligible = true`), `attempt 2` has no descendant yet and may be retried into `attempt 3` (`retried_from_item_id = attempt_2.id`, `attempt_number = 3`), while `attempt 1` remains permanently non-retryable.

---

## 5. Requirement-by-Requirement PASS/FAIL

| # | Requirement | Verdict | Evidence / Reference |
| --- | --- | :---: | --- |
| 1 | Remove `CLAIMED -> OUTCOME_UNCERTAIN` & document 6-point crash recovery | **PASS** | Removed from `fn_pei_state_tuple_guard()` in `PHASE_6D_3_DATA_MODEL.md` & §1.3, §2 above |
| 2 | Null-safe `fn_pei_initial_state_guard()` using `IS DISTINCT FROM` | **PASS** | Updated in `PHASE_6D_3_DATA_MODEL.md` & §1.2 above |
| 3 | Native `JSONB` comparisons in `fn_pei_state_tuple_guard()` | **PASS** | Replaced `::text` in `v_tuple_unchanged` & confirmed-resolution branch (§1.3) |
| 4 | Prove batch cancellation & `run` concurrency safety under `READ COMMITTED` | **PASS** | Added `active_chunk_token` + exact lock order & `Tx_cancel` proof (§3) |
| 5 | Verify retry creation, lineage, concurrency, and linear-chain semantics | **PASS** | Verified against DDL/triggers & clarified linear retry chain (§4) |
| 6 | Strictly design-only; status **Design Only — Awaiting Human Approval** | **PASS** | Zero code/migration/DB edits; docs-only |

---

## 6. Remaining Limitations

- **External Provider Evidence Lookup:** Authoritative `CONFIRMED_NOT_EXECUTED` / `CONFIRMED_EXECUTED` verification for external tools relies on future Phase 6E/7 provider lookup adapters; Phase 6D.3 has DB-backed `ExecutionRecord` / `VerificationRecord` evidence for `REGISTERED_MOCK_TOOLS` only.
- **Crashed-Runner `active_chunk_token` Lease Recovery:** If a runner process crashes mid-chunk, `active_chunk_token` remains set until crash recovery reconciles any `CLAIMED`/`RUNNING` item and clears `active_chunk_token` (or a chunk lease TTL expires with zero `CLAIMED`/`RUNNING` items).

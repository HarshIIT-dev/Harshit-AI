# PAIOS Phase 6D.3 — Final Resolution-Chain, Execution-Start & Retention Integrity Review

**Status:** Design Only — Awaiting Human Approval (**Proposed DDL, Execution Pending**)  
**Scope:** Makes `planning_execution_resolutions` an authoritative consecutive chain synchronized bidirectionally with `planning_execution_items`, closes the `CLAIMED -> FAILED` vs `execution_records` `FOR SHARE`/`FOR KEY SHARE` concurrency bypass via `trg_er_serialize_with_pei` + `ck_pei_claimed_requires_workflow`, and hardens resolution-history retention (`ON DELETE RESTRICT` + `REVOKE TRUNCATE`). Zero code, models, migrations, APIs, tests, or database objects were created or modified.

---

## 1. Authoritative Consecutive Resolution Chain

1. **Bidirectional Deferred Sync (`trg_pei_require_resolution_history` + `trg_per_sync_with_item`):**
   - `planning_execution_items` cannot hold a non-null `resolution_outcome` without a matching latest row in `planning_execution_resolutions` (`resolution_outcome`, `evidence_json`, `resolved_at`), and `planning_execution_resolutions` cannot be inserted without updating `planning_execution_items` to match in the same transaction. Both commit or roll back atomically.
   - Lock order: `batches -> items -> resolutions` (`fn_per_chain_integrity()` locks parent `planning_execution_items FOR UPDATE` in `BEFORE INSERT`; `fn_per_sync_with_item()` locks `planning_execution_items FOR SHARE` at deferred check time).
2. **Single Consecutive Chain (`uq_per_supersedes` + `uq_per_item_seq` + `trg_per_chain_integrity`):**
   - First event must have `sequence_number = 1` and `supersedes_resolution_id IS NULL`.
   - Each subsequent event requires `v_prev.resolution_outcome = 'STILL_UNKNOWN'`, `sequence_number = v_prev.sequence_number + 1`, and `supersedes_resolution_id = v_prev.id`.
   - `uq_per_supersedes UNIQUE (supersedes_resolution_id)` + `uq_per_item_seq UNIQUE (execution_item_id, sequence_number)` + `FOR UPDATE` on `planning_execution_items` prevent branching, gaps, reordering, or competing resolutions.

---

## 2. Closing the Execution-Start Bypass (`CLAIMED -> FAILED` vs `execution_records`)

- **Why `workflows FOR SHARE` alone was insufficient:** `INSERT INTO execution_records (workflow_id, ...)` acquires `FOR KEY SHARE` on `workflows(id)` via its FK. In PostgreSQL, `FOR SHARE` and `FOR KEY SHARE` are **compatible**, so concurrent `CLAIMED -> FAILED` and direct SQL `INSERT INTO execution_records` would not block each other under `READ COMMITTED`.
- **Smallest Reliable DB Fix:**
  1. `ck_pei_claimed_requires_workflow`: enforces `workflow_id IS NOT NULL` for `CLAIMED`, `RUNNING`, `OUTCOME_UNCERTAIN`, `VERIFIED`, `RECONCILED`.
  2. `trg_er_serialize_with_pei` (`AFTER INSERT ON execution_records DEFERRABLE INITIALLY DEFERRED`): acquires `SELECT execution_status FROM planning_execution_items WHERE workflow_id = NEW.workflow_id FOR SHARE` and raises `23514` if `FOUND` and `v_pei_status IN ('CLAIMED', 'FAILED', 'CANCELLED')`. (Complete no-op for Phase 2/3A workflows not linked to `planning_execution_items`.)
- **Durable `Tx4a_start` Boundary:** `Tx4a_start` commits `ExecutionRecord(status='started')` + `item = RUNNING / DISPATCHED` before calling `tool_fn(args)`. A crash before `Tx4a_start` commit leaves no `ExecutionRecord` (`CLAIMED / NOT_STARTED`); a crash after `Tx4a_start` commit transitions to `OUTCOME_UNCERTAIN`/`UNCERTAIN` (never retryable without authoritative proof of non-execution).

---

## 3. Resolution-History Retention & Privilege Assumptions

- **No Ordinary Cascade Deletion:** Changed `fk_per_item_user` and `fk_pei_batch_plan_user` from `ON DELETE CASCADE` to **`ON DELETE RESTRICT`**. Batches and items with resolution history cannot be deleted through ordinary application/SQL `DELETE`.
- **User Deletion Consistency (`6D21-OBS-02`):** `fk_per_actor` (`ON DELETE RESTRICT`) and `fk_per_item_user` (`ON DELETE RESTRICT`) block `DELETE FROM users` when resolution history exists; future account deletion requires an explicit anonymization/archival workflow.
- **Database Privilege Assumptions:** The application role (`paios_app`) must **not** own these tables and must have `REVOKE TRUNCATE ON planning_execution_resolutions, planning_execution_items, planning_execution_batches FROM paios_app;` so `paios_app` cannot run `TRUNCATE` or `ALTER TABLE ... DISABLE TRIGGER`. Only a privileged DBA/retention role may archive or purge historical records outside application runtime.

---

## 4. Eight PostgreSQL 16 `READ COMMITTED` Concurrency Schedules

1. **Two simultaneous resolution attempts:** `trg_per_chain_integrity` acquires `planning_execution_items FOR UPDATE` in `BEFORE INSERT`. Tx A inserts `seq=1` (or `seq=2`) and commits; Tx B blocks on `item`, then sees duplicate `seq`/`supersedes_resolution_id` or finalized `CONFIRMED_*` and aborts (`23505`/`23514`).
2. **`STILL_UNKNOWN` followed by authoritative confirmation:** Tx A commits `seq=1` (`STILL_UNKNOWN`). Tx B acquires `item FOR UPDATE`, inserts `seq=2` (`supersedes=seq1.id`, `CONFIRMED_NOT_EXECUTED`), updates `item` to `FAILED/NOT_EXECUTED`, and both `trg_per_sync_with_item` and `trg_pei_require_resolution_history` pass at `COMMIT`.
3. **Direct SQL resolution insert vs. item-state update:** Inserting into `planning_execution_resolutions` without updating `planning_execution_items` fails `trg_per_sync_with_item` at `COMMIT`; updating `planning_execution_items` without inserting into `planning_execution_resolutions` fails `trg_pei_require_resolution_history` at `COMMIT`.
4. **`CLAIMED -> FAILED` (Tx A) vs. `INSERT INTO execution_records` (Tx B):** Tx A locks `item FOR UPDATE`, checks `NOT EXISTS (execution_records)`, updates `item = FAILED`. Tx B's `trg_er_serialize_with_pei` locks `item FOR SHARE` and **blocks** until Tx A commits `FAILED`, then sees `FAILED` and aborts (`23514`). Conversely, if Tx B commits first (`item = RUNNING`), Tx A sees `RUNNING` / `ExecutionRecord` and aborts (`23514`).
5. **Execution-start (`Tx4a_start`) vs. process crash:** Crash before `Tx4a_start` commit rolls back cleanly (`item = CLAIMED`, 0 `ExecutionRecord`s -> `CONFIRMED_NOT_EXECUTED` valid). Crash after `Tx4a_start` commit leaves `item = RUNNING`, `ExecutionRecord(status='started')` -> `OUTCOME_UNCERTAIN`.
6. **Item/batch deletion vs. resolution insertion:** `fk_per_item_user` and `fk_pei_batch_plan_user` (`ON DELETE RESTRICT`) + `trg_per_immutable` block deletion of any item/batch with resolution history (`23503`/`23514`).
7. **Retry creation (Tx A) vs. source resolution (Tx B):** Both lock `orig_batch FOR UPDATE` -> `orig_item FOR UPDATE`. Serialized at `orig_batch`; `trg_pei_retry_lineage_check` (`FOR SHARE`) verifies `retry_eligible = true` at `COMMIT`.
8. **Batch cancellation (Tx A) vs. execution completion (Tx B):** Both lock `batch FOR UPDATE` -> `item(s) ORDER BY id`; `trg_peb_terminal_no_active_items` and `trg_pei_block_active_in_terminal_batch` (`FOR SHARE`) prevent `CANCELLED` while active/executed items exist.

---

## 5. Clear Distinction of Guarantees & Unverified Claims

- **Database-Enforced Invariants:** Initial item states (`trg_pei_initial_state_guard`), 7-field state-tuple transitions & lineage immutability (`trg_pei_state_tuple_guard`), consecutive non-branching resolution chain & bidirectional sync (`uq_per_supersedes`, `trg_per_chain_integrity`, `trg_per_sync_with_item`, `trg_pei_require_resolution_history`), `CLAIMED -> FAILED` vs `execution_records` serialization (`ck_pei_claimed_requires_workflow`, `trg_er_serialize_with_pei`), terminal-batch serialization (`trg_peb_terminal_no_active_items`, `trg_pei_block_active_in_terminal_batch`), and retention (`ON DELETE RESTRICT`, `trg_per_immutable`).
- **Service-Enforced Evidence Authenticity:** Verifying that `proof_ref` corresponds to a genuine `ExecutionRecord` absence or signed external provider guarantee bound to `idempotency_key` remains **service-enforced**.
- **Database Privilege Assumptions:** `paios_app` is non-owner and lacks `TRUNCATE` / `TRIGGER` privileges.
- **Unverified Until Implementation Testing:** All proposed DDL, triggers, and 8 concurrency schedules have **not** yet been executed against PostgreSQL 16 (Phase 6D.3 remains **Design Only — Awaiting Human Approval**).

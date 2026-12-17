# PAIOS Phase 6D.3 — Final Insert-State, Execution-Start, Retry-Lineage & Resolution-History Review

**Status:** Design Only — Awaiting Human Approval (**Proposed DDL, Execution Pending**)  
**Scope:** Resolves legal initial item states on `INSERT`, `CLAIMED -> FAILED` pre-execution proof against actual `ExecutionRecord` / `Workflow` / `PlanStep` / `executor.py` / `engine.py` definitions, immutable retry lineage, append-only resolution history (`planning_execution_resolutions`), and 8 PostgreSQL 16 `READ COMMITTED` concurrency schedules. Zero code, models, migrations, APIs, tests, or database changes were made.

---

## 1. Inspected Source Definitions (Verified Against Repository)

- `backend/app/db/models.py`: `AuditEvent` (`L258-L278`), `Workflow` (`L281-L337`), `PlanStep` (`L435-L475`), `ExecutionRecord` (`L478-L526`), `VerificationRecord` (`L529-L557`), `ApprovalRequest` (`L560-L608`).
- `backend/app/services/audit.py`: `record_audit_event()` (`L12-L31`) — confirmed `audit_events` has **no** DB-level `BEFORE UPDATE`/`BEFORE DELETE` immutability triggers in `backend/alembic/versions/*.py`, `actor_id` is `ON DELETE SET NULL`, and it lacks typed resolution/supersession columns.
- `backend/app/orchestration/executor.py`: `execute_plan_step()` (`L83-L192`) — confirmed `ExecutionRecord(status='started')` currently uses `with db.begin_nested(): db.add(record); db.flush()` inside the caller's outer transaction rather than committing `Tx4a_start` before `tool_fn(args)`.
- `backend/app/orchestration/engine.py`: `execute_approved_workflow()` (`L400-L560`).

---

## 2. Exact Proposed SQL & Complete Initial-State / Transition Tables

All canonical proposed SQL (`planning_execution_batches`, `planning_execution_items`, `planning_execution_resolutions`, `trg_per_immutable`, `trg_pei_initial_state_guard`, `trg_pei_state_tuple_guard`, `trg_pei_retry_lineage_check`, `trg_peb_terminal_no_active_items`, `trg_pei_block_active_in_terminal_batch`, `trg_goals_clear_pei_refs`, `trg_peb_immutable_snapshots`) is defined in [PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md) §2–3 (**Proposed — Execution Pending**).

### Legal Initial Item State (`BEFORE INSERT` — `trg_pei_initial_state_guard`)
- **Permitted `execution_status`:** `'PENDING_ELIGIBILITY'`, `'BLOCKED'` (e.g., `blocked` bucket / missing effort at preparation), `'SKIPPED'` (e.g., task already `completed`/`cancelled` at preparation).
- **Mandatory 7-field initial tuple:** `(execution_status IN ('PENDING_ELIGIBILITY', 'BLOCKED', 'SKIPPED'), execution_outcome = 'NOT_STARTED', verification_outcome = 'NOT_RUN', retry_eligible = false, resolution_outcome = NULL, resolution_evidence_json = NULL, resolved_at = NULL)`, plus `evidence_submitted = false`, `evidence_reference = NULL`, `progress_reconciled_at = NULL`.
- Direct `INSERT` of `FAILED`/`NOT_EXECUTED`/`retry_eligible = true`, `VERIFIED`, `RECONCILED`, `CLAIMED`, `RUNNING`, or `OUTCOME_UNCERTAIN` fails with `SQLSTATE 23514`.
- *(Complete state-tuple transition table: [PHASE_6D_3_FINAL_RETRY_AND_SERIALIZATION_REVIEW.md](PHASE_6D_3_FINAL_RETRY_AND_SERIALIZATION_REVIEW.md) §3, plus `CLAIMED -> FAILED` gated by `NOT EXISTS (execution_records)`.)*

---

## 3. Execution-Start Invariant (`CLAIMED -> FAILED`) & Enforcement Boundary

- **Boundary (`Tx4a_start`):** Before calling `tool_fn(args)` in `execute_plan_step()`, `Tx4a_start` locks `batch FOR UPDATE` -> `item FOR UPDATE` -> `workflow FOR UPDATE`, transitions `item` to `RUNNING` / `UNCERTAIN`, inserts `ExecutionRecord(workflow_id=item.workflow_id, status='started')`, and **commits `Tx4a_start`**.
- **DB Enforcement:** `trg_pei_state_tuple_guard` on `CLAIMED -> FAILED / NOT_EXECUTED / retry_eligible = true` acquires `PERFORM 1 FROM workflows WHERE id = OLD.workflow_id FOR SHARE` and rejects (`23514`) if `EXISTS (SELECT 1 FROM execution_records WHERE workflow_id = OLD.workflow_id)`.
- **Explicit Limitation:** Under the service protocol (`batch -> item -> workflow`), `Tx4a_start` and `CLAIMED -> FAILED` serialize cleanly. Direct SQL that inserts into `execution_records` directly without locking `batch`/`item` is outside the `planning_execution_items` trigger unless an `AFTER INSERT` guard is placed on `execution_records` (deferred from Phase 2 tables to avoid altering existing Phase 2 behavior).

---

## 4. Immutable Retry-Lineage Field Inventory

- **Strictly Immutable After `INSERT` (enforced by `trg_pei_state_tuple_guard`):** `id`, `user_id`, `batch_id`, `planning_plan_id`, `planning_plan_item_id`, `retried_from_item_id`, `attempt_number`, `idempotency_key` (and `workflow_id` once set non-`NULL`).
- **FK Deletion Compatibility:** None of these fields use `ON DELETE SET NULL` (`batch_id` is `ON DELETE CASCADE`; all others are `ON DELETE RESTRICT`), so no `UPDATE` exception is needed.
- **Global Lock Order (No Inversion):** `planning_input_fences (user_id)` -> `planning_plans (id)` -> `planning_execution_batches (id)` -> `planning_execution_items (ORDER BY id)` -> `workflows (id)` / `approval_requests (id)`.

---

## 5. Append-Only Resolution History (`planning_execution_resolutions`)

- Stores `(id, user_id, execution_item_id, sequence_number, resolution_outcome, evidence_type, proof_ref, evidence_json, actor_id, supersedes_resolution_id, supersession_reason, created_at)` with `trg_per_immutable` (`BEFORE UPDATE OR DELETE -> 23514`).
- `STILL_UNKNOWN` (`sequence_number = 1`) is preserved forever; later `CONFIRMED_NOT_EXECUTED` or `CONFIRMED_EXECUTED` inserts `sequence_number = 2` referencing `supersedes_resolution_id` + non-null `supersession_reason`, while `planning_execution_items` materializes the latest resolution.
- **Structural vs. Semantic Evidence:** SQL validates `jsonb_typeof = 'object'` and key presence (`evidence_type`, `proof_ref`); authentic verification of `proof_ref` against `ExecutionRecord` or signed provider receipts is **service-enforced**.

---

## 6. Updated Invariant-to-Enforcement & Direct-SQL Bypass Matrix

| Invariant | Enforcement | Direct-SQL Bypassable? |
| --- | --- | :---: |
| Legal initial item states (`PENDING_ELIGIBILITY`/`BLOCKED`/`SKIPPED`) | `trg_pei_initial_state_guard` (`BEFORE INSERT`) | **No** (`23514`) |
| `CLAIMED -> FAILED` pre-execution (`NOT EXISTS execution_records`) | `Tx4a_start` commit + `trg_pei_state_tuple_guard` (`workflows FOR SHARE`) | Service: **No**; raw SQL `INSERT execution_records` bypassing `batch`/`item` locks noted as limitation |
| Immutable retry lineage & write-once `workflow_id` | `trg_pei_state_tuple_guard` (`BEFORE UPDATE`) | **No** (`23514`) |
| Append-only resolution history (`STILL_UNKNOWN` -> `CONFIRMED_*`) | `planning_execution_resolutions` + `trg_per_immutable` | **No** (`23514`) |
| Terminal-batch serialization & retry-lineage serialization | `trg_peb_terminal_no_active_items` + `trg_pei_block_active_in_terminal_batch` (`FOR SHARE`) + `trg_pei_retry_lineage_check` (`FOR SHARE`) | **No** (`23514`) |
| Semantic authenticity of `proof_ref` | **Service layer** (`resolve-uncertain`) | Structural JSON **No**; semantic authenticity is **Service-enforced** |

---

## 7. Updated Two-Session Concurrency Schedules (`READ COMMITTED`)

1. **Direct `INSERT` of invalid initial item state:** Single transaction; `trg_pei_initial_state_guard` aborts (`23514`) before row insertion.
2. **`CLAIMED -> FAILED` (Tx A) vs. `Tx4a_start` (Tx B):** Both lock `batch FOR UPDATE` -> `item FOR UPDATE`. If Tx B wins, `item` becomes `RUNNING` + `ExecutionRecord` committed; Tx A wakes up and `trg_pei_state_tuple_guard` rejects `RUNNING -> FAILED/NOT_EXECUTED`. If Tx A wins, `item` becomes `FAILED/NOT_EXECUTED`; Tx B wakes up and aborts without calling `tool_fn`.
3. **Retry creation (Tx A) vs. source-item state change (Tx B):** Both lock `batch FOR UPDATE` -> `orig_item FOR UPDATE` (plus `trg_pei_retry_lineage_check` `FOR SHARE`). Serialized at `orig_batch`; Tx A cannot retry an ineligible source.
4. **Concurrent retry attempts (Tx A & Tx B):** Serialized at `orig_batch`/`orig_item`; `uq_pei_retried_from_item` + `uq_planning_exec_items_active_plan_item` allow at most 1 retry (`23505` on loser).
5. **`STILL_UNKNOWN` resolution (Tx A) vs. authoritative confirmation (Tx B):** Both lock `batch FOR UPDATE` -> `item FOR UPDATE`; `sequence_number` (`uq_per_item_seq`) and `trg_pei_state_tuple_guard` ensure `STILL_UNKNOWN` -> `CONFIRMED_*` succeeds cleanly while `CONFIRMED_*` -> `STILL_UNKNOWN` is rejected (`23514`).
6. **Goal deletion (`DELETE FROM goals`, Tx A) vs. reconciliation (Tx B):** Tx A locks `goals` -> `trg_goals_clear_pei_refs` locks `items`; Tx B locks `fence` -> `plan` -> `batch` -> `item` -> `goal_milestones` -> `goals`. Possible `40P01` deadlock; PostgreSQL aborts one transaction cleanly and `ROLLBACK` preserves consistency.
7. **Cancellation (Tx A) vs. execution completion (Tx B):** Both lock `batch FOR UPDATE` -> `item(s) ORDER BY id`. If Tx A wins, `batch` -> `CANCELLING`; Tx B wakes up, completes `item` (`VERIFIED`/`FAILED`), and transitions `CANCELLING` when 0 active remain.
8. **Batch finalization (Tx A) vs. item transition (Tx B):** `trg_pei_block_active_in_terminal_batch` locks `batch FOR SHARE`; Tx A holds `batch FOR UPDATE` until `COMMIT`. Tx B blocks until Tx A commits, sees terminal batch, and aborts (`23514`), or Tx B commits first and `fn_peb_terminal_no_active_items` aborts Tx A (`23514`).

---

## 8. Explicit Limitations, Assumptions & Verdict

- **Unexecuted DDL:** All proposed DDL and triggers remain **Design Only — Pending PostgreSQL 16 Execution**.
- **Service-Enforced Semantic Proof:** Authentic provider verification of `proof_ref` cannot be performed in SQL.
- **No `PASS` Claim Without PG16 Execution:** Design is **Design Only — Awaiting Human Approval**; implementation-time PostgreSQL 16 tests must validate all triggers and schedules before acceptance.

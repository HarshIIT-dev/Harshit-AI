# PAIOS Phase 6D.3 — Final Retention, Trigger DDL & Transaction-Boundary Verification

**Status:** Design Only — Awaiting Human Approval (**Proposed DDL, Execution Pending**)  
**Scope:** Verifies retention FK deletion paths, full trigger DDL for authoritative resolution history and `execution_records` serialization, `Tx4a_start` isolated transaction boundary, and PostgreSQL role privilege separation. Zero code, models, migrations, APIs, tests, or database objects were created or modified.

---

## 1. Requirement-by-Requirement Verification Verdict

| Requirement | Verdict | Summary |
| --- | :---: | --- |
| **1. Resolution-history retention (all deletion paths)** | **PASS** | Changed `user_id` FKs on `planning_execution_batches`, `planning_execution_items`, and `planning_execution_resolutions` from `ON DELETE CASCADE` to `ON DELETE RESTRICT` (matching `actor_id`, `fk_peb_plan_user`, `fk_pei_batch_plan_user`, `fk_per_item_user`). No ordinary account/plan/batch/item deletion can erase history. |
| **2. Complete trigger DDL & resolution consistency** | **PASS** | Full SQL verified for `fn_per_chain_integrity`, `fn_per_sync_with_item`, `fn_pei_require_resolution_history`, `uq_per_supersedes`, `uq_per_item_seq`, `fk_per_supersedes`. Handles multi-event transactions cleanly and rejects invalid chains with `23514`/`23505`. |
| **3. Execution-record serialization DDL & 5 schedules** | **PASS** | Full SQL verified for `ck_pei_claimed_requires_workflow`, `fn_er_serialize_with_pei`, `trg_er_serialize_with_pei`, `uq_planning_exec_items_workflow`; closes `FOR SHARE` vs `FOR KEY SHARE` gap on `workflows`. |
| **4. `Tx4a_start` isolated transaction boundary** | **PASS** | Uses dedicated `session_factory()` session (`tx_start`) committing `RUNNING/DISPATCHED` + `ExecutionRecord(status='started')` before tool call, never committing unrelated request-scoped `db` writes. |
| **5. Privilege model (`paios_migrator` vs `paios_app` vs `postgres`)** | **PASS** | `paios_app` is non-owner (preventing `ALTER TABLE`/`DROP TABLE`/`DISABLE TRIGGER`) with `REVOKE TRUNCATE, TRIGGER, REFERENCES`; table owner & superuser limits stated honestly. |

*(Design review PASS does not imply implementation readiness or PG16 execution; all DDL remains **Proposed — Execution Pending**.)*

---

## 2. Corrected FK Definitions & Complete Deletion-Path Matrix

*(Full canonical DDL in [PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md) §2–3; `user_id` FKs on all three execution tables use `REFERENCES users(id) ON DELETE RESTRICT`.)*

| Deletion Target | Direct/Indirect Path to `planning_execution_resolutions` | Enforced Behavior (`SQLSTATE`) |
| --- | --- | --- |
| `DELETE FROM users` | `users -> planning_execution_resolutions.user_id / actor_id` (`ON DELETE RESTRICT`), `planning_execution_items.user_id` (`RESTRICT`), `planning_execution_batches.user_id` (`RESTRICT`), `planning_plans.user_id` (`trg_planning_plans_immutable`) | **Blocked (`23503`/`23514`)** whenever history exists; future account deletion requires privileged anonymization/archival |
| `DELETE FROM planning_plans` | `planning_plans -> planning_execution_batches` (`fk_peb_plan_user ON DELETE RESTRICT`) & `trg_planning_plans_immutable` | **Blocked (`23503`/`23514`)** |
| `DELETE FROM planning_execution_batches` | `batches -> items` (`fk_pei_batch_plan_user ON DELETE RESTRICT`) | **Blocked (`23503`)** |
| `DELETE FROM planning_execution_items` | `items -> resolutions` (`fk_per_item_user ON DELETE RESTRICT`) | **Blocked (`23503`)** |
| `DELETE FROM planning_execution_resolutions` | `trg_per_immutable` (`BEFORE DELETE`) | **Blocked (`23514`)** |

---

## 3. Complete Trigger DDL Reviewed *(Proposed — Execution Pending)*

- **Resolution Chain & Bidirectional Sync:** `fn_per_chain_integrity()` (`BEFORE INSERT ON planning_execution_resolutions`), `fn_per_sync_with_item()` (`AFTER INSERT ON planning_execution_resolutions DEFERRABLE INITIALLY DEFERRED`), `fn_pei_require_resolution_history()` (`AFTER INSERT OR UPDATE OF resolution_outcome, resolution_evidence_json, resolved_at ON planning_execution_items DEFERRABLE INITIALLY DEFERRED`), `uq_per_supersedes`, `uq_per_item_seq`, `fk_per_supersedes` — exact SQL in [PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md) §2.3.
  - Rejects missing/mismatched item-history pairs (`23514`), non-consecutive `sequence_number` (`23514`), branching (`23505` on `uq_per_supersedes` / `uq_per_item_seq`), superseding `CONFIRMED_*` (`23514`), and multi-event transactions within one tx cleanly skip intermediate rows via `v_latest_id IS DISTINCT FROM NEW.id`.
- **Execution-Record Serialization:** `ck_pei_claimed_requires_workflow`, `uq_planning_exec_items_workflow`, `fn_er_serialize_with_pei()`, `trg_er_serialize_with_pei` — exact SQL in [PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md) §2.2 & §2.4.

---

## 4. Five `READ COMMITTED` Execution-Record Schedules

- **A. `CLAIMED -> FAILED` (Tx A) vs. `INSERT INTO execution_records` (Tx B):** Tx A locks `item FOR UPDATE`, sees 0 `ExecutionRecord`s, updates `item = FAILED`. Tx B's `trg_er_serialize_with_pei` requests `item FOR SHARE`, **blocks** until Tx A commits `FAILED`, then sees `FAILED` and aborts (`23514`). If Tx B inserts first, `trg_er_serialize_with_pei` rejects unless `item` is `RUNNING`/`OUTCOME_UNCERTAIN`/`VERIFIED`, and Tx A sees `ExecutionRecord` and aborts (`23514`).
- **B. `Tx4a_start` (Tx A) vs. `CLAIMED -> FAILED` (Tx B):** Both lock `batch FOR UPDATE` -> `item FOR UPDATE` -> `workflow`. Whichever acquires `batch` first commits; the loser observes `RUNNING` (if Tx A won) or `FAILED` (if Tx B won) and aborts cleanly.
- **C. `INSERT INTO execution_records` (Tx A) vs. Batch Cancellation (Tx B):** `cancel()` locks `batch FOR UPDATE` -> `items ORDER BY id`, never cancelling `CLAIMED`/`RUNNING` items (sets `batch = CANCELLING`). Only pre-claim `READY` items cancel (`item = CANCELLED`); if Tx A concurrently inserts `ExecutionRecord` for a cancelled item's workflow, `trg_er_serialize_with_pei` sees `CANCELLED` and aborts (`23514`).
- **D. Phase 2/3A `execution_records` insert:** `SELECT execution_status FROM planning_execution_items WHERE workflow_id = NEW.workflow_id FOR SHARE` returns `NOT FOUND` -> complete no-op with zero side effects on Phase 2/3A workflows.
- **E. Ambiguous workflow-to-item mapping:** `uq_planning_exec_items_workflow` (`UNIQUE (workflow_id) WHERE workflow_id IS NOT NULL`) guarantees at most 1 `PlanningExecutionItem` per `Workflow` (`23505`).

---

## 5. `Tx4a_start` Transaction-Boundary Design

1. Acquires locks in a **dedicated `session_factory()` session** (`tx_start`): `planning_input_fences(user_id)` -> `planning_plans(id)` -> `planning_execution_batches(id)` -> `planning_execution_items(id)` -> `workflows(id)`.
2. Binds `workflow_id` (already created at `WORKFLOW_CREATED`), transitions `item` to `RUNNING` / `UNCERTAIN`, inserts `ExecutionRecord(status='started')`, **commits `tx_start`**, and closes `tx_start`—never committing unrelated writes in the caller's request-scoped `db`.
3. If `tx_start` fails, `tx_start.rollback()` runs and `tool_fn(args)` is **never** invoked.
4. `Tx4b_finish` opens a **fresh `session_factory()` session** (`tx_end`) to persist `ExecutionRecord` completion, run `verifier`, and update `item`; outer `db.expire_all()` refreshes the request view.
5. Crash after `tx_start.commit()` leaves `item = RUNNING` / `UNCERTAIN` + `ExecutionRecord(status='started')`, surfaced as `OUTCOME_UNCERTAIN` (`retry_eligible = false`).

---

## 6. Privilege Matrix & Honest Limitations

| Role | Table Ownership | Privileges on `planning_execution_*` | Can Disable Triggers / `TRUNCATE`? |
| --- | :---: | --- | :---: |
| `paios_migrator` (migrations) | **Yes** | DDL + DML (Alembic only) | Yes (trusted migration role) |
| `paios_app` (runtime) | **No** | `SELECT, INSERT, UPDATE, DELETE` (`REVOKE TRUNCATE, TRIGGER, REFERENCES`) | **No** (non-owner cannot `DISABLE TRIGGER` or `TRUNCATE`) |
| `postgres` (DBA/superuser) | N/A | Full superuser | Yes (trusted infrastructure; can bypass ordinary triggers) |

**Remaining Limitations:** (1) All proposed DDL remains **unexecuted against PostgreSQL 16**; (2) semantic proof authenticity of `proof_ref` remains service-enforced; (3) table-owner/superuser roles can bypass triggers; (4) the 3 open product decisions (`Task.status` auto-completion, `run()` chunking cap, `REGISTERED_MOCK_TOOLS` scope) remain awaiting human confirmation.

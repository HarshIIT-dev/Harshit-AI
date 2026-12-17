# PAIOS Phase 6D.3 — Final Trigger Null-Safety & State Consistency Audit

**Status:** Design Only — Awaiting Human Approval (**Proposed DDL, Execution Pending**)  
**Scope:** Verifies null-safe `IS DISTINCT FROM` comparisons in `fn_er_immutable_identity()`, native `JSONB` `IS DISTINCT FROM` comparisons in resolution sync triggers, `DISPATCHED` consistency across all Phase 6D.3 documents, and Phase 2/3A `ExecutionRecord` update-site compatibility. Zero code, models, migrations, APIs, tests, or database objects were created or modified.

---

## 1. Requirement-by-Requirement Verification Verdict

| Requirement | Verdict | Summary |
| --- | :---: | --- |
| **1. `fn_er_immutable_identity()` null-safe `IS DISTINCT FROM`** | **PASS** | Replaced all `!=` comparisons across all 9 identity fields (`id`, `workflow_id`, `plan_id`, `plan_step_id`, `attempt_number`, `idempotency_key`, `tool_name`, `input_payload_hash`, `started_at`) with `IS DISTINCT FROM`. |
| **2. Native `JSONB` comparison in resolution triggers** | **PASS** | Both `planning_execution_items.resolution_evidence_json` and `planning_execution_resolutions.evidence_json` are PostgreSQL `JSONB`; updated `fn_per_sync_with_item()` and `fn_pei_require_resolution_history()` to native `IS DISTINCT FROM` (whitespace/key-order invariant) while preserving bidirectional `resolved_at`/`created_at` checks. |
| **3. `DISPATCHED` consistency across all Phase 6D.3 docs** | **PASS** | Audited all Phase 6D.3 documents and cleared remaining stale `RUNNING/UNCERTAIN` pairs (`PHASE_6D_3_FINAL_RESOLUTION_CHAIN_AND_EXECUTION_BOUNDARY_REVIEW.md`, `PHASE_6D_3_FINAL_RETENTION_AND_TRANSACTION_BOUNDARY_AUDIT.md`). |
| **4. Phase 2/3A `ExecutionRecord` compatibility** | **PASS** | Inspected all `ExecutionRecord` creation/update sites in `backend/app/orchestration/executor.py` and `engine.py`; 100% of existing updates touch only mutable operational fields. |

*(Design-document PASS does not claim PostgreSQL runtime execution; all proposed DDL remains **Proposed — Execution Pending**.)*

---

## 2. Exact Corrected SQL *(Proposed — Execution Pending)*

```sql
CREATE OR REPLACE FUNCTION fn_er_immutable_identity()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public
AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.workflow_id IS DISTINCT FROM OLD.workflow_id
       OR NEW.plan_id IS DISTINCT FROM OLD.plan_id
       OR NEW.plan_step_id IS DISTINCT FROM OLD.plan_step_id
       OR NEW.attempt_number IS DISTINCT FROM OLD.attempt_number
       OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
       OR NEW.tool_name IS DISTINCT FROM OLD.tool_name
       OR NEW.input_payload_hash IS DISTINCT FROM OLD.input_payload_hash
       OR NEW.started_at IS DISTINCT FROM OLD.started_at
    THEN
        RAISE EXCEPTION 'ExecutionRecord (%) identity fields are immutable.', OLD.id
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_er_immutable_identity
BEFORE UPDATE ON execution_records
FOR EACH ROW
EXECUTE FUNCTION fn_er_immutable_identity();
```

In `fn_per_sync_with_item()` and `fn_pei_require_resolution_history()` ([PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md) §2.3):
- `v_item.resolution_evidence_json IS DISTINCT FROM NEW.evidence_json` (native `JSONB`)
- `v_latest.evidence_json IS DISTINCT FROM v_item.resolution_evidence_json` (native `JSONB`)
- `v_item.resolved_at IS DISTINCT FROM NEW.created_at` and `v_latest.created_at IS DISTINCT FROM v_item.resolved_at` (preserved unchanged).

---

## 3. Actual `ExecutionRecord` Schema Types & Nullability (`backend/app/db/models.py:483-511`)

| Column | Type | Nullable | Protected by `trg_er_immutable_identity`? |
| --- | --- | :---: | :---: |
| `id`, `workflow_id`, `plan_step_id` | `UUID` | `NOT NULL` | Yes (`IS DISTINCT FROM`) |
| `plan_id` | `UUID` (`FK plans.id ON DELETE CASCADE`) | **`NULL`** | Yes (`IS DISTINCT FROM`) |
| `attempt_number` | `INTEGER` | `NOT NULL` | Yes (`IS DISTINCT FROM`) |
| `idempotency_key` | `VARCHAR(128)` (`UNIQUE`) | `NOT NULL` | Yes (`IS DISTINCT FROM`) |
| `tool_name`, `input_payload_hash` | `VARCHAR(100)` / `VARCHAR(64)` | `NOT NULL` | Yes (`IS DISTINCT FROM`) |
| `started_at` | `TIMESTAMPTZ` | `NOT NULL` | Yes (`IS DISTINCT FROM`) |
| `status`, `verification_status`, `output_json`, `error_message`, `finished_at` | `VARCHAR(32)` / `JSON` / `TEXT` / `TIMESTAMPTZ` | `status` `NOT NULL`, others `NULL` | **Mutable** |

### Null-Transition Matrix (`fn_er_immutable_identity()`)
1. Unchanged identity tuple (`NULL -> NULL` on `plan_id`, or equal non-nulls) -> **Accepted**.
2. Non-null value changed to `NULL` (e.g., `plan_id` set `NULL`) -> **Rejected (`23514`)**.
3. `NULL` changed to non-null value (`plan_id`: `NULL -> uuid`) -> **Rejected (`23514`)**.
4. Non-null value changed to another non-null value (e.g., `workflow_id` reassigned) -> **Rejected (`23514`)**.
5. Legitimate Phase 2/3A updates (`status`, `output_json`, `error_message`, `finished_at`, `verification_status`) -> **Accepted**.

---

## 4. Phase 2/3A `ExecutionRecord` Compatibility Table (Inspected Source Sites)

| Source File & Lines | Operation | Fields Written / Mutated | Compatible with `trg_er_immutable_identity`? |
| --- | --- | --- | :---: |
| `backend/app/orchestration/executor.py:141-154` | `INSERT` (`ExecutionRecord(...)`) | Initial `workflow_id`, `plan_id`, `plan_step_id`, `attempt_number`, `idempotency_key`, `tool_name`, `input_payload_hash`, `status='started'` | **Yes** (`BEFORE UPDATE` does not fire on `INSERT`) |
| `backend/app/orchestration/executor.py:162-165, 174-177` | `UPDATE` (timeout) | `status='timed_out'`, `error_message`, `finished_at` | **Yes** (all mutable) |
| `backend/app/orchestration/executor.py:181-184` | `UPDATE` (exception) | `status='failed'`, `error_message`, `finished_at` | **Yes** (all mutable) |
| `backend/app/orchestration/executor.py:188-190` | `UPDATE` (success) | `status='succeeded'`, `output_json`, `finished_at` | **Yes** (all mutable) |
| `backend/app/orchestration/engine.py:512` | `UPDATE` (verifier) | `verification_status` (`'passed'`/`'failed'`) | **Yes** (mutable) |

---

## 5. `DISPATCHED` Consistency & Remaining Limitations

- **Consistency Result:** All Phase 6D.3 documents consistently distinguish `CLAIMED / NOT_STARTED` -> `RUNNING / DISPATCHED` (`Tx4a_start`) -> `OUTCOME_UNCERTAIN / UNCERTAIN` -> `CONFIRMED_NOT_EXECUTED` (retryable) | `CONFIRMED_EXECUTED` (non-retryable) | `STILL_UNKNOWN` (non-retryable). No exactly-once external execution guarantee is claimed.
- **Remaining Limitations:** (1) All proposed DDL remains **unexecuted against PostgreSQL 16**; (2) existing Python `ExecutionRecord` / `PlanningExecutionItem` models/migrations are not yet created (Design Only); (3) 3 open product decisions (`Task.status` auto-completion, `run()` chunking cap, `REGISTERED_MOCK_TOOLS` scope) remain awaiting human approval.

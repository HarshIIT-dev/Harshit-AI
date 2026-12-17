# PAIOS Phase 6D.3 — Final Resolution Timestamp & Dispatch Semantics Review

**Status:** Design Only — Awaiting Human Approval (**Proposed DDL, Execution Pending**)  
**Scope:** Fixes bidirectional `resolved_at` / `created_at` timestamp comparison in `fn_per_sync_with_item` and `fn_pei_require_resolution_history`, resolves the `RUNNING`/`UNCERTAIN` naming contradiction by introducing `execution_outcome = 'DISPATCHED'` at `Tx4a_start`, and adds `trg_er_immutable_identity` on `execution_records`. Zero code, models, migrations, APIs, tests, or database objects were created or modified.

---

## 1. Requirement-by-Requirement Verification Verdict

| Requirement | Verdict | Summary |
| --- | :---: | --- |
| **1. Bidirectional resolution timestamp consistency** | **PASS** | `fn_per_sync_with_item()` and `fn_pei_require_resolution_history()` compare all 3 fields (`resolution_outcome`, `evidence_json`/`resolution_evidence_json`, and `created_at`/`resolved_at`) using `IS DISTINCT FROM`. |
| **2. Durable dispatch & invocation uncertainty semantics** | **PASS** | `Tx4a_start` commits `execution_status = 'RUNNING'` and `execution_outcome = 'DISPATCHED'` (non-retryable); crash after `Tx4a_start` transitions to `OUTCOME_UNCERTAIN` / `UNCERTAIN` (non-retryable without proof). |
| **3. `execution_records` identity immutability** | **PASS** | Added `trg_er_immutable_identity` (`BEFORE UPDATE ON execution_records`) locking `id`, `workflow_id`, `plan_id`, `plan_step_id`, `attempt_number`, `idempotency_key`, `tool_name`, `input_payload_hash`, `started_at` while preserving Phase 2/3A updates. |

*(Design-document PASS does not claim PostgreSQL runtime execution; all DDL remains **Proposed — Execution Pending**.)*

---

## 2. Exact Corrected SQL *(Proposed — Execution Pending)*

```sql
-- 1. fn_per_sync_with_item (AFTER INSERT DEFERRABLE INITIALLY DEFERRED ON planning_execution_resolutions)
CREATE OR REPLACE FUNCTION fn_per_sync_with_item()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public
AS $$
DECLARE
    v_item RECORD;
    v_latest_id UUID;
BEGIN
    SELECT id INTO v_latest_id
    FROM planning_execution_resolutions
    WHERE execution_item_id = NEW.execution_item_id
    ORDER BY sequence_number DESC
    LIMIT 1;

    IF v_latest_id IS DISTINCT FROM NEW.id THEN
        RETURN NULL;
    END IF;

    SELECT resolution_outcome, resolution_evidence_json, resolved_at
    INTO v_item
    FROM planning_execution_items
    WHERE id = NEW.execution_item_id
    FOR SHARE;

    IF NOT FOUND
       OR v_item.resolution_outcome IS DISTINCT FROM NEW.resolution_outcome
       OR v_item.resolution_evidence_json IS DISTINCT FROM NEW.evidence_json
       OR v_item.resolved_at IS DISTINCT FROM NEW.created_at
    THEN
        RAISE EXCEPTION 'Resolution event (%) must match materialized fields (including timestamp) on item (%).',
            NEW.id, NEW.execution_item_id USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER trg_per_sync_with_item
AFTER INSERT ON planning_execution_resolutions
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
EXECUTE FUNCTION fn_per_sync_with_item();

-- 2. fn_pei_require_resolution_history (AFTER INSERT OR UPDATE DEFERRABLE INITIALLY DEFERRED ON planning_execution_items)
CREATE OR REPLACE FUNCTION fn_pei_require_resolution_history()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public
AS $$
DECLARE
    v_item RECORD;
    v_latest RECORD;
BEGIN
    SELECT resolution_outcome, resolution_evidence_json, resolved_at
    INTO v_item
    FROM planning_execution_items
    WHERE id = NEW.id;

    IF NOT FOUND OR v_item.resolution_outcome IS NULL THEN
        RETURN NULL;
    END IF;

    SELECT resolution_outcome, evidence_json, created_at
    INTO v_latest
    FROM planning_execution_resolutions
    WHERE execution_item_id = NEW.id
    ORDER BY sequence_number DESC
    LIMIT 1;

    IF NOT FOUND
       OR v_latest.resolution_outcome IS DISTINCT FROM v_item.resolution_outcome
       OR v_latest.evidence_json IS DISTINCT FROM v_item.resolution_evidence_json
       OR v_latest.created_at IS DISTINCT FROM v_item.resolved_at
    THEN
        RAISE EXCEPTION 'Item (%) materialized resolution/timestamp lacks matching planning_execution_resolutions head.',
            NEW.id USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER trg_pei_require_resolution_history
AFTER INSERT OR UPDATE OF resolution_outcome, resolution_evidence_json, resolved_at ON planning_execution_items
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
EXECUTE FUNCTION fn_pei_require_resolution_history();

-- 3. fn_er_immutable_identity (BEFORE UPDATE ON execution_records)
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

---

## 3. Timestamp, Dispatch & Crash Semantics

1. **Timestamp Consistency:** Matching `v_item.resolved_at` and `v_latest.created_at` commits cleanly; any timestamp mismatch or `NULL`/non-`NULL` mismatch raises `SQLSTATE 23514` at deferred constraint checking and rolls back both tables atomically. Multi-event transactions (`seq=1`, `seq=2`) still validate only `seq=2` via `v_latest_id IS DISTINCT FROM NEW.id`.
2. **Conservative Dispatch Boundary (`DISPATCHED` vs. `UNCERTAIN`):**
   - Before `Tx4a_start` commits: `CLAIMED` / `NOT_STARTED` (definitely not started).
   - After `Tx4a_start` commits: `RUNNING` / `DISPATCHED` (`retry_eligible = false`). The system cannot safely assume the tool was not invoked even if a crash occurs before `tool_fn(args)`. No exactly-once external execution guarantee is claimed.
   - Crash after `Tx4a_start` commit (before/during `tool_fn`, or `Tx4b_finish` failure): recovery marks `OUTCOME_UNCERTAIN` / `UNCERTAIN` (`retry_eligible = false`), remaining non-retryable until authoritative proof resolves it as `CONFIRMED_NOT_EXECUTED`.
3. **`execution_records` Identity Immutability:** Phase 2/3A (`executor.py`, `engine.py`) only updates `status`, `output_json`, `error_message`, `finished_at`, and `verification_status`; `trg_er_immutable_identity` blocks direct-SQL `workflow_id` reassignment (`23514`), preserving `trg_er_serialize_with_pei`.

---

## 4. Remaining Limitations

- All proposed DDL and triggers remain **unexecuted against PostgreSQL 16** until implementation approval.
- Three open product decisions (`Task.status` auto-completion, `run()` chunking cap, `REGISTERED_MOCK_TOOLS` scope) remain awaiting human confirmation.

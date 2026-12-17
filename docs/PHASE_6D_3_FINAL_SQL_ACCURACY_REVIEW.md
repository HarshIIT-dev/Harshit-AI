# PAIOS Phase 6D.3 — Final SQL Accuracy & Execution-State Consistency Review

**Status:** Design Only — Awaiting Human Approval (**Proposed DDL, Execution Pending**)  
**Scope:** Verifies accurate PostgreSQL privilege terminology, exact 6-field `Tx4a_start` state tuples across all 5 invocation-boundary scenarios, and line-by-line verbatim SQL for resolution-chain and `execution_records` serialization. Zero code, models, migrations, APIs, tests, or database objects were created or modified.

---

## 1. Requirement-by-Requirement Verification Verdict

| Requirement | Verdict | Notes |
| --- | :---: | --- |
| **1. Accurate PostgreSQL privilege model** | **PASS** | Removed inaccurate `REVOKE ALTER`/`REVOKE DROP` table-privilege wording. Documented `paios_migrator` (table owner) vs `paios_app` (non-owner DML + `REVOKE TRUNCATE, TRIGGER, REFERENCES`) vs `postgres` (superuser). |
| **2. Exact `Tx4a_start` state tuple & 5 boundary scenarios** | **PASS** | Specified exact 6-field tuples before and after `Tx4a_start` commit; item never enters `execution_status = 'OUTCOME_UNCERTAIN'` before crossing the invocation boundary. |
| **3. Verbatim SQL & line-by-line verification** | **PASS** | Reproduced exact SQL for `fn_per_chain_integrity`, `fn_per_sync_with_item`, `fn_pei_require_resolution_history`, `fn_er_serialize_with_pei`, triggers, FKs, and checks; verified multi-event transactions & `READ COMMITTED` behavior. |

*(Design-document PASS does not constitute PostgreSQL runtime proof; all DDL remains unexecuted until implementation approval.)*

---

## 2. Corrected PostgreSQL Privilege Model

| Role | Table Ownership | Granted / Revoked Table Privileges | Can `ALTER TABLE` / `DROP TABLE` / `DISABLE TRIGGER` / `TRUNCATE`? |
| --- | :---: | --- | --- |
| `paios_migrator` | **Yes** (owner of `planning_execution_*`, `execution_records`, etc.) | Full DDL + DML (Alembic migrations only) | **Yes** (table ownership confers `ALTER TABLE`, `DROP TABLE`, `DISABLE TRIGGER`, and `TRUNCATE`) |
| `paios_app` | **No** | `GRANT SELECT, INSERT, UPDATE, DELETE`; `REVOKE TRUNCATE, TRIGGER, REFERENCES` | **No** (`ALTER TABLE`, `DROP TABLE`, and `DISABLE TRIGGER` require table ownership or superuser; `TRUNCATE` is explicitly revoked) |
| `postgres` | N/A | Superuser | **Yes** (trusted infrastructure; can bypass ordinary trigger protections) |

*(Note: `ALTER` and `DROP` are not grantable/revocable PostgreSQL table privileges; they are controlled strictly by table/schema ownership and superuser status.)*

---

## 3. Exact `Tx4a_start` State Tuple & 5 Boundary Scenarios

| Moment / Scenario | `execution_status` | `execution_outcome` | `verification_outcome` | `retry_eligible` | `resolution_outcome` | `resolved_at` |
| --- | --- | --- | --- | :---: | --- | --- |
| **Immediately BEFORE `Tx4a_start` commits** | `CLAIMED` | `NOT_STARTED` | `NOT_RUN` | `false` | `NULL` | `NULL` |
| **Immediately AFTER `Tx4a_start` commits** | `RUNNING` | `DISPATCHED` | `NOT_RUN` | `false` | `NULL` | `NULL` |
| **1. `Tx4a_start` fails before commit** | `CLAIMED` | `NOT_STARTED` | `NOT_RUN` | `false` | `NULL` | `NULL` |
| **2. `Tx4a_start` commits; crash before tool call** | `RUNNING` -> recovery marks `OUTCOME_UNCERTAIN` | `DISPATCHED` -> `UNCERTAIN` | `NOT_RUN` | `false` | `NULL` | `NULL` |
| **3. Tool invoked; crash before result persistence** | `RUNNING` -> recovery marks `OUTCOME_UNCERTAIN` | `DISPATCHED` -> `UNCERTAIN` | `NOT_RUN` | `false` | `NULL` | `NULL` |
| **4. Tool returns & `Tx4b_finish` succeeds** | `VERIFIED` *(or `FAILED` if verif. failed)* | `EXECUTED` | `PASSED` *(or `FAILED`)* | `false` | `NULL` | `NULL` |
| **5. Tool returns; `Tx4b_finish` fails** | `RUNNING` -> recovery marks `OUTCOME_UNCERTAIN` | `DISPATCHED` -> `UNCERTAIN` | `NOT_RUN` | `false` | `NULL` | `NULL` |

*(No retry is permitted whenever `execution_outcome = 'UNCERTAIN'` unless authoritative evidence later resolves the item as `CONFIRMED_NOT_EXECUTED`.)*

---

## 4. Complete Proposed SQL & Line-by-Line Verification *(Proposed — Execution Pending)*

```sql
-- Supporting constraints on planning_execution_items & planning_execution_resolutions:
CONSTRAINT ck_pei_claimed_requires_workflow CHECK (
    execution_status NOT IN ('CLAIMED', 'RUNNING', 'OUTCOME_UNCERTAIN', 'VERIFIED', 'RECONCILED')
    OR workflow_id IS NOT NULL
),
-- Partial unique index on planning_execution_items:
CREATE UNIQUE INDEX uq_planning_exec_items_workflow
    ON planning_execution_items (workflow_id)
    WHERE workflow_id IS NOT NULL;
-- Resolution chain constraints on planning_execution_resolutions:
CONSTRAINT fk_per_item_user FOREIGN KEY (execution_item_id, user_id)
    REFERENCES planning_execution_items(id, user_id) ON DELETE RESTRICT,
CONSTRAINT uq_per_id_item_user UNIQUE (id, execution_item_id, user_id),
CONSTRAINT fk_per_supersedes FOREIGN KEY (supersedes_resolution_id, execution_item_id, user_id)
    REFERENCES planning_execution_resolutions(id, execution_item_id, user_id) ON DELETE RESTRICT,
CONSTRAINT uq_per_supersedes UNIQUE (supersedes_resolution_id),
CONSTRAINT uq_per_item_seq UNIQUE (execution_item_id, sequence_number),
CONSTRAINT ck_per_supersession_consistency CHECK (
    (supersedes_resolution_id IS NULL AND sequence_number = 1)
    OR (supersedes_resolution_id IS NOT NULL AND sequence_number > 1 AND supersession_reason IS NOT NULL)
)

-- 1. fn_per_chain_integrity (BEFORE INSERT ON planning_execution_resolutions)
CREATE OR REPLACE FUNCTION fn_per_chain_integrity()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public
AS $$
DECLARE
    v_prev RECORD;
BEGIN
    PERFORM 1 FROM planning_execution_items WHERE id = NEW.execution_item_id FOR UPDATE;

    SELECT id, sequence_number, resolution_outcome
    INTO v_prev
    FROM planning_execution_resolutions
    WHERE execution_item_id = NEW.execution_item_id
    ORDER BY sequence_number DESC
    LIMIT 1;

    IF NOT FOUND THEN
        IF NEW.sequence_number != 1 OR NEW.supersedes_resolution_id IS NOT NULL THEN
            RAISE EXCEPTION 'First resolution event for item (%) must have sequence_number=1 and NULL predecessor.',
                NEW.execution_item_id USING ERRCODE = '23514';
        END IF;
    ELSE
        IF v_prev.resolution_outcome != 'STILL_UNKNOWN' THEN
            RAISE EXCEPTION 'Cannot supersede finalized resolution (%) on item (%).',
                v_prev.resolution_outcome, NEW.execution_item_id USING ERRCODE = '23514';
        END IF;
        IF NEW.sequence_number != v_prev.sequence_number + 1 OR NEW.supersedes_resolution_id IS DISTINCT FROM v_prev.id THEN
            RAISE EXCEPTION 'Resolution event must have sequence_number=% and supersedes_resolution_id=%.',
                v_prev.sequence_number + 1, v_prev.id USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_per_chain_integrity
BEFORE INSERT ON planning_execution_resolutions
FOR EACH ROW
EXECUTE FUNCTION fn_per_chain_integrity();

-- 2. fn_per_sync_with_item (AFTER INSERT DEFERRABLE INITIALLY DEFERRED ON planning_execution_resolutions)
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
       OR v_item.resolution_evidence_json::text IS DISTINCT FROM NEW.evidence_json::text
       OR v_item.resolved_at IS DISTINCT FROM NEW.created_at
    THEN
        RAISE EXCEPTION 'Resolution event (%) must match materialized fields on item (%).',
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

-- 3. fn_pei_require_resolution_history (AFTER INSERT OR UPDATE DEFERRABLE INITIALLY DEFERRED ON planning_execution_items)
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
       OR v_latest.evidence_json::text IS DISTINCT FROM v_item.resolution_evidence_json::text
       OR v_latest.created_at IS DISTINCT FROM v_item.resolved_at
    THEN
        RAISE EXCEPTION 'Item (%) materialized resolution lacks matching planning_execution_resolutions head.',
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

-- 4. fn_er_serialize_with_pei (AFTER INSERT DEFERRABLE INITIALLY DEFERRED ON execution_records)
CREATE OR REPLACE FUNCTION fn_er_serialize_with_pei()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public
AS $$
DECLARE
    v_pei_status VARCHAR(32);
BEGIN
    SELECT execution_status INTO v_pei_status
    FROM planning_execution_items
    WHERE workflow_id = NEW.workflow_id
    FOR SHARE;

    IF FOUND AND v_pei_status IN ('CLAIMED', 'FAILED', 'CANCELLED') THEN
        RAISE EXCEPTION 'Cannot persist ExecutionRecord for workflow (%) while linked item is %.',
            NEW.workflow_id, v_pei_status USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER trg_er_serialize_with_pei
AFTER INSERT ON execution_records
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
EXECUTE FUNCTION fn_er_serialize_with_pei();
```

### Line-by-Line Verification Notes
- **Multi-event transactions & stale `NEW`:** `fn_per_sync_with_item()` checks `SELECT id INTO v_latest_id ... ORDER BY sequence_number DESC LIMIT 1`, so an earlier `seq=1` (`STILL_UNKNOWN`) event in the same transaction sees `v_latest_id != NEW.id` and returns `NULL`, while `seq=2` validates against the current `v_item`. Likewise, `fn_pei_require_resolution_history()` re-reads `planning_execution_items` (`v_item`) and `planning_execution_resolutions` (`v_latest`) at `COMMIT` rather than trusting stale `NEW`.
- **Concurrent resolution attempts:** `fn_per_chain_integrity()` locks `planning_execution_items FOR UPDATE` before reading `v_prev`, serializing concurrent `INSERT`s; `uq_per_item_seq` and `uq_per_supersedes` prevent branching.
- **`READ COMMITTED` wait behavior in `fn_er_serialize_with_pei()`:** When `Tx A` holds `FOR UPDATE` on `planning_execution_items` (e.g., `CLAIMED -> FAILED` or `cancel()`), `Tx B`'s `SELECT ... FROM planning_execution_items ... FOR SHARE` blocks until `Tx A` commits, then re-reads `Tx A`'s committed `v_pei_status` (`'FAILED'` or `'CANCELLED'`) and aborts `Tx B` (`23514`). Lock order (`batch -> item -> workflow`) is preserved across `cancel()` and `Tx4a_start`.
- **Service-enforced boundaries:** Authentic verification of external `proof_ref` and invoking `Tx4a_start` / `Tx4b_finish` via isolated `session_factory()` transactions remain **service-enforced**.

---

## 5. Remaining Limitations

1. All proposed DDL and triggers remain **unexecuted against PostgreSQL 16** until implementation approval.
2. Table owner (`paios_migrator`) and superuser (`postgres`) can bypass triggers.
3. Three open product decisions (`Task.status` auto-completion, `run()` chunking cap, `REGISTERED_MOCK_TOOLS` scope) remain awaiting human confirmation.

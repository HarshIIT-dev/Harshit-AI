# PAIOS Phase 6D.3 — Final State Constraint and Product Decision Closure

**Status:** Design Only — Awaiting Human Approval  
**Mode:** Strictly Design-Only (zero code, models, migrations, APIs, frontend components, tests, or database objects created or modified; no DDL executed).

---

## 1. Proof That `DISPATCHED` Is Valid at the Database Level

### 1.1 Exact Column Defaults & `CHECK` Constraints (`planning_execution_items`)
Reproduced verbatim from [PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md):

```sql
    execution_status VARCHAR(32) NOT NULL,
    execution_outcome VARCHAR(32) NOT NULL DEFAULT 'NOT_STARTED',
    verification_outcome VARCHAR(32) NOT NULL DEFAULT 'NOT_RUN',
    retry_eligible BOOLEAN NOT NULL DEFAULT false,
    resolution_outcome VARCHAR(32) NULL,
    resolution_evidence_json JSONB NULL,
    resolved_at TIMESTAMPTZ NULL,
```

```sql
    CONSTRAINT ck_pei_status CHECK (execution_status IN (
        'PENDING_ELIGIBILITY', 'BLOCKED', 'SKIPPED', 'WORKFLOW_CREATED',
        'AWAITING_APPROVAL', 'READY', 'CLAIMED', 'RUNNING',
        'OUTCOME_UNCERTAIN', 'VERIFIED', 'FAILED', 'CANCELLED', 'RECONCILED'
    )),
    CONSTRAINT ck_pei_execution_outcome CHECK (execution_outcome IN (
        'NOT_STARTED', 'NOT_EXECUTED', 'DISPATCHED', 'EXECUTED', 'UNCERTAIN'
    )),
    CONSTRAINT ck_pei_verification_outcome CHECK (verification_outcome IN (
        'NOT_RUN', 'PASSED', 'FAILED'
    )),
    CONSTRAINT ck_pei_retry_safety CHECK (
        retry_eligible = (execution_status = 'FAILED' AND execution_outcome = 'NOT_EXECUTED')
    ),
    CONSTRAINT ck_pei_outcome_status_consistency CHECK (
        (execution_status IN ('PENDING_ELIGIBILITY', 'BLOCKED', 'SKIPPED', 'WORKFLOW_CREATED', 'AWAITING_APPROVAL', 'READY', 'CANCELLED', 'CLAIMED')
            AND execution_outcome = 'NOT_STARTED' AND verification_outcome = 'NOT_RUN')
        OR (execution_status = 'RUNNING'
            AND execution_outcome = 'DISPATCHED' AND verification_outcome = 'NOT_RUN')
        OR (execution_status = 'OUTCOME_UNCERTAIN'
            AND execution_outcome = 'UNCERTAIN' AND verification_outcome = 'NOT_RUN')
        OR (execution_status IN ('VERIFIED', 'RECONCILED')
            AND execution_outcome = 'EXECUTED' AND verification_outcome = 'PASSED')
        OR (execution_status = 'FAILED' AND execution_outcome = 'NOT_EXECUTED' AND verification_outcome = 'NOT_RUN')
        OR (execution_status = 'FAILED' AND execution_outcome = 'EXECUTED' AND verification_outcome = 'FAILED')
    ),
    CONSTRAINT ck_pei_resolution_fields CHECK (
        (resolution_outcome IS NULL AND resolved_at IS NULL AND resolution_evidence_json IS NULL)
        OR (resolution_outcome = 'CONFIRMED_NOT_EXECUTED' AND resolved_at IS NOT NULL
            AND resolution_evidence_json IS NOT NULL
            AND jsonb_typeof(resolution_evidence_json) = 'object'
            AND resolution_evidence_json ? 'evidence_type'
            AND resolution_evidence_json ? 'proof_ref'
            AND execution_status = 'FAILED' AND execution_outcome = 'NOT_EXECUTED' AND verification_outcome = 'NOT_RUN')
        OR (resolution_outcome = 'CONFIRMED_EXECUTED' AND resolved_at IS NOT NULL
            AND resolution_evidence_json IS NOT NULL
            AND jsonb_typeof(resolution_evidence_json) = 'object'
            AND resolution_evidence_json ? 'evidence_type'
            AND resolution_evidence_json ? 'proof_ref'
            AND execution_outcome = 'EXECUTED'
            AND ((execution_status IN ('VERIFIED', 'RECONCILED') AND verification_outcome = 'PASSED')
                 OR (execution_status = 'FAILED' AND verification_outcome = 'FAILED')))
        OR (resolution_outcome = 'STILL_UNKNOWN' AND resolved_at IS NOT NULL
            AND resolution_evidence_json IS NOT NULL
            AND jsonb_typeof(resolution_evidence_json) = 'object'
            AND execution_status = 'OUTCOME_UNCERTAIN' AND execution_outcome = 'UNCERTAIN' AND verification_outcome = 'NOT_RUN')
    )
```

### 1.2 Complete `BEFORE INSERT` & `BEFORE UPDATE` State-Tuple Guards
Reproduced verbatim from [PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md):

```sql
-- 0. Legal Initial Item State Guard (BEFORE INSERT)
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

```sql
-- 3. Complete Item State-Tuple Guard (enforced on EVERY UPDATE, even same-status & direct SQL)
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

    -- Legal state-tuple transitions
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

### 1.3 Verification of Allowed Values, INSERT/UPDATE Rejection, and Default Safety
1. **Allowed `execution_outcome` values (`ck_pei_execution_outcome`):** `'NOT_STARTED'`, `'NOT_EXECUTED'`, `'DISPATCHED'`, `'EXECUTED'`, `'UNCERTAIN'`.
2. **`DISPATCHED` Validity:** `ck_pei_outcome_status_consistency` explicitly pairs `execution_status = 'RUNNING'` with `execution_outcome = 'DISPATCHED' AND verification_outcome = 'NOT_RUN'`, and `fn_pei_state_tuple_guard()` explicitly permits `CLAIMED -> RUNNING` with `execution_outcome = 'DISPATCHED'` and `resolution_outcome IS NULL`.
3. **Permitted Tuple Combinations:** Every row must satisfy `ck_pei_outcome_status_consistency`, `ck_pei_retry_safety`, and `ck_pei_resolution_fields` simultaneously:
   - `PENDING_ELIGIBILITY | BLOCKED | SKIPPED | WORKFLOW_CREATED | AWAITING_APPROVAL | READY | CANCELLED | CLAIMED`: `('NOT_STARTED', 'NOT_RUN', false, NULL)`
   - `RUNNING`: `('DISPATCHED', 'NOT_RUN', false, NULL)`
   - `OUTCOME_UNCERTAIN`: `('UNCERTAIN', 'NOT_RUN', false, NULL | 'STILL_UNKNOWN')`
   - `FAILED` (non-executed): `('NOT_EXECUTED', 'NOT_RUN', true, NULL | 'CONFIRMED_NOT_EXECUTED')`
   - `FAILED` (executed, verif. failed): `('EXECUTED', 'FAILED', false, NULL | 'CONFIRMED_EXECUTED')`
   - `VERIFIED | RECONCILED`: `('EXECUTED', 'PASSED', false, NULL | 'CONFIRMED_EXECUTED')`
4. **INSERT & UPDATE Rejection:**
   - **On `INSERT`:** `trg_pei_initial_state_guard` rejects any status other than `PENDING_ELIGIBILITY | BLOCKED | SKIPPED` and requires `('NOT_STARTED', 'NOT_RUN', false, NULL, NULL, NULL)`. Direct `INSERT` of `RUNNING`/`DISPATCHED`, `OUTCOME_UNCERTAIN`/`UNCERTAIN`, `FAILED`, `VERIFIED`, or `RECONCILED` fails with `ERRCODE = '23514'`.
   - **On `UPDATE`:** `trg_pei_state_tuple_guard` + `CHECK` constraints reject any invalid transition or invalid tuple (including direct SQL `UPDATE`s).
5. **Defaults Cannot Make `DISPATCHED` or `UNCERTAIN` Retryable:** Column defaults are `execution_outcome = 'NOT_STARTED'`, `verification_outcome = 'NOT_RUN'`, `retry_eligible = false`. `ck_pei_retry_safety` enforces `retry_eligible = (execution_status = 'FAILED' AND execution_outcome = 'NOT_EXECUTED')` unconditionally—so `DISPATCHED` and `UNCERTAIN` (and `EXECUTED`) can **never** have `retry_eligible = true` under defaults, `INSERT`, or `UPDATE`.

---

## 2. Retry-Safety Transition & Resolution Table

| State / Resolution | `execution_status` | `execution_outcome` | `verification_outcome` | `retry_eligible` | `resolution_outcome` | Allowed Next States | Retry Allowed? |
| --- | --- | --- | --- | :---: | --- | --- | :---: |
| **`CLAIMED / NOT_STARTED`** | `CLAIMED` | `NOT_STARTED` | `NOT_RUN` | `false` | `NULL` | `RUNNING` (`DISPATCHED`), `FAILED` (`NOT_EXECUTED`, only if `0` `ExecutionRecord`s) | **No** (must recover to pre-exec `FAILED` first) |
| **`RUNNING / DISPATCHED`** | `RUNNING` | `DISPATCHED` | `NOT_RUN` | `false` | `NULL` | `VERIFIED` (`EXECUTED`/`PASSED`), `FAILED` (`EXECUTED`/`FAILED`), `OUTCOME_UNCERTAIN` (`UNCERTAIN`) | **No** |
| **`OUTCOME_UNCERTAIN / UNCERTAIN`** | `OUTCOME_UNCERTAIN` | `UNCERTAIN` | `NOT_RUN` | `false` | `NULL` | `OUTCOME_UNCERTAIN` (`STILL_UNKNOWN`), `FAILED` (`CONFIRMED_NOT_EXECUTED`), `VERIFIED` (`CONFIRMED_EXECUTED`), `FAILED` (`CONFIRMED_EXECUTED` w/ verif. fail) | **Never** |
| **`STILL_UNKNOWN`** | `OUTCOME_UNCERTAIN` | `UNCERTAIN` | `NOT_RUN` | `false` | `STILL_UNKNOWN` | `OUTCOME_UNCERTAIN` (`STILL_UNKNOWN`), `FAILED` (`CONFIRMED_NOT_EXECUTED`), `VERIFIED` (`CONFIRMED_EXECUTED`), `FAILED` (`CONFIRMED_EXECUTED` w/ verif. fail) | **Never** |
| **`CONFIRMED_NOT_EXECUTED`** | `FAILED` | `NOT_EXECUTED` | `NOT_RUN` | `true` | `CONFIRMED_NOT_EXECUTED` | *(terminal on this item; `retry()` creates new batch + item `attempt + 1`)* | **Yes** (new batch, once via `uq_pei_retried_from_item`) |
| **`CONFIRMED_EXECUTED` (verif. passed)** | `VERIFIED` | `EXECUTED` | `PASSED` | `false` | `CONFIRMED_EXECUTED` | `RECONCILED` | **Never** |
| **`CONFIRMED_EXECUTED` (verif. failed)** | `FAILED` | `EXECUTED` | `FAILED` | `false` | `CONFIRMED_EXECUTED` | *(terminal)* | **Never** |
| **`FAILED` (pre-`Tx4a_start`)** | `FAILED` | `NOT_EXECUTED` | `NOT_RUN` | `true` | `NULL` | *(terminal on this item; `retry()` creates new batch + item `attempt + 1`)* | **Yes** (new batch, once via `uq_pei_retried_from_item`) |
| **`FAILED` (post-exec / verif. failed)** | `FAILED` | `EXECUTED` | `FAILED` | `false` | `NULL` \| `CONFIRMED_EXECUTED` | *(terminal)* | **Never** |
| **`VERIFIED`** | `VERIFIED` | `EXECUTED` | `PASSED` | `false` | `NULL` \| `CONFIRMED_EXECUTED` | `RECONCILED` | **Never** |
| **`RECONCILED`** | `RECONCILED` | `EXECUTED` | `PASSED` | `false` | `NULL` \| `CONFIRMED_EXECUTED` | *(terminal)* | **Never** |

---

## 3. Closed Product Decisions (Approved Design Constraints)

1. **Task Completion Policy — Never Auto-Complete `Task` on Tool Return:**
   - Tool execution (`execute_approved_workflow()`), independent verification (`VerificationRecord`), milestone evidence reconciliation (`submit_milestone_evidence()` -> `evidence_status = 'ready_for_review'`), and `Task` / `GoalMilestone` completion remain strictly distinct operations.
   - Neither `run()` nor `reconcile` ever automatically sets `Task.status = 'completed'` or `GoalMilestone.status = 'completed'`.
2. **Execution Chunking — Bounded Synchronous Chunks (No Background Workers):**
   - `POST /api/v1/planning/executions/{batch_id}/run` executes synchronously in bounded chunks governed by `max_items` (`1..10`, default `5`) and a bounded chunk duration budget.
   - **Per-Item Commit & Lock Discipline:** Each item commits between phases (`Tx3` claim -> `Tx4a_start` dispatch -> `tool_fn(args)` with **zero DB transactions or row locks held** -> `Tx4b_finish` commit).
   - **Chunk Resumption:** When `max_items` or the chunk duration budget is reached with remaining `READY` items, the batch stays `RUNNING` (`has_more_items = true`, `next_ready_item_id`), and the client resumes with another explicit `POST /api/v1/planning/executions/{batch_id}/run` call. No background worker or async queue is introduced or claimed in Phase 6D.3.
   - **Inter-Chunk Cancellation:** Calling `POST /api/v1/planning/executions/{batch_id}/cancel` between chunks transitions `RUNNING -> CANCELLING` (or `CANCELLED` if zero items executed/dispatched/remained uncertain), cancels unstarted `READY` items, revokes pending `A2` approvals, and prevents any subsequent `run()` chunk from claiming remaining items.
3. **Tool Scope — `REGISTERED_MOCK_TOOLS` Only:**
   - Phase 6D.3 is strictly limited to `REGISTERED_MOCK_TOOLS` (`research.mock_search`, `workspace.mock_list`, `task.mock_create_or_update`, `artifact.mock_create`). External HTTP, shell, filesystem-outside-sandbox, browser, email, and payment tools are deferred to Phase 6E/7.

---

## 4. Remaining Limitations

- **External Provider Evidence Lookup:** External-tool `CONFIRMED_NOT_EXECUTED` / `CONFIRMED_EXECUTED` evidence verification relies on future Phase 6E/7 provider lookup adapters; in Phase 6D.3, only DB-backed `ExecutionRecord` / `VerificationRecord` evidence exists for `REGISTERED_MOCK_TOOLS`.
- **Synchronous Request Latency:** Large batches require explicit multi-chunk `POST .../run` calls until Phase 6E introduces background execution workers.

---

## 5. Requirement Closure Checklist

| Requirement | Status | Reference |
| --- | :---: | --- |
| Prove `DISPATCHED` valid at DB level with complete un-abbreviated SQL | **PASS** | §1 above & [PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md) |
| Prove INSERT/UPDATE rejection & default retry safety | **PASS** | §1.2–1.3 (`trg_pei_initial_state_guard`, `trg_pei_state_tuple_guard`, `ck_pei_retry_safety`) |
| Complete retry-safety transition table (`CLAIMED/NOT_STARTED` .. `RECONCILED`) | **PASS** | §2 above |
| Close product decision 1: Never auto-complete `Task` on tool return | **PASS** | §3.1; updated Architecture, API, State Machine, Security, Test Strategy, Retry Review |
| Close product decision 2: Bounded chunked execution, resumption, inter-chunk cancel, no background workers | **PASS** | §3.2; updated Architecture, API, State Machine, Security, Test Strategy, Retry Review |
| Close product decision 3: `REGISTERED_MOCK_TOOLS` only | **PASS** | §3.3; updated Architecture, API, Security, Test Strategy, Retry Review |
| Keep status **Design Only — Awaiting Human Approval**; zero code/migration/DB edits | **PASS** | Header, `IMPLEMENTATION_STATUS.md`, `PHASE_6_ROADMAP.md` |

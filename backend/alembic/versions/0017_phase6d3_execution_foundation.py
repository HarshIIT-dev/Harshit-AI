"""Phase 6D.3 Stage 1: Planning-to-Execution database foundation and integrity triggers.

Revision ID: 0017_phase6d3_execution
Revises: 0016_phase6d2_2_id_immutability
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017_phase6d3_execution"
down_revision: str | Sequence[str] | None = "0016_phase6d2_2_id_immutability"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_PG_TABLES_DDL = """
ALTER TABLE planning_plan_items
    ADD CONSTRAINT uq_planning_items_id_plan_user UNIQUE (id, plan_id, user_id);

CREATE TABLE planning_execution_batches (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    planning_plan_id UUID NOT NULL,
    planning_plan_version INTEGER NOT NULL,
    source_state_hash VARCHAR(64) NOT NULL,
    retry_of_batch_id UUID NULL,
    status VARCHAR(32) NOT NULL,
    active_chunk_token UUID NULL,
    chunk_owner_id VARCHAR(128) NULL,
    chunk_lease_acquired_at TIMESTAMPTZ NULL,
    chunk_lease_expires_at TIMESTAMPTZ NULL,
    idempotency_key VARCHAR(128) NOT NULL,
    total_items INTEGER NOT NULL CONSTRAINT ck_peb_total_items_nonneg CHECK (total_items >= 0),
    eligible_items INTEGER NOT NULL CONSTRAINT ck_peb_eligible_items_nonneg CHECK (eligible_items >= 0),
    blocked_items INTEGER NOT NULL CONSTRAINT ck_peb_blocked_items_nonneg CHECK (blocked_items >= 0),
    failure_reason TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_peb_plan_user FOREIGN KEY (planning_plan_id, user_id)
        REFERENCES planning_plans(id, user_id) ON DELETE RESTRICT,
    CONSTRAINT fk_peb_retry_batch_plan_user FOREIGN KEY (retry_of_batch_id, planning_plan_id, user_id)
        REFERENCES planning_execution_batches(id, planning_plan_id, user_id) ON DELETE RESTRICT,
    CONSTRAINT uq_planning_exec_batches_id_user UNIQUE (id, user_id),
    CONSTRAINT uq_planning_exec_batches_id_plan_user UNIQUE (id, planning_plan_id, user_id),
    CONSTRAINT uq_planning_exec_batches_user_idem UNIQUE (user_id, idempotency_key),
    CONSTRAINT ck_peb_status CHECK (status IN (
        'PREPARED', 'AWAITING_AUTHORIZATION', 'AUTHORIZED', 'RUNNING',
        'CANCELLING', 'PARTIAL_SUCCESS', 'SUCCEEDED', 'FAILED',
        'CANCELLED', 'SUPERSEDED_BLOCKED', 'EXPIRED'
    )),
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
);

CREATE INDEX ix_peb_user_status ON planning_execution_batches (user_id, status);

CREATE TABLE planning_execution_items (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    batch_id UUID NOT NULL,
    planning_plan_id UUID NOT NULL,
    planning_plan_item_id UUID NOT NULL,
    retried_from_item_id UUID NULL,
    task_id UUID NULL,
    goal_id UUID NULL,
    milestone_id UUID NULL,
    workflow_id UUID NULL,
    execution_status VARCHAR(32) NOT NULL,
    execution_outcome VARCHAR(32) NOT NULL DEFAULT 'NOT_STARTED',
    verification_outcome VARCHAR(32) NOT NULL DEFAULT 'NOT_RUN',
    retry_eligible BOOLEAN NOT NULL DEFAULT false,
    resolution_outcome VARCHAR(32) NULL,
    resolution_evidence_json JSONB NULL,
    resolved_at TIMESTAMPTZ NULL,
    attempt_number INTEGER NOT NULL DEFAULT 1 CONSTRAINT ck_pei_attempt_number_positive CHECK (attempt_number >= 1),
    idempotency_key VARCHAR(128) NOT NULL UNIQUE,
    evidence_submitted BOOLEAN NOT NULL DEFAULT false,
    evidence_reference VARCHAR(256) NULL,
    progress_reconciled_at TIMESTAMPTZ NULL,
    blocker_reason TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_pei_batch_plan_user FOREIGN KEY (batch_id, planning_plan_id, user_id)
        REFERENCES planning_execution_batches(id, planning_plan_id, user_id) ON DELETE RESTRICT,
    CONSTRAINT fk_pei_plan_item_plan_user FOREIGN KEY (planning_plan_item_id, planning_plan_id, user_id)
        REFERENCES planning_plan_items(id, plan_id, user_id) ON DELETE RESTRICT,
    CONSTRAINT fk_pei_retry_item_lineage FOREIGN KEY (retried_from_item_id, planning_plan_item_id, planning_plan_id, user_id)
        REFERENCES planning_execution_items(id, planning_plan_item_id, planning_plan_id, user_id) ON DELETE RESTRICT,
    CONSTRAINT fk_pei_task_user FOREIGN KEY (task_id, user_id)
        REFERENCES tasks(id, user_id) ON DELETE SET NULL (task_id),
    CONSTRAINT fk_pei_goal_user FOREIGN KEY (goal_id, user_id)
        REFERENCES goals(id, user_id) ON DELETE SET NULL (goal_id),
    CONSTRAINT fk_pei_milestone_goal_user FOREIGN KEY (milestone_id, goal_id, user_id)
        REFERENCES goal_milestones(id, goal_id, user_id) ON DELETE SET NULL (milestone_id),
    CONSTRAINT fk_pei_workflow_user FOREIGN KEY (workflow_id, user_id)
        REFERENCES workflows(id, user_id) ON DELETE RESTRICT,
    CONSTRAINT uq_pei_id_user UNIQUE (id, user_id),
    CONSTRAINT uq_pei_lineage_target UNIQUE (id, planning_plan_item_id, planning_plan_id, user_id),
    CONSTRAINT uq_pei_retried_from_item UNIQUE (retried_from_item_id),
    CONSTRAINT uq_planning_exec_items_plan_item_attempt UNIQUE (planning_plan_item_id, attempt_number),
    CONSTRAINT ck_pei_milestone_requires_goal CHECK (milestone_id IS NULL OR goal_id IS NOT NULL),
    CONSTRAINT ck_pei_claimed_requires_workflow CHECK (
        execution_status NOT IN ('CLAIMED', 'RUNNING', 'OUTCOME_UNCERTAIN', 'VERIFIED', 'RECONCILED')
        OR workflow_id IS NOT NULL
    ),
    CONSTRAINT ck_pei_retry_attempt_match CHECK (
        (retried_from_item_id IS NULL AND attempt_number = 1)
        OR (retried_from_item_id IS NOT NULL AND attempt_number > 1)
    ),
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
);

CREATE UNIQUE INDEX uq_planning_exec_items_active_plan_item
    ON planning_execution_items (planning_plan_item_id)
    WHERE execution_status NOT IN ('CANCELLED', 'FAILED', 'BLOCKED', 'SKIPPED');

CREATE UNIQUE INDEX uq_planning_exec_items_workflow
    ON planning_execution_items (workflow_id)
    WHERE workflow_id IS NOT NULL;

CREATE TABLE planning_execution_resolutions (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    execution_item_id UUID NOT NULL,
    sequence_number INTEGER NOT NULL CONSTRAINT ck_per_sequence_positive CHECK (sequence_number >= 1),
    resolution_outcome VARCHAR(32) NOT NULL CONSTRAINT ck_per_resolution_outcome CHECK (resolution_outcome IN (
        'STILL_UNKNOWN', 'CONFIRMED_NOT_EXECUTED', 'CONFIRMED_EXECUTED'
    )),
    evidence_type VARCHAR(64) NOT NULL,
    proof_ref VARCHAR(256) NOT NULL,
    evidence_json JSONB NOT NULL,
    actor_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    supersedes_resolution_id UUID NULL,
    supersession_reason TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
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
);
"""

_PG_TRIGGERS_DDL = """
-- 1. Append-only protection on planning_execution_resolutions
CREATE OR REPLACE FUNCTION fn_per_immutable()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public
AS $$
BEGIN
    RAISE EXCEPTION 'planning_execution_resolutions records are strictly append-only.'
        USING ERRCODE = '23514';
END;
$$;

CREATE TRIGGER trg_per_immutable
BEFORE UPDATE OR DELETE ON planning_execution_resolutions
FOR EACH ROW
EXECUTE FUNCTION fn_per_immutable();

-- 2. Consecutive resolution-chain integrity (serializes on parent item)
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

-- 3. Bidirectional deferred sync between planning_execution_resolutions and planning_execution_items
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

-- 4. Legal Initial Item State Guard (BEFORE INSERT)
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

-- 5. Atomic Goal Deletion Cleanup (clears both goal_id and milestone_id before RI triggers fire)
CREATE OR REPLACE FUNCTION fn_goals_clear_pei_refs()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public
AS $$
BEGIN
    UPDATE planning_execution_items
    SET goal_id = NULL, milestone_id = NULL, updated_at = now()
    WHERE goal_id = OLD.id AND user_id = OLD.user_id;
    RETURN OLD;
END;
$$;

CREATE TRIGGER trg_goals_clear_pei_refs
BEFORE DELETE ON goals
FOR EACH ROW
EXECUTE FUNCTION fn_goals_clear_pei_refs();

-- 6. Immutable Batch Snapshot Counters & Provenance
CREATE OR REPLACE FUNCTION fn_peb_immutable_snapshots()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public
AS $$
BEGIN
    IF NEW.user_id != OLD.user_id
       OR NEW.planning_plan_id != OLD.planning_plan_id
       OR NEW.planning_plan_version != OLD.planning_plan_version
       OR NEW.source_state_hash != OLD.source_state_hash
       OR NEW.retry_of_batch_id IS DISTINCT FROM OLD.retry_of_batch_id
       OR NEW.total_items != OLD.total_items
       OR NEW.eligible_items != OLD.eligible_items
       OR NEW.blocked_items != OLD.blocked_items
    THEN
        RAISE EXCEPTION 'Historical planning_execution_batches snapshot fields are immutable.'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_peb_immutable_snapshots
BEFORE UPDATE ON planning_execution_batches
FOR EACH ROW
EXECUTE FUNCTION fn_peb_immutable_snapshots();

-- 7. Complete Item State-Tuple Guard (BEFORE UPDATE)
CREATE OR REPLACE FUNCTION fn_pei_state_tuple_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public
AS $$
DECLARE
    v_tuple_unchanged BOOLEAN;
BEGIN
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

    IF (OLD.execution_status = 'PENDING_ELIGIBILITY' AND NEW.execution_status IN ('BLOCKED', 'SKIPPED', 'WORKFLOW_CREATED', 'CANCELLED') AND NEW.resolution_outcome IS NULL)
       OR (OLD.execution_status IN ('BLOCKED', 'SKIPPED') AND NEW.execution_status = 'CANCELLED' AND NEW.resolution_outcome IS NULL)
       OR (OLD.execution_status = 'WORKFLOW_CREATED' AND NEW.execution_status IN ('AWAITING_APPROVAL', 'READY', 'BLOCKED', 'CANCELLED') AND NEW.resolution_outcome IS NULL)
       OR (OLD.execution_status = 'AWAITING_APPROVAL' AND NEW.execution_status IN ('READY', 'CANCELLED', 'FAILED') AND NEW.resolution_outcome IS NULL)
       OR (OLD.execution_status = 'READY' AND NEW.execution_status IN ('CLAIMED', 'BLOCKED', 'CANCELLED') AND NEW.resolution_outcome IS NULL)
       OR (OLD.execution_status = 'CLAIMED' AND NEW.execution_status = 'RUNNING' AND NEW.execution_outcome = 'DISPATCHED' AND NEW.resolution_outcome IS NULL)
       OR (OLD.execution_status = 'CLAIMED' AND NEW.execution_status = 'FAILED' AND NEW.execution_outcome = 'NOT_EXECUTED' AND NEW.retry_eligible = true AND NEW.resolution_outcome IS NULL)
       OR (OLD.execution_status = 'RUNNING' AND NEW.execution_status IN ('VERIFIED', 'FAILED', 'OUTCOME_UNCERTAIN') AND NEW.resolution_outcome IS NULL)
       OR (OLD.execution_status = 'VERIFIED' AND NEW.execution_status = 'RECONCILED' AND NEW.resolution_outcome IS NOT DISTINCT FROM OLD.resolution_outcome)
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

-- 8. Deferred Retry-Lineage Guard
CREATE OR REPLACE FUNCTION fn_pei_retry_lineage_check()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public
AS $$
DECLARE
    v_curr RECORD;
    v_src RECORD;
    v_batch_retry_of UUID;
BEGIN
    SELECT retried_from_item_id, batch_id, attempt_number
    INTO v_curr
    FROM planning_execution_items
    WHERE id = NEW.id;

    IF NOT FOUND OR v_curr.retried_from_item_id IS NULL THEN
        RETURN NULL;
    END IF;

    SELECT retry_of_batch_id INTO v_batch_retry_of
    FROM planning_execution_batches
    WHERE id = v_curr.batch_id
    FOR SHARE;

    SELECT batch_id, attempt_number, execution_status, execution_outcome, retry_eligible
    INTO v_src
    FROM planning_execution_items
    WHERE id = v_curr.retried_from_item_id
    FOR SHARE;

    IF v_batch_retry_of IS DISTINCT FROM v_src.batch_id THEN
        RAISE EXCEPTION 'Retry item batch (%) retry_of_batch_id (%) must match source item batch (%).',
            v_curr.batch_id, v_batch_retry_of, v_src.batch_id USING ERRCODE = '23514';
    END IF;

    IF v_curr.attempt_number != v_src.attempt_number + 1 THEN
        RAISE EXCEPTION 'Retry attempt_number (%) must equal source attempt_number + 1 (%).',
            v_curr.attempt_number, v_src.attempt_number + 1 USING ERRCODE = '23514';
    END IF;

    IF NOT (v_src.execution_status = 'FAILED' AND v_src.execution_outcome = 'NOT_EXECUTED' AND v_src.retry_eligible) THEN
        RAISE EXCEPTION 'Source item (%) is not retry-eligible.', v_curr.retried_from_item_id
            USING ERRCODE = '23514';
    END IF;

    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER trg_pei_retry_lineage_check
AFTER INSERT ON planning_execution_items
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
EXECUTE FUNCTION fn_pei_retry_lineage_check();

-- 9. Deferred Batch Terminal-State Guards
CREATE OR REPLACE FUNCTION fn_peb_terminal_no_active_items()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public
AS $$
DECLARE
    v_batch_status VARCHAR(32);
BEGIN
    SELECT status INTO v_batch_status
    FROM planning_execution_batches
    WHERE id = NEW.id;

    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    IF v_batch_status IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'SUPERSEDED_BLOCKED', 'EXPIRED', 'PARTIAL_SUCCESS') THEN
        IF EXISTS (
            SELECT 1 FROM planning_execution_items
            WHERE batch_id = NEW.id
              AND execution_status IN ('CLAIMED', 'RUNNING', 'OUTCOME_UNCERTAIN')
        ) THEN
            RAISE EXCEPTION 'Batch (%) cannot be % while items remain CLAIMED, RUNNING, or OUTCOME_UNCERTAIN.',
                NEW.id, v_batch_status USING ERRCODE = '23514';
        END IF;

        IF v_batch_status = 'CANCELLED' AND EXISTS (
            SELECT 1 FROM planning_execution_items
            WHERE batch_id = NEW.id
              AND (execution_status IN ('VERIFIED', 'RECONCILED') OR execution_outcome = 'EXECUTED')
        ) THEN
            RAISE EXCEPTION 'Batch (%) cannot be CANCELLED when items are VERIFIED, RECONCILED, or EXECUTED.',
                NEW.id USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER trg_peb_terminal_no_active_items
AFTER INSERT OR UPDATE OF status ON planning_execution_batches
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
EXECUTE FUNCTION fn_peb_terminal_no_active_items();

CREATE OR REPLACE FUNCTION fn_pei_block_active_in_terminal_batch()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public
AS $$
DECLARE
    v_item RECORD;
    v_batch_status VARCHAR(32);
BEGIN
    SELECT batch_id, execution_status, execution_outcome
    INTO v_item
    FROM planning_execution_items
    WHERE id = NEW.id;

    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    SELECT status INTO v_batch_status
    FROM planning_execution_batches
    WHERE id = v_item.batch_id
    FOR SHARE;

    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    IF v_batch_status IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'SUPERSEDED_BLOCKED', 'EXPIRED', 'PARTIAL_SUCCESS') THEN
        IF v_item.execution_status IN ('CLAIMED', 'RUNNING', 'OUTCOME_UNCERTAIN') THEN
            RAISE EXCEPTION 'Item (%) cannot be % inside final/terminal batch (%).',
                NEW.id, v_item.execution_status, v_item.batch_id USING ERRCODE = '23514';
        END IF;
        IF v_batch_status = 'CANCELLED' AND (v_item.execution_status IN ('VERIFIED', 'RECONCILED') OR v_item.execution_outcome = 'EXECUTED') THEN
            RAISE EXCEPTION 'Item (%) cannot be %/% inside CANCELLED batch (%).',
                NEW.id, v_item.execution_status, v_item.execution_outcome, v_item.batch_id USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER trg_pei_block_active_in_terminal_batch
AFTER INSERT OR UPDATE OF execution_status, execution_outcome ON planning_execution_items
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
EXECUTE FUNCTION fn_pei_block_active_in_terminal_batch();

-- 10. Serialize ExecutionRecord insertion against CLAIMED / FAILED / CANCELLED items
-- (No-op for Phase 2/3A workflows not linked to planning_execution_items)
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

-- 11. Protect ExecutionRecord identity fields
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
"""

_PG_DOWNGRADE_DDL = """
DROP TRIGGER IF EXISTS trg_er_immutable_identity ON execution_records;
DROP TRIGGER IF EXISTS trg_er_serialize_with_pei ON execution_records;
DROP TRIGGER IF EXISTS trg_pei_block_active_in_terminal_batch ON planning_execution_items;
DROP TRIGGER IF EXISTS trg_peb_terminal_no_active_items ON planning_execution_batches;
DROP TRIGGER IF EXISTS trg_pei_retry_lineage_check ON planning_execution_items;
DROP TRIGGER IF EXISTS trg_pei_state_tuple_guard ON planning_execution_items;
DROP TRIGGER IF EXISTS trg_peb_immutable_snapshots ON planning_execution_batches;
DROP TRIGGER IF EXISTS trg_goals_clear_pei_refs ON goals;
DROP TRIGGER IF EXISTS trg_pei_initial_state_guard ON planning_execution_items;
DROP TRIGGER IF EXISTS trg_pei_require_resolution_history ON planning_execution_items;
DROP TRIGGER IF EXISTS trg_per_sync_with_item ON planning_execution_resolutions;
DROP TRIGGER IF EXISTS trg_per_chain_integrity ON planning_execution_resolutions;
DROP TRIGGER IF EXISTS trg_per_immutable ON planning_execution_resolutions;

DROP FUNCTION IF EXISTS fn_er_immutable_identity();
DROP FUNCTION IF EXISTS fn_er_serialize_with_pei();
DROP FUNCTION IF EXISTS fn_pei_block_active_in_terminal_batch();
DROP FUNCTION IF EXISTS fn_peb_terminal_no_active_items();
DROP FUNCTION IF EXISTS fn_pei_retry_lineage_check();
DROP FUNCTION IF EXISTS fn_pei_state_tuple_guard();
DROP FUNCTION IF EXISTS fn_peb_immutable_snapshots();
DROP FUNCTION IF EXISTS fn_goals_clear_pei_refs();
DROP FUNCTION IF EXISTS fn_pei_initial_state_guard();
DROP FUNCTION IF EXISTS fn_pei_require_resolution_history();
DROP FUNCTION IF EXISTS fn_per_sync_with_item();
DROP FUNCTION IF EXISTS fn_per_chain_integrity();
DROP FUNCTION IF EXISTS fn_per_immutable();

DROP TABLE IF EXISTS planning_execution_resolutions;
DROP TABLE IF EXISTS planning_execution_items;
DROP TABLE IF EXISTS planning_execution_batches;

ALTER TABLE planning_plan_items
    DROP CONSTRAINT IF EXISTS uq_planning_items_id_plan_user;
"""


def upgrade() -> None:
    """Create Phase 6D.3 bridge tables, constraints, indexes, and PostgreSQL triggers."""
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(sa.text(_PG_TABLES_DDL))
    op.execute(sa.text(_PG_TRIGGERS_DDL))


def downgrade() -> None:
    """Remove Phase 6D.3 triggers, functions, tables, and supporting constraint cleanly."""
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(sa.text(_PG_DOWNGRADE_DDL))

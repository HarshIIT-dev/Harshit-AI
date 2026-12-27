"""Phase 6D.3 Stage 2: Lease-fenced claiming, Tx4a/Tx4b, recovery, resolution, and chunk runner."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    ApprovalRequest,
    ExecutionRecord,
    Plan,
    PlanningExecutionBatch,
    PlanningExecutionItem,
    PlanningExecutionResolution,
    PlanStep,
    User,
    VerificationRecord,
    Workflow,
)
from app.orchestration.approvals import ApprovalValidationError, verify_and_consume_approval
from app.orchestration.executor import _MOCK_TOOL_REGISTRY
from app.orchestration.plan_validator import REGISTERED_MOCK_TOOLS, TOOL_MANIFESTS
from app.orchestration.policy import evaluate_step_policy, validate_approval_for_step
from app.orchestration.state_machine import WorkflowState, transition_workflow
from app.services.audit import record_audit_event
from app.services.planning_execution_errors import (
    ACTIVE_OR_UNCERTAIN_ITEM_STATES,
    CHUNK_LEASE_TTL_SECONDS,
    DEFAULT_CHUNK_ITEMS,
    MAX_CHUNK_ITEMS,
    PRE_CLAIM_CANCELABLE_ITEM_STATES,
    TERMINAL_BATCH_STATES,
    ChunkRunResult,
    DispatchedStepContext,
    ExecutionAuthorizationError,
    ExecutionConflictError,
    ExecutionLeaseError,
    ExecutionNotFoundError,
    ExecutionValidationError,
)
from app.services.planning_execution_prep import _require_fresh_approved_plan
from app.services.planning_service import _as_utc, _lock_input_fence


def _is_pg(db: Session) -> bool:
    return db.bind is not None and db.bind.dialect.name == "postgresql"


def _clear_batch_lease(batch: PlanningExecutionBatch) -> None:
    batch.active_chunk_token = None
    batch.chunk_owner_id = None
    batch.chunk_lease_acquired_at = None
    batch.chunk_lease_expires_at = None


def invoke_registered_mock_tool(
    tool_name: str,
    args: dict[str, Any],
    *,
    timeout_seconds: float = 5.0,
) -> tuple[dict[str, Any] | None, str | None, bool]:
    """Execute a registered mock tool completely outside any database session or lock.

    Returns (output_json, error_message, timed_out).
    """
    if tool_name not in REGISTERED_MOCK_TOOLS or tool_name not in TOOL_MANIFESTS:
        raise ExecutionAuthorizationError(
            f"Tool '{tool_name}' is not in the authoritative registered mock tool manifest."
        )
    tool_fn = _MOCK_TOOL_REGISTRY.get(tool_name)
    if tool_fn is None:
        raise ExecutionAuthorizationError(f"Tool '{tool_name}' has no registered implementation.")

    if args.get("simulate_timeout"):
        return None, f"Tool '{tool_name}' exceeded {timeout_seconds}s timeout.", True

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(tool_fn, dict(args))
            output = future.result(timeout=timeout_seconds)
        return output, None, False
    except FuturesTimeoutError:
        return None, f"Tool '{tool_name}' exceeded {timeout_seconds}s timeout.", True
    except Exception as exc:
        return None, str(exc), False


def aggregate_batch_status(
    db: Session,
    *,
    batch: PlanningExecutionBatch,
) -> str:
    """Deterministically compute and apply PlanningExecutionBatch.status from persisted items."""
    if batch.status in TERMINAL_BATCH_STATES:
        return batch.status

    items = list(
        db.scalars(
            select(PlanningExecutionItem)
            .where(PlanningExecutionItem.batch_id == batch.id)
            .order_by(PlanningExecutionItem.id)
        ).all()
    )
    if any(i.execution_status in ACTIVE_OR_UNCERTAIN_ITEM_STATES for i in items):
        return batch.status

    if batch.status != "CANCELLING" and any(
        i.execution_status
        in ("PENDING_ELIGIBILITY", "WORKFLOW_CREATED", "AWAITING_APPROVAL", "READY")
        for i in items
    ):
        return batch.status

    verified_count = sum(1 for i in items if i.execution_status in ("VERIFIED", "RECONCILED"))
    failed_count = sum(1 for i in items if i.execution_status == "FAILED")
    blocked_skipped_cancelled = sum(
        1 for i in items if i.execution_status in ("BLOCKED", "SKIPPED", "CANCELLED")
    )

    if verified_count > 0 and failed_count == 0 and blocked_skipped_cancelled == 0:
        batch.status = "SUCCEEDED"
    elif verified_count > 0:
        batch.status = "PARTIAL_SUCCESS"
    elif failed_count > 0:
        batch.status = "FAILED"
    else:
        batch.status = "CANCELLED"

    _clear_batch_lease(batch)
    return batch.status


def claim_next_ready_item(
    session_factory: sessionmaker[Session],
    *,
    user: User,
    batch_id: uuid.UUID,
    chunk_token: uuid.UUID,
    runner_id: str,
    lease_ttl_seconds: int = CHUNK_LEASE_TTL_SECONDS,
) -> uuid.UUID | None:
    """Tx3: Lease-fenced item claim.

    Lock order: planning_input_fences -> planning_plans -> planning_execution_batches
    -> planning_execution_items.
    Commits CLAIMED before any tool execution.
    """
    if not runner_id.strip():
        raise ExecutionValidationError("runner_id is required.")

    db = session_factory()
    try:
        _lock_input_fence(db, user_id=user.id)

        batch_stmt = select(PlanningExecutionBatch).where(
            PlanningExecutionBatch.id == batch_id,
            PlanningExecutionBatch.user_id == user.id,
        )
        if _is_pg(db):
            batch_stmt = batch_stmt.with_for_update()
        batch = db.scalar(batch_stmt)
        if batch is None:
            raise ExecutionNotFoundError("Execution batch not found.")

        if batch.status in TERMINAL_BATCH_STATES or batch.status == "CANCELLING":
            raise ExecutionConflictError(
                f"Cannot claim items for batch in status '{batch.status}'."
            )
        if batch.status not in ("AUTHORIZED", "RUNNING"):
            raise ExecutionConflictError(
                f"Batch must be AUTHORIZED or RUNNING to claim items (status={batch.status})."
            )

        now = datetime.now(UTC)
        if batch.active_chunk_token is None:
            batch.active_chunk_token = chunk_token
            batch.chunk_owner_id = runner_id
            batch.chunk_lease_acquired_at = now
            batch.chunk_lease_expires_at = now + timedelta(seconds=lease_ttl_seconds)
            if batch.status == "AUTHORIZED":
                batch.status = "RUNNING"
        else:
            exp = _as_utc(batch.chunk_lease_expires_at) if batch.chunk_lease_expires_at else now
            if (
                batch.active_chunk_token != chunk_token
                or batch.chunk_owner_id != runner_id
                or exp <= now
            ):
                raise ExecutionLeaseError(
                    "Batch chunk lease is held by another runner or has expired."
                )
            batch.chunk_lease_expires_at = now + timedelta(seconds=lease_ttl_seconds)

        try:
            plan = _require_fresh_approved_plan(
                db, user=user, proposal_id=batch.planning_plan_id, now=now
            )
            stale_mid_batch = plan.source_state_hash != batch.source_state_hash
        except ExecutionConflictError:
            stale_mid_batch = True

        items_stmt = (
            select(PlanningExecutionItem)
            .where(PlanningExecutionItem.batch_id == batch.id)
            .order_by(PlanningExecutionItem.created_at, PlanningExecutionItem.id)
        )
        if _is_pg(db):
            items_stmt = items_stmt.with_for_update()
        items = list(db.scalars(items_stmt).all())

        if stale_mid_batch:
            for item in items:
                if item.execution_status in PRE_CLAIM_CANCELABLE_ITEM_STATES:
                    item.execution_status = "CANCELLED"
                    item.blocker_reason = "Planning proposal became stale or superseded."
            has_verified = any(i.execution_status in ("VERIFIED", "RECONCILED") for i in items)
            has_active = any(i.execution_status in ACTIVE_OR_UNCERTAIN_ITEM_STATES for i in items)
            if not has_active:
                batch.status = "PARTIAL_SUCCESS" if has_verified else "SUPERSEDED_BLOCKED"
                _clear_batch_lease(batch)
            record_audit_event(
                db,
                actor_id=user.id,
                event_type="planning_execution.batch_stale_blocked",
                entity_type="planning_execution_batch",
                entity_id=batch.id,
                metadata={"status": batch.status},
            )
            db.commit()
            return None

        # Dependency readiness check: upstream failure/cancellation/uncertainty blocks downstream
        has_upstream_failure = False
        claimed_item: PlanningExecutionItem | None = None
        for item in items:
            if item.execution_status in ("FAILED", "CANCELLED", "OUTCOME_UNCERTAIN", "BLOCKED"):
                has_upstream_failure = True
                continue
            if item.execution_status == "READY":
                if has_upstream_failure:
                    item.execution_status = "BLOCKED"
                    item.blocker_reason = (
                        "Blocked by upstream item failure, cancellation, or uncertainty."
                    )
                    continue
                if item.workflow_id is None:
                    item.execution_status = "BLOCKED"
                    item.blocker_reason = "Missing associated workflow."
                    has_upstream_failure = True
                    continue
                wf = db.get(Workflow, item.workflow_id)
                step = (
                    db.scalar(select(PlanStep).where(PlanStep.plan_id == wf.plan.id))
                    if wf is not None and wf.plan is not None
                    else None
                )
                if wf is None or step is None:
                    item.execution_status = "BLOCKED"
                    item.blocker_reason = "Missing workflow plan step."
                    has_upstream_failure = True
                    continue
                if step.policy_decision == "REQUIRE_APPROVAL":
                    approval = db.scalar(
                        select(ApprovalRequest).where(
                            ApprovalRequest.workflow_id == wf.id,
                            ApprovalRequest.plan_step_id == step.id,
                        )
                    )
                    ok, reason = (
                        validate_approval_for_step(
                            approval=approval, user=user, workflow=wf, step=step
                        )
                        if approval is not None
                        else (False, "Missing required approval.")
                    )
                    if not ok:
                        item.execution_status = "BLOCKED"
                        item.blocker_reason = reason
                        has_upstream_failure = True
                        continue

                item.execution_status = "CLAIMED"
                claimed_item = item
                record_audit_event(
                    db,
                    actor_id=user.id,
                    event_type="planning_execution.item_claimed",
                    entity_type="planning_execution_item",
                    entity_id=item.id,
                    metadata={"batch_id": str(batch.id), "chunk_token": str(chunk_token)},
                )
                break
            if item.execution_status in ("CLAIMED", "RUNNING", "AWAITING_APPROVAL"):
                break

        db.commit()
        return claimed_item.id if claimed_item is not None else None
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def start_dispatched_item(
    session_factory: sessionmaker[Session],
    *,
    user: User,
    batch_id: uuid.UUID,
    item_id: uuid.UUID,
    chunk_token: uuid.UUID,
    runner_id: str,
) -> DispatchedStepContext:
    """Tx4a_start: Lease-fenced durable dispatch boundary.

    Lock order: planning_input_fences -> planning_plans -> planning_execution_batches
    -> planning_execution_items -> workflows.
    Atomically commits RUNNING/DISPATCHED and ExecutionRecord(status='started') before tool call.
    """
    db = session_factory()
    try:
        _lock_input_fence(db, user_id=user.id)

        batch_stmt = select(PlanningExecutionBatch).where(
            PlanningExecutionBatch.id == batch_id,
            PlanningExecutionBatch.user_id == user.id,
        )
        if _is_pg(db):
            batch_stmt = batch_stmt.with_for_update()
        batch = db.scalar(batch_stmt)
        if batch is None:
            raise ExecutionNotFoundError("Execution batch not found.")

        now = datetime.now(UTC)
        plan = _require_fresh_approved_plan(
            db, user=user, proposal_id=batch.planning_plan_id, now=now
        )
        if plan.source_state_hash != batch.source_state_hash:
            raise ExecutionConflictError("Planning source changed before Tx4a_start.")

        exp = _as_utc(batch.chunk_lease_expires_at) if batch.chunk_lease_expires_at else now
        if (
            batch.status != "RUNNING"
            or batch.active_chunk_token != chunk_token
            or batch.chunk_owner_id != runner_id
            or exp <= now
        ):
            raise ExecutionLeaseError("Tx4a_start lease fencing check failed.")

        item_stmt = select(PlanningExecutionItem).where(
            PlanningExecutionItem.id == item_id,
            PlanningExecutionItem.batch_id == batch.id,
            PlanningExecutionItem.planning_plan_id == batch.planning_plan_id,
            PlanningExecutionItem.user_id == user.id,
        )
        if _is_pg(db):
            item_stmt = item_stmt.with_for_update()
        item = db.scalar(item_stmt)
        if item is None:
            raise ExecutionNotFoundError("Execution item not found.")

        if (
            item.execution_status != "CLAIMED"
            or item.execution_outcome != "NOT_STARTED"
            or item.workflow_id is None
        ):
            raise ExecutionConflictError(
                f"Tx4a_start requires CLAIMED/NOT_STARTED item with workflow "
                f"(got {item.execution_status})."
            )

        wf_stmt = select(Workflow).where(
            Workflow.id == item.workflow_id,
            Workflow.user_id == user.id,
        )
        if _is_pg(db):
            wf_stmt = wf_stmt.with_for_update()
        workflow = db.scalar(wf_stmt)
        if workflow is None:
            raise ExecutionNotFoundError("Associated workflow not found.")

        exec_plan = db.scalar(select(Plan).where(Plan.workflow_id == workflow.id))
        step = (
            db.scalar(select(PlanStep).where(PlanStep.plan_id == exec_plan.id))
            if exec_plan is not None
            else None
        )
        if exec_plan is None or step is None:
            raise ExecutionConflictError("Workflow plan or step is missing.")

        existing_er = db.scalar(
            select(ExecutionRecord.id).where(ExecutionRecord.workflow_id == workflow.id)
        )
        if existing_er is not None:
            raise ExecutionConflictError("Conflicting ExecutionRecord already exists for workflow.")

        if WorkflowState(workflow.state) == WorkflowState.READY:
            transition_workflow(
                db,
                workflow,
                WorkflowState.RUNNING,
                event_type="workflow.running",
                reason="Tx4a_start durable dispatch.",
            )

        evaluation = evaluate_step_policy(user=user, workflow=workflow, step=step)
        if evaluation.decision == "DENY" or step.tool_name not in REGISTERED_MOCK_TOOLS:
            raise ExecutionAuthorizationError(evaluation.reason)
        if evaluation.decision == "REQUIRE_APPROVAL":
            try:
                verify_and_consume_approval(
                    db, user=user, workflow=workflow, plan=exec_plan, step=step
                )
            except ApprovalValidationError as exc:
                raise ExecutionAuthorizationError(str(exc)) from exc

        item.execution_status = "RUNNING"
        item.execution_outcome = "DISPATCHED"
        step.status = "running"

        idem_key = f"{workflow.id}:{step.id}:attempt:{item.attempt_number}"
        record = ExecutionRecord(
            id=uuid.uuid4(),
            workflow_id=workflow.id,
            plan_id=exec_plan.id,
            plan_step_id=step.id,
            attempt_number=1,
            idempotency_key=idem_key,
            tool_name=step.tool_name,
            input_payload_hash=f"{item.id}:{item.attempt_number}",
            status="started",
        )
        db.add(record)
        record_audit_event(
            db,
            actor_id=user.id,
            event_type="planning_execution.item_dispatched",
            entity_type="planning_execution_item",
            entity_id=item.id,
            metadata={"execution_record_id": str(record.id), "tool_name": step.tool_name},
        )
        db.commit()
        return DispatchedStepContext(
            item_id=item.id,
            workflow_id=workflow.id,
            plan_step_id=step.id,
            execution_record_id=record.id,
            attempt_number=item.attempt_number,
            idempotency_key=idem_key,
            tool_name=step.tool_name,
            tool_args=dict(step.tool_args_json or {}),
            expected_output=step.expected_output,
            verification_criteria=step.verification_criteria,
        )
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def finish_dispatched_item(
    session_factory: sessionmaker[Session],
    *,
    user: User,
    batch_id: uuid.UUID,
    dispatch: DispatchedStepContext,
    chunk_token: uuid.UUID,
    runner_id: str,
    tool_output: dict[str, Any] | None,
    tool_error: str | None,
    timed_out: bool = False,
) -> Literal["verified", "failed", "fenced_expired"]:
    """Tx4b_finish: Lease-expiry fenced normal completion.

    Lock order: planning_execution_batches -> planning_execution_items -> workflows.
    Matching token/owner NEVER overrides lease expiry.
    """
    db = session_factory()
    try:
        batch_stmt = select(PlanningExecutionBatch).where(
            PlanningExecutionBatch.id == batch_id,
            PlanningExecutionBatch.user_id == user.id,
        )
        if _is_pg(db):
            batch_stmt = batch_stmt.with_for_update()
        batch = db.scalar(batch_stmt)
        if batch is None:
            raise ExecutionNotFoundError("Execution batch not found.")

        item_stmt = select(PlanningExecutionItem).where(
            PlanningExecutionItem.id == dispatch.item_id,
            PlanningExecutionItem.batch_id == batch.id,
            PlanningExecutionItem.user_id == user.id,
        )
        if _is_pg(db):
            item_stmt = item_stmt.with_for_update()
        item = db.scalar(item_stmt)
        if item is None:
            raise ExecutionNotFoundError("Execution item not found.")

        wf_stmt = select(Workflow).where(
            Workflow.id == dispatch.workflow_id,
            Workflow.user_id == user.id,
        )
        if _is_pg(db):
            wf_stmt = wf_stmt.with_for_update()
        workflow = db.scalar(wf_stmt)

        now = datetime.now(UTC)
        exp = _as_utc(batch.chunk_lease_expires_at) if batch.chunk_lease_expires_at else now
        if (
            batch.status != "RUNNING"
            or batch.active_chunk_token != chunk_token
            or batch.chunk_owner_id != runner_id
            or exp <= now
            or item.execution_status != "RUNNING"
            or workflow is None
            or item.workflow_id != workflow.id
        ):
            db.rollback()
            return "fenced_expired"

        record = db.get(ExecutionRecord, dispatch.execution_record_id)
        step = db.get(PlanStep, dispatch.plan_step_id)
        if record is None or record.workflow_id != workflow.id or step is None:
            db.rollback()
            return "fenced_expired"

        if timed_out or tool_error is not None or tool_output is None:
            record.status = "timed_out" if timed_out else "failed"
            record.error_message = tool_error or "Tool execution failed."
            record.finished_at = now
            record.verification_status = "failed"
            step.status = "failed"
            db.add(
                VerificationRecord(
                    workflow_id=workflow.id,
                    plan_step_id=step.id,
                    expected_result=dispatch.expected_output,
                    actual_result=record.error_message,
                    status="failed",
                    evidence_json={"error": record.error_message},
                    failure_explanation=record.error_message,
                )
            )
            transition_workflow(
                db,
                workflow,
                WorkflowState.FAILED,
                event_type="workflow.failed",
                reason=record.error_message,
            )
            item.execution_status = "FAILED"
            item.execution_outcome = "EXECUTED"
            item.verification_outcome = "FAILED"
            item.retry_eligible = False
            item.blocker_reason = record.error_message
            record_audit_event(
                db,
                actor_id=user.id,
                event_type="planning_execution.item_failed",
                entity_type="planning_execution_item",
                entity_id=item.id,
                metadata={"execution_record_id": str(record.id), "reason": record.error_message},
            )
            db.commit()
            return "failed"

        passed = (
            isinstance(tool_output, dict)
            and tool_output.get("mock") is True
            and tool_output.get("tool") == dispatch.tool_name
        )
        record.status = "succeeded"
        record.output_json = tool_output
        record.finished_at = now
        record.verification_status = "passed" if passed else "failed"

        transition_workflow(
            db,
            workflow,
            WorkflowState.VERIFYING,
            event_type="workflow.verifying",
            reason="Verifying registered mock tool output.",
        )
        ver_rec = VerificationRecord(
            workflow_id=workflow.id,
            plan_step_id=step.id,
            expected_result=dispatch.expected_output,
            actual_result=str(tool_output),
            status="passed" if passed else "failed",
            evidence_json=dict(tool_output),
            failure_explanation=(
                None if passed else "Tool output failed deterministic verification."
            ),
        )
        db.add(ver_rec)
        db.flush()

        if passed:
            step.status = "verified"
            transition_workflow(
                db,
                workflow,
                WorkflowState.SUCCEEDED,
                event_type="workflow.succeeded",
                reason="Mock tool output verified.",
            )
            item.execution_status = "VERIFIED"
            item.execution_outcome = "EXECUTED"
            item.verification_outcome = "PASSED"
            item.retry_eligible = False
            result_status: Literal["verified", "failed"] = "verified"
        else:
            step.status = "failed"
            transition_workflow(
                db,
                workflow,
                WorkflowState.FAILED,
                event_type="workflow.failed",
                reason="Deterministic output verification failed.",
            )
            item.execution_status = "FAILED"
            item.execution_outcome = "EXECUTED"
            item.verification_outcome = "FAILED"
            item.retry_eligible = False
            item.blocker_reason = "Deterministic output verification failed."
            result_status = "failed"

        record_audit_event(
            db,
            actor_id=user.id,
            event_type=f"planning_execution.item_{result_status}",
            entity_type="planning_execution_item",
            entity_id=item.id,
            metadata={
                "execution_record_id": str(record.id),
                "verification_record_id": str(ver_rec.id),
            },
        )
        db.commit()
        return result_status
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def release_chunk_lease_and_aggregate(
    session_factory: sessionmaker[Session],
    *,
    user_id: uuid.UUID,
    batch_id: uuid.UUID,
    chunk_token: uuid.UUID,
    runner_id: str,
) -> PlanningExecutionBatch:
    """Tx_chunk_end: Release active chunk lease and aggregate batch status."""
    db = session_factory()
    try:
        batch_stmt = select(PlanningExecutionBatch).where(
            PlanningExecutionBatch.id == batch_id,
            PlanningExecutionBatch.user_id == user_id,
        )
        if _is_pg(db):
            batch_stmt = batch_stmt.with_for_update()
        batch = db.scalar(batch_stmt)
        if batch is None:
            raise ExecutionNotFoundError("Execution batch not found.")

        if batch.active_chunk_token == chunk_token and batch.chunk_owner_id == runner_id:
            _clear_batch_lease(batch)
        aggregate_batch_status(db, batch=batch)
        db.commit()
        return batch
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def recover_expired_lease(
    session_factory: sessionmaker[Session],
    *,
    user: User,
    batch_id: uuid.UUID,
    now: datetime | None = None,
) -> PlanningExecutionBatch:
    """Tx_lease_recover: Idempotent recovery of an expired chunk lease.

    Lock order: planning_execution_batches -> planning_execution_items (by id) -> workflows.
    CLAIMED with 0 ExecutionRecords -> FAILED / NOT_EXECUTED / retry_eligible=True.
    RUNNING/DISPATCHED -> OUTCOME_UNCERTAIN / UNCERTAIN / retry_eligible=False.
    """
    db = session_factory()
    try:
        batch_stmt = select(PlanningExecutionBatch).where(
            PlanningExecutionBatch.id == batch_id,
            PlanningExecutionBatch.user_id == user.id,
        )
        if _is_pg(db):
            batch_stmt = batch_stmt.with_for_update()
        batch = db.scalar(batch_stmt)
        if batch is None:
            raise ExecutionNotFoundError("Execution batch not found.")

        if batch.active_chunk_token is None:
            db.commit()
            return batch

        check_now = now or datetime.now(UTC)
        exp = _as_utc(batch.chunk_lease_expires_at) if batch.chunk_lease_expires_at else check_now
        if exp > check_now:
            raise ExecutionLeaseError("Chunk lease has not expired yet.")

        items_stmt = (
            select(PlanningExecutionItem)
            .where(PlanningExecutionItem.batch_id == batch.id)
            .order_by(PlanningExecutionItem.id)
        )
        if _is_pg(db):
            items_stmt = items_stmt.with_for_update()
        items = list(db.scalars(items_stmt).all())

        for item in items:
            if item.execution_status == "CLAIMED":
                has_er = (
                    item.workflow_id is not None
                    and db.scalar(
                        select(ExecutionRecord.id).where(
                            ExecutionRecord.workflow_id == item.workflow_id
                        )
                    )
                    is not None
                )
                if has_er:
                    item.execution_status = "OUTCOME_UNCERTAIN"
                    item.execution_outcome = "UNCERTAIN"
                    item.retry_eligible = False
                else:
                    item.execution_status = "FAILED"
                    item.execution_outcome = "NOT_EXECUTED"
                    item.retry_eligible = True
                    item.blocker_reason = "Lease expired before Tx4a_start committed."
            elif item.execution_status == "RUNNING":
                item.execution_status = "OUTCOME_UNCERTAIN"
                item.execution_outcome = "UNCERTAIN"
                item.retry_eligible = False
                item.blocker_reason = "Lease expired after Tx4a_start committed."

        _clear_batch_lease(batch)
        aggregate_batch_status(db, batch=batch)
        record_audit_event(
            db,
            actor_id=user.id,
            event_type="planning_execution.lease_recovered",
            entity_type="planning_execution_batch",
            entity_id=batch.id,
            metadata={"resulting_status": batch.status},
        )
        db.commit()
        return batch
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def resolve_uncertain_item(
    db: Session,
    *,
    user: User,
    batch_id: uuid.UUID,
    item_id: uuid.UUID,
    resolution_outcome: Literal["STILL_UNKNOWN", "CONFIRMED_NOT_EXECUTED", "CONFIRMED_EXECUTED"],
    evidence_type: str,
    proof_ref: str,
    evidence_json: dict[str, Any],
    verification_passed: bool | None = None,
    supersession_reason: str | None = None,
) -> PlanningExecutionItem:
    """Resolve an OUTCOME_UNCERTAIN item atomically with append-only resolution history.

    Lock order: planning_execution_batches -> planning_execution_items -> workflows.
    """
    if not evidence_type.strip() or not proof_ref.strip() or not isinstance(evidence_json, dict):
        raise ExecutionValidationError(
            "evidence_type, proof_ref, and object evidence_json are required."
        )

    batch_stmt = select(PlanningExecutionBatch).where(
        PlanningExecutionBatch.id == batch_id,
        PlanningExecutionBatch.user_id == user.id,
    )
    if _is_pg(db):
        batch_stmt = batch_stmt.with_for_update()
    batch = db.scalar(batch_stmt)
    if batch is None:
        raise ExecutionNotFoundError("Execution batch not found.")

    item_stmt = select(PlanningExecutionItem).where(
        PlanningExecutionItem.id == item_id,
        PlanningExecutionItem.batch_id == batch.id,
        PlanningExecutionItem.user_id == user.id,
    )
    if _is_pg(db):
        item_stmt = item_stmt.with_for_update()
    item = db.scalar(item_stmt)
    if item is None:
        raise ExecutionNotFoundError("Execution item not found.")

    if item.resolution_outcome in ("CONFIRMED_NOT_EXECUTED", "CONFIRMED_EXECUTED"):
        raise ExecutionConflictError(
            f"Item already has confirmed resolution '{item.resolution_outcome}'."
        )
    if item.execution_status != "OUTCOME_UNCERTAIN":
        raise ExecutionConflictError(
            f"Item must be OUTCOME_UNCERTAIN to resolve (status={item.execution_status})."
        )

    if resolution_outcome == "CONFIRMED_NOT_EXECUTED":
        if item.workflow_id is None:
            raise ExecutionValidationError("Item lacks workflow_id for evidence verification.")
        er_exists = db.scalar(
            select(ExecutionRecord.id).where(ExecutionRecord.workflow_id == item.workflow_id)
        )
        if er_exists is not None:
            raise ExecutionValidationError(
                "Cannot confirm non-execution: ExecutionRecord exists and no external "
                "provider proof is available."
            )
    elif resolution_outcome == "CONFIRMED_EXECUTED":
        if item.workflow_id is None or verification_passed is None:
            raise ExecutionValidationError(
                "CONFIRMED_EXECUTED requires workflow_id and explicit verification_passed."
            )
        er = db.scalar(
            select(ExecutionRecord).where(ExecutionRecord.workflow_id == item.workflow_id)
        )
        if er is None:
            raise ExecutionValidationError(
                "Cannot confirm execution without an authoritative ExecutionRecord."
            )
        if verification_passed:
            ver = db.scalar(
                select(VerificationRecord).where(
                    VerificationRecord.workflow_id == item.workflow_id,
                    VerificationRecord.status == "passed",
                )
            )
            if ver is None:
                raise ExecutionValidationError(
                    "CONFIRMED_EXECUTED with verification_passed=True requires a passed "
                    "VerificationRecord."
                )

    prev = db.scalar(
        select(PlanningExecutionResolution)
        .where(PlanningExecutionResolution.execution_item_id == item.id)
        .order_by(PlanningExecutionResolution.sequence_number.desc())
        .limit(1)
    )
    seq = 1 if prev is None else prev.sequence_number + 1
    if prev is not None and not (supersession_reason and supersession_reason.strip()):
        raise ExecutionValidationError(
            "supersession_reason is required when superseding STILL_UNKNOWN."
        )

    now = datetime.now(UTC)
    full_evidence = {
        **evidence_json,
        "evidence_type": evidence_type,
        "proof_ref": proof_ref,
    }
    res_row = PlanningExecutionResolution(
        id=uuid.uuid4(),
        user_id=user.id,
        execution_item_id=item.id,
        sequence_number=seq,
        resolution_outcome=resolution_outcome,
        evidence_type=evidence_type,
        proof_ref=proof_ref,
        evidence_json=full_evidence,
        actor_id=user.id,
        supersedes_resolution_id=prev.id if prev is not None else None,
        supersession_reason=supersession_reason if prev is not None else None,
        created_at=now,
    )
    db.add(res_row)

    item.resolution_outcome = resolution_outcome
    item.resolution_evidence_json = full_evidence
    item.resolved_at = now

    if resolution_outcome == "CONFIRMED_NOT_EXECUTED":
        item.execution_status = "FAILED"
        item.execution_outcome = "NOT_EXECUTED"
        item.verification_outcome = "NOT_RUN"
        item.retry_eligible = True
    elif resolution_outcome == "CONFIRMED_EXECUTED":
        item.execution_outcome = "EXECUTED"
        item.retry_eligible = False
        if verification_passed:
            item.execution_status = "VERIFIED"
            item.verification_outcome = "PASSED"
        else:
            item.execution_status = "FAILED"
            item.verification_outcome = "FAILED"
    else:
        item.execution_status = "OUTCOME_UNCERTAIN"
        item.execution_outcome = "UNCERTAIN"
        item.verification_outcome = "NOT_RUN"
        item.retry_eligible = False

    aggregate_batch_status(db, batch=batch)
    record_audit_event(
        db,
        actor_id=user.id,
        event_type="planning_execution.uncertain_resolved",
        entity_type="planning_execution_item",
        entity_id=item.id,
        metadata={
            "resolution_id": str(res_row.id),
            "resolution_outcome": resolution_outcome,
            "sequence_number": seq,
        },
    )
    db.flush()
    return item


def run_execution_chunk(
    session_factory: sessionmaker[Session],
    *,
    user: User,
    batch_id: uuid.UUID,
    runner_id: str,
    max_items: int = DEFAULT_CHUNK_ITEMS,
    timeout_seconds: float = 5.0,
) -> ChunkRunResult:
    """Execute up to max_items READY items synchronously with zero DB locks during tool calls."""
    if max_items < 1 or max_items > MAX_CHUNK_ITEMS:
        raise ExecutionValidationError(f"max_items must be between 1 and {MAX_CHUNK_ITEMS}.")

    chunk_token = uuid.uuid4()
    outcomes: list[tuple[uuid.UUID, str]] = []
    fenced_out = False

    for _ in range(max_items):
        item_id = claim_next_ready_item(
            session_factory,
            user=user,
            batch_id=batch_id,
            chunk_token=chunk_token,
            runner_id=runner_id,
        )
        if item_id is None:
            break

        dispatch = start_dispatched_item(
            session_factory,
            user=user,
            batch_id=batch_id,
            item_id=item_id,
            chunk_token=chunk_token,
            runner_id=runner_id,
        )
        output, err, timed_out = invoke_registered_mock_tool(
            dispatch.tool_name,
            dispatch.tool_args,
            timeout_seconds=timeout_seconds,
        )
        finish_state = finish_dispatched_item(
            session_factory,
            user=user,
            batch_id=batch_id,
            dispatch=dispatch,
            chunk_token=chunk_token,
            runner_id=runner_id,
            tool_output=output,
            tool_error=err,
            timed_out=timed_out,
        )
        outcomes.append((item_id, finish_state))
        if finish_state == "fenced_expired":
            fenced_out = True
            break

    batch = release_chunk_lease_and_aggregate(
        session_factory,
        user_id=user.id,
        batch_id=batch_id,
        chunk_token=chunk_token,
        runner_id=runner_id,
    )

    db = session_factory()
    try:
        remaining_ready = len(
            db.scalars(
                select(PlanningExecutionItem.id).where(
                    PlanningExecutionItem.batch_id == batch_id,
                    PlanningExecutionItem.execution_status == "READY",
                )
            ).all()
        )
    finally:
        db.close()

    return ChunkRunResult(
        batch_id=batch.id,
        batch_status=batch.status,
        processed_in_chunk=len(outcomes),
        remaining_ready_items=remaining_ready,
        has_more_items=remaining_ready > 0 and batch.status == "RUNNING",
        fenced_out=fenced_out,
        item_outcomes=outcomes,
    )

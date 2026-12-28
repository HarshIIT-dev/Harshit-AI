"""Phase 6D.3 Stage 2: Lease-fenced claiming, Tx4a/Tx4b, recovery, resolution, and chunk runner."""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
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
from app.orchestration.policy import (
    compute_step_payload_hash,
    evaluate_step_policy,
    validate_approval_for_step,
)
from app.orchestration.state_machine import WorkflowState, transition_workflow
from app.services.audit import record_audit_event
from app.services.planning_execution_errors import (
    ACTIVE_OR_UNCERTAIN_ITEM_STATES,
    CHUNK_LEASE_TTL_SECONDS,
    DEFAULT_CHUNK_ITEMS,
    MAX_CHUNK_ITEMS,
    MAX_OUTSTANDING_TOOL_INVOCATIONS,
    MAX_TOOL_WORKERS,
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


class BoundedToolExecutor:
    """Shared bounded ThreadPoolExecutor with non-blocking outstanding-invocation cap.

    Prevents repeated tool timeouts from creating unbounded threads or queued tasks.
    Python threads blocked in synchronous calls cannot be forcibly terminated; their
    capacity slot remains occupied until the call returns, and lease fencing prevents
    late-completing threads from mutating recovered/superseded database state.
    """

    def __init__(
        self,
        *,
        max_workers: int = MAX_TOOL_WORKERS,
        max_outstanding: int = MAX_OUTSTANDING_TOOL_INVOCATIONS,
    ) -> None:
        if max_workers < 1 or max_outstanding < 1:
            raise ValueError("max_workers and max_outstanding must be >= 1.")
        self.max_workers = max_workers
        self.max_outstanding = max_outstanding
        self._pool = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="paios-mock-tool"
        )
        self._semaphore = threading.Semaphore(max_outstanding)
        self._lock = threading.Lock()
        self._active_invocations = 0

    @property
    def active_invocations(self) -> int:
        with self._lock:
            return self._active_invocations

    def try_submit(
        self, fn: Callable[[dict[str, Any]], dict[str, Any]], args: dict[str, Any]
    ) -> Future[dict[str, Any]] | None:
        if not self._semaphore.acquire(blocking=False):
            return None
        with self._lock:
            self._active_invocations += 1

        def _wrapped() -> dict[str, Any]:
            try:
                return fn(args)
            finally:
                with self._lock:
                    self._active_invocations -= 1
                self._semaphore.release()

        try:
            return self._pool.submit(_wrapped)
        except Exception:
            with self._lock:
                self._active_invocations -= 1
            self._semaphore.release()
            raise


_BOUNDED_TOOL_EXECUTOR = BoundedToolExecutor(
    max_workers=MAX_TOOL_WORKERS,
    max_outstanding=MAX_OUTSTANDING_TOOL_INVOCATIONS,
)


def get_tool_worker_stats() -> dict[str, int]:
    """Return current bounded tool worker utilization stats."""
    return {
        "active_invocations": _BOUNDED_TOOL_EXECUTOR.active_invocations,
        "max_workers": _BOUNDED_TOOL_EXECUTOR.max_workers,
        "max_outstanding": _BOUNDED_TOOL_EXECUTOR.max_outstanding,
    }


def invoke_registered_mock_tool(
    tool_name: str,
    args: dict[str, Any],
    *,
    timeout_seconds: float = 5.0,
    executor: BoundedToolExecutor | None = None,
) -> tuple[dict[str, Any] | None, str | None, bool]:
    """Execute a registered mock tool completely outside any database session or lock.

    Uses a shared BoundedToolExecutor so repeated timeouts cannot accumulate unbounded
    worker threads or queued invocations. Note: Python threads cannot be forcibly killed
    if blocked in a synchronous call; lease fencing on Tx4b_finish prevents any
    late-completing thread from persisting completion after timeout/recovery.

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

    active_executor = executor or _BOUNDED_TOOL_EXECUTOR
    future = active_executor.try_submit(tool_fn, dict(args))
    if future is None:
        return (
            None,
            (
                f"Bounded tool worker capacity exhausted "
                f"(max {active_executor.max_outstanding} outstanding invocations)."
            ),
            False,
        )
    try:
        output = future.result(timeout=timeout_seconds)
        return output, None, False
    except FuturesTimeoutError:
        future.cancel()
        return None, f"Tool '{tool_name}' exceeded {timeout_seconds}s timeout.", True
    except Exception as exc:
        return None, str(exc), False


def _verify_mock_search_output(
    output: dict[str, Any], tool_args: dict[str, Any]
) -> tuple[bool, dict[str, Any], str | None]:
    expected_query = str(tool_args.get("query", ""))
    results = output.get("results")
    valid_results = (
        isinstance(results, list)
        and len(results) >= 1
        and all(
            isinstance(r, dict)
            and isinstance(r.get("title"), str)
            and bool(r["title"].strip())
            and isinstance(r.get("snippet"), str)
            and bool(r["snippet"].strip())
            for r in results
        )
    )
    checks = {
        "tool_match": output.get("tool") == "research.mock_search",
        "mock_flag": output.get("mock") is True,
        "query_matches_args": (
            isinstance(output.get("query"), str) and output.get("query") == expected_query
        ),
        "valid_results": valid_results,
    }
    passed = all(checks.values())
    reason = None if passed else f"research.mock_search contract check failed: {checks}"
    return passed, checks, reason


def _verify_workspace_list_output(
    output: dict[str, Any],
    _tool_args: dict[str, Any],
) -> tuple[bool, dict[str, Any], str | None]:
    entries = output.get("entries")
    valid_entries = (
        isinstance(entries, list)
        and len(entries) >= 1
        and all(isinstance(e, str) and bool(e.strip()) for e in entries)
    )
    checks = {
        "tool_match": output.get("tool") == "workspace.mock_list",
        "mock_flag": output.get("mock") is True,
        "valid_nonempty_entries": valid_entries,
    }
    passed = all(checks.values())
    reason = None if passed else f"workspace.mock_list contract check failed: {checks}"
    return passed, checks, reason


def _verify_task_create_output(
    output: dict[str, Any], tool_args: dict[str, Any]
) -> tuple[bool, dict[str, Any], str | None]:
    expected_title = str(tool_args.get("title", "Mock task"))
    title = output.get("title")
    checks = {
        "tool_match": output.get("tool") == "task.mock_create_or_update",
        "mock_flag": output.get("mock") is True,
        "title_nonempty": isinstance(title, str) and bool(title.strip()),
        "title_matches_args": title == expected_title,
        "applied_true": output.get("applied") is True,
    }
    passed = all(checks.values())
    reason = None if passed else f"task.mock_create_or_update contract check failed: {checks}"
    return passed, checks, reason


def _verify_artifact_create_output(
    output: dict[str, Any],
    tool_args: dict[str, Any],
) -> tuple[bool, dict[str, Any], str | None]:
    expected_title = str(tool_args.get("title", "Mock Artifact"))
    expected_kind = str(tool_args.get("kind", "summary"))
    title = output.get("title")
    kind = output.get("kind")
    checks = {
        "tool_match": output.get("tool") == "artifact.mock_create",
        "mock_flag": output.get("mock") is True,
        "title_nonempty": isinstance(title, str) and bool(title.strip()),
        "title_matches_args": title == expected_title,
        "kind_nonempty": isinstance(kind, str) and bool(kind.strip()),
        "kind_matches_args": kind == expected_kind,
        "created_true": output.get("created") is True,
    }
    passed = all(checks.values())
    reason = None if passed else f"artifact.mock_create contract check failed: {checks}"
    return passed, checks, reason


_TOOL_VERIFIERS = {
    "research.mock_search": _verify_mock_search_output,
    "workspace.mock_list": _verify_workspace_list_output,
    "task.mock_create_or_update": _verify_task_create_output,
    "artifact.mock_create": _verify_artifact_create_output,
}


def _verify_registered_tool_output(
    *,
    tool_name: str,
    tool_args: dict[str, Any],
    tool_output: Any,
    expected_output: str,
    verification_criteria: str,
    execution_binding: dict[str, Any] | None = None,
) -> tuple[bool, dict[str, Any], str | None]:
    """Deterministically verify registered mock tool output against its fixed tool contract."""
    if not isinstance(tool_output, dict):
        return (
            False,
            {
                "verification_mode": "deterministic_tool_contract_v1",
                "criteria_evaluated_scope": "fixed_tool_contract_only",
                "checks": {"is_dict": False},
                "passed": False,
                **(execution_binding or {}),
            },
            f"Tool '{tool_name}' output must be a JSON object.",
        )
    if not expected_output.strip():
        return (
            False,
            {
                "verification_mode": "deterministic_tool_contract_v1",
                "criteria_evaluated_scope": "fixed_tool_contract_only",
                "checks": {"has_expected_output": False},
                "passed": False,
                **(execution_binding or {}),
            },
            "Step expected_output is empty.",
        )
    if not verification_criteria.strip():
        return (
            False,
            {
                "verification_mode": "deterministic_tool_contract_v1",
                "criteria_evaluated_scope": "fixed_tool_contract_only",
                "checks": {"has_criteria": False},
                "passed": False,
                **(execution_binding or {}),
            },
            "Step verification_criteria is empty.",
        )
    verifier = _TOOL_VERIFIERS.get(tool_name)
    if verifier is None:
        return (
            False,
            {
                "verification_mode": "deterministic_tool_contract_v1",
                "criteria_evaluated_scope": "fixed_tool_contract_only",
                "checks": {"registered_verifier": False},
                "passed": False,
                **(execution_binding or {}),
            },
            f"No deterministic verifier for tool '{tool_name}'.",
        )
    passed, checks, reason = verifier(tool_output, tool_args)
    evidence = {
        "verification_mode": "deterministic_tool_contract_v1",
        "criteria_evaluated_scope": "fixed_tool_contract_only",
        "tool": tool_name,
        "expected_output": expected_output,
        "verification_criteria": verification_criteria,
        "dispatched_args": dict(tool_args),
        "checks": checks,
        "passed": passed,
        "output": tool_output,
        **(execution_binding or {}),
    }
    return passed, evidence, reason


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

        plan_id_for_batch = db.scalar(
            select(PlanningExecutionBatch.planning_plan_id).where(
                PlanningExecutionBatch.id == batch_id,
                PlanningExecutionBatch.user_id == user.id,
            )
        )
        if plan_id_for_batch is None:
            raise ExecutionNotFoundError("Execution batch not found.")

        now = datetime.now(UTC)
        try:
            plan = _require_fresh_approved_plan(
                db, user=user, proposal_id=plan_id_for_batch, now=now
            )
            stale_mid_batch = False
        except ExecutionConflictError:
            plan = None
            stale_mid_batch = True

        batch_stmt = select(PlanningExecutionBatch).where(
            PlanningExecutionBatch.id == batch_id,
            PlanningExecutionBatch.user_id == user.id,
        )
        if _is_pg(db):
            batch_stmt = batch_stmt.with_for_update()
        batch = db.scalar(batch_stmt)
        if batch is None:
            raise ExecutionNotFoundError("Execution batch not found.")

        if plan is not None and plan.source_state_hash != batch.source_state_hash:
            stale_mid_batch = True

        if batch.status in TERMINAL_BATCH_STATES or batch.status == "CANCELLING":
            raise ExecutionConflictError(
                f"Cannot claim items for batch in status '{batch.status}'."
            )
        if batch.status not in ("AUTHORIZED", "RUNNING"):
            raise ExecutionConflictError(
                f"Batch must be AUTHORIZED or RUNNING to claim items (status={batch.status})."
            )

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

        plan_id_for_batch = db.scalar(
            select(PlanningExecutionBatch.planning_plan_id).where(
                PlanningExecutionBatch.id == batch_id,
                PlanningExecutionBatch.user_id == user.id,
            )
        )
        if plan_id_for_batch is None:
            raise ExecutionNotFoundError("Execution batch not found.")

        now = datetime.now(UTC)
        plan = _require_fresh_approved_plan(db, user=user, proposal_id=plan_id_for_batch, now=now)

        batch_stmt = select(PlanningExecutionBatch).where(
            PlanningExecutionBatch.id == batch_id,
            PlanningExecutionBatch.user_id == user.id,
        )
        if _is_pg(db):
            batch_stmt = batch_stmt.with_for_update()
        batch = db.scalar(batch_stmt)
        if batch is None:
            raise ExecutionNotFoundError("Execution batch not found.")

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
        payload_hash = compute_step_payload_hash(step)
        record = ExecutionRecord(
            id=uuid.uuid4(),
            workflow_id=workflow.id,
            plan_id=exec_plan.id,
            plan_step_id=step.id,
            attempt_number=item.attempt_number,
            idempotency_key=idem_key,
            tool_name=step.tool_name,
            input_payload_hash=payload_hash,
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
            plan_id=exec_plan.id,
            plan_step_id=step.id,
            execution_record_id=record.id,
            attempt_number=item.attempt_number,
            idempotency_key=idem_key,
            input_payload_hash=payload_hash,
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
) -> Literal["verified", "failed", "uncertain", "fenced_expired"]:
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
            or item.execution_outcome != "DISPATCHED"
            or workflow is None
            or item.workflow_id != workflow.id
        ):
            db.rollback()
            return "fenced_expired"

        record = db.get(ExecutionRecord, dispatch.execution_record_id)
        exec_plan = db.scalar(select(Plan).where(Plan.workflow_id == workflow.id))
        step = db.get(PlanStep, dispatch.plan_step_id)
        if (
            record is None
            or exec_plan is None
            or step is None
            or record.id != dispatch.execution_record_id
            or record.workflow_id != dispatch.workflow_id
            or record.workflow_id != workflow.id
            or record.plan_id != dispatch.plan_id
            or record.plan_id != exec_plan.id
            or record.plan_step_id != dispatch.plan_step_id
            or step.plan_id != exec_plan.id
            or record.tool_name != dispatch.tool_name
            or record.tool_name != step.tool_name
            or record.attempt_number != dispatch.attempt_number
            or record.attempt_number != item.attempt_number
            or record.idempotency_key != dispatch.idempotency_key
            or record.input_payload_hash != dispatch.input_payload_hash
            or record.input_payload_hash != compute_step_payload_hash(step)
            or record.status != "started"
        ):
            db.rollback()
            raise ExecutionConflictError(
                "Tx4b_finish failed closed: execution identity or record mismatch."
            )

        if timed_out or tool_error is not None or tool_output is None:
            # Cases 3 & 4: Timeout or invocation error after Tx4a_start cannot prove
            # non-execution and must not fabricate a failed VerificationRecord.
            record.status = "timed_out" if timed_out else "failed"
            record.error_message = tool_error or (
                "Tool execution timed out."
                if timed_out
                else "Tool invocation failed without usable output."
            )
            record.finished_at = now
            record.verification_status = None
            item.execution_status = "OUTCOME_UNCERTAIN"
            item.execution_outcome = "UNCERTAIN"
            item.verification_outcome = "NOT_RUN"
            item.retry_eligible = False
            item.blocker_reason = record.error_message
            record_audit_event(
                db,
                actor_id=user.id,
                event_type="planning_execution.item_uncertain",
                entity_type="planning_execution_item",
                entity_id=item.id,
                metadata={
                    "execution_record_id": str(record.id),
                    "timed_out": timed_out,
                    "reason": record.error_message,
                },
            )
            db.commit()
            return "uncertain"

        execution_binding = {
            "execution_record_id": str(record.id),
            "workflow_id": str(workflow.id),
            "plan_id": str(exec_plan.id),
            "plan_step_id": str(step.id),
            "attempt_number": dispatch.attempt_number,
            "idempotency_key": dispatch.idempotency_key,
            "input_payload_hash": dispatch.input_payload_hash,
            "tool_name": dispatch.tool_name,
        }
        passed, ver_evidence, ver_failure = _verify_registered_tool_output(
            tool_name=dispatch.tool_name,
            tool_args=dispatch.tool_args,
            tool_output=tool_output,
            expected_output=dispatch.expected_output,
            verification_criteria=dispatch.verification_criteria,
            execution_binding=execution_binding,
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
            actual_result=json.dumps(tool_output, sort_keys=True),
            status="passed" if passed else "failed",
            evidence_json=ver_evidence,
            failure_explanation=ver_failure,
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

    now = datetime.now(UTC)

    if resolution_outcome in ("CONFIRMED_NOT_EXECUTED", "CONFIRMED_EXECUTED"):
        if item.workflow_id is None:
            raise ExecutionValidationError("Item lacks workflow_id for evidence verification.")
        wf_stmt = select(Workflow).where(
            Workflow.id == item.workflow_id,
            Workflow.user_id == user.id,
        )
        if _is_pg(db):
            wf_stmt = wf_stmt.with_for_update()
        workflow = db.scalar(wf_stmt)
        exec_plan = (
            db.scalar(select(Plan).where(Plan.workflow_id == workflow.id))
            if workflow is not None
            else None
        )
        step = (
            db.scalar(select(PlanStep).where(PlanStep.plan_id == exec_plan.id))
            if exec_plan is not None
            else None
        )
        if workflow is None or exec_plan is None or step is None:
            raise ExecutionValidationError("Associated workflow, plan, or step not found.")

        expected_idem_key = f"{workflow.id}:{step.id}:attempt:{item.attempt_number}"
        expected_payload_hash = compute_step_payload_hash(step)

        if resolution_outcome == "CONFIRMED_NOT_EXECUTED":
            if (
                evidence_json.get("workflow_id") != str(workflow.id)
                or evidence_json.get("plan_id") != str(exec_plan.id)
                or evidence_json.get("plan_step_id") != str(step.id)
                or evidence_json.get("tool_name") != step.tool_name
                or evidence_json.get("attempt_number") != item.attempt_number
                or evidence_json.get("idempotency_key") != expected_idem_key
                or evidence_json.get("input_payload_hash") != expected_payload_hash
            ):
                raise ExecutionValidationError(
                    "CONFIRMED_NOT_EXECUTED evidence must bind to exact workflow_id, plan_id, "
                    "plan_step_id, tool_name, attempt_number, idempotency_key, and "
                    "input_payload_hash."
                )
            completed_er = db.scalar(
                select(ExecutionRecord.id).where(
                    (
                        (ExecutionRecord.workflow_id == workflow.id)
                        | (ExecutionRecord.plan_step_id == step.id)
                        | (ExecutionRecord.idempotency_key == expected_idem_key)
                    )
                    & (
                        (ExecutionRecord.status == "succeeded")
                        | ExecutionRecord.output_json.is_not(None)
                    )
                )
            )
            if completed_er is not None:
                raise ExecutionValidationError(
                    "Cannot confirm non-execution: authoritative completed ExecutionRecord exists."
                )
            raise ExecutionValidationError(
                "CONFIRMED_NOT_EXECUTED requires a trusted provider non-execution evidence "
                "adapter tied to the idempotency key, which is not implemented in Stage 2."
            )

        if verification_passed is None:
            raise ExecutionValidationError(
                "CONFIRMED_EXECUTED requires explicit verification_passed."
            )
        raw_er_id = evidence_json.get("execution_record_id")
        if not isinstance(raw_er_id, str):
            raise ExecutionValidationError(
                "CONFIRMED_EXECUTED requires execution_record_id in evidence_json."
            )
        try:
            er_uuid = uuid.UUID(raw_er_id)
        except ValueError as exc:
            raise ExecutionValidationError("Invalid execution_record_id UUID.") from exc

        er = db.get(ExecutionRecord, er_uuid)
        if (
            er is None
            or er.workflow_id != workflow.id
            or er.plan_id != exec_plan.id
            or er.plan_step_id != step.id
            or er.tool_name != step.tool_name
            or er.attempt_number != item.attempt_number
            or er.idempotency_key != expected_idem_key
            or er.input_payload_hash != expected_payload_hash
        ):
            raise ExecutionValidationError(
                "Authoritative ExecutionRecord does not match item/workflow/plan/step/attempt "
                "identity."
            )
        if (
            evidence_json.get("workflow_id") != str(workflow.id)
            or evidence_json.get("plan_id") != str(exec_plan.id)
            or evidence_json.get("plan_step_id") != str(step.id)
            or evidence_json.get("tool_name") != step.tool_name
            or evidence_json.get("attempt_number") != item.attempt_number
            or evidence_json.get("idempotency_key") != expected_idem_key
            or evidence_json.get("input_payload_hash") != expected_payload_hash
            or str(er.id) not in proof_ref
        ):
            raise ExecutionValidationError(
                "CONFIRMED_EXECUTED evidence_json/proof_ref failed authoritative record binding."
            )
        # status='started' proves dispatch only; timed_out/failed without completion is not proof
        if er.status != "succeeded" or not isinstance(er.output_json, dict):
            raise ExecutionValidationError(
                "CONFIRMED_EXECUTED requires an authoritative completed ExecutionRecord "
                "(status='succeeded' with persisted output_json)."
            )

        def _ver_evidence_matches(ver: VerificationRecord) -> bool:
            ev = ver.evidence_json if isinstance(ver.evidence_json, dict) else {}
            return (
                ev.get("execution_record_id") == str(er.id)
                and ev.get("workflow_id") == str(workflow.id)
                and ev.get("plan_id") == str(exec_plan.id)
                and ev.get("plan_step_id") == str(step.id)
                and ev.get("tool_name") == step.tool_name
                and ev.get("attempt_number") == item.attempt_number
                and ev.get("idempotency_key") == expected_idem_key
                and ev.get("input_payload_hash") == expected_payload_hash
            )

        if verification_passed:
            raw_ver_id = evidence_json.get("verification_record_id")
            if not isinstance(raw_ver_id, str):
                raise ExecutionValidationError(
                    "CONFIRMED_EXECUTED with verification_passed=True requires "
                    "verification_record_id."
                )
            try:
                ver_uuid = uuid.UUID(raw_ver_id)
            except ValueError as exc:
                raise ExecutionValidationError(
                    "Invalid verification_record_id UUID."
                ) from exc
            ver = db.get(VerificationRecord, ver_uuid)
            if (
                ver is None
                or ver.workflow_id != workflow.id
                or ver.plan_step_id != step.id
                or ver.status != "passed"
                or _as_utc(ver.verified_at) < _as_utc(er.started_at)
                or str(ver.id) not in proof_ref
                or not _ver_evidence_matches(ver)
            ):
                raise ExecutionValidationError(
                    "Authoritative VerificationRecord does not bind to exact execution record "
                    "and attempt."
                )
            er.verification_status = "passed"
            er.finished_at = er.finished_at or now
            step.status = "verified"
            wf_state = WorkflowState(workflow.state)
            if wf_state == WorkflowState.RUNNING:
                transition_workflow(
                    db,
                    workflow,
                    WorkflowState.VERIFYING,
                    event_type="workflow.verifying",
                    reason="Late execution result verified.",
                )
                transition_workflow(
                    db,
                    workflow,
                    WorkflowState.SUCCEEDED,
                    event_type="workflow.succeeded",
                    reason="Confirmed late execution settled.",
                )
            elif wf_state == WorkflowState.VERIFYING:
                transition_workflow(
                    db,
                    workflow,
                    WorkflowState.SUCCEEDED,
                    event_type="workflow.succeeded",
                    reason="Confirmed late execution settled.",
                )
        else:
            raw_ver_id = evidence_json.get("verification_record_id")
            if isinstance(raw_ver_id, str):
                try:
                    ver_uuid = uuid.UUID(raw_ver_id)
                except ValueError as exc:
                    raise ExecutionValidationError(
                        "Invalid verification_record_id UUID."
                    ) from exc
                ver = db.get(VerificationRecord, ver_uuid)
                if (
                    ver is None
                    or ver.workflow_id != workflow.id
                    or ver.plan_step_id != step.id
                    or ver.status != "failed"
                    or _as_utc(ver.verified_at) < _as_utc(er.started_at)
                    or str(ver.id) not in proof_ref
                    or not _ver_evidence_matches(ver)
                ):
                    raise ExecutionValidationError(
                        "Authoritative VerificationRecord does not bind to exact execution "
                        "record and attempt."
                    )
            else:
                db.add(
                    VerificationRecord(
                        workflow_id=workflow.id,
                        plan_step_id=step.id,
                        expected_result=step.expected_output,
                        actual_result=json.dumps(er.output_json, sort_keys=True),
                        status="failed",
                        evidence_json={
                            "execution_record_id": str(er.id),
                            "workflow_id": str(workflow.id),
                            "plan_id": str(exec_plan.id),
                            "plan_step_id": str(step.id),
                            "tool_name": step.tool_name,
                            "attempt_number": item.attempt_number,
                            "idempotency_key": expected_idem_key,
                            "input_payload_hash": expected_payload_hash,
                            "resolution_outcome": "CONFIRMED_EXECUTED",
                        },
                        failure_explanation="Confirmed executed late result failed verification.",
                    )
                )
            er.verification_status = "failed"
            er.finished_at = er.finished_at or now
            step.status = "failed"
            wf_state = WorkflowState(workflow.state)
            if wf_state in (WorkflowState.RUNNING, WorkflowState.VERIFYING):
                transition_workflow(
                    db,
                    workflow,
                    WorkflowState.FAILED,
                    event_type="workflow.failed",
                    reason="Confirmed late execution failed verification.",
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

"""Phase 6D.3 Stage 2: Batch preparation, authorization resolution, retry, and cancellation."""

from __future__ import annotations

import uuid
from collections import deque
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.db.models import (
    ApprovalRequest,
    GoalMilestoneDependency,
    Plan,
    PlanningExecutionBatch,
    PlanningExecutionItem,
    PlanningPlan,
    PlanningPlanItem,
    PlanStep,
    User,
    Workflow,
)
from app.orchestration.approvals import (
    ApprovalLifecycleError,
    ApprovalStatus,
    resolve_approval,
    revoke_approval,
)
from app.orchestration.plan_validator import REGISTERED_MOCK_TOOLS
from app.orchestration.policy import compute_step_payload_hash, evaluate_step_policy
from app.orchestration.state_machine import WorkflowState, transition_workflow
from app.services.audit import record_audit_event
from app.services.planning_execution_errors import (
    ACTIVE_OR_UNCERTAIN_ITEM_STATES,
    APPROVAL_EXPIRY_HOURS,
    MAX_BATCH_ITEMS,
    PRE_CLAIM_CANCELABLE_ITEM_STATES,
    TERMINAL_BATCH_STATES,
    ExecutionConflictError,
    ExecutionNotFoundError,
    ExecutionStepSpec,
    ExecutionValidationError,
)
from app.services.planning_lifecycle import PlanningNotFoundError
from app.services.planning_service import _check_freshness, _lock_input_fence, _lock_plan


def is_execution_paused(db: Session, *, user_id: uuid.UUID) -> bool:
    """Return True if the owner has enabled the global execution pause switch."""
    prefs = db.scalar(select(User.preferences_json).where(User.id == user_id))
    return isinstance(prefs, dict) and prefs.get("execution_paused") is True


def get_disabled_tools(db: Session, *, user_id: uuid.UUID) -> set[str]:
    """Return the set of tool names disabled by the owner."""
    prefs = db.scalar(select(User.preferences_json).where(User.id == user_id))
    if not isinstance(prefs, dict):
        return set()
    raw = prefs.get("disabled_tools")
    if not isinstance(raw, list):
        return set()
    return {t for t in raw if isinstance(t, str) and t in REGISTERED_MOCK_TOOLS}


def get_execution_budgets(db: Session, *, user_id: uuid.UUID) -> tuple[int, int, int | None]:
    """Return (max_batch_items, max_chunk_items, daily_token_budget) for the owner."""
    from app.services.planning_execution_errors import MAX_CHUNK_ITEMS

    prefs = db.scalar(select(User.preferences_json).where(User.id == user_id))
    if not isinstance(prefs, dict):
        return MAX_BATCH_ITEMS, MAX_CHUNK_ITEMS, None
    raw = prefs.get("budgets")
    if not isinstance(raw, dict):
        return MAX_BATCH_ITEMS, MAX_CHUNK_ITEMS, None
    batch_cap = raw.get("max_batch_items")
    chunk_cap = raw.get("max_chunk_items")
    token_cap = raw.get("daily_token_budget")
    eff_batch = (
        batch_cap
        if isinstance(batch_cap, int) and 1 <= batch_cap <= MAX_BATCH_ITEMS
        else MAX_BATCH_ITEMS
    )
    eff_chunk = (
        chunk_cap
        if isinstance(chunk_cap, int) and 1 <= chunk_cap <= MAX_CHUNK_ITEMS
        else MAX_CHUNK_ITEMS
    )
    eff_tokens = token_cap if isinstance(token_cap, int) and token_cap >= 100 else None
    return eff_batch, eff_chunk, eff_tokens


def _order_plan_items_topologically(
    db: Session,
    *,
    user_id: uuid.UUID,
    plan_items: list[PlanningPlanItem],
) -> list[PlanningPlanItem]:
    """Order plan items deterministically by milestone dependency DAG then rank_position."""
    if len(plan_items) <= 1:
        return list(plan_items)

    milestone_ids = {item.milestone_id for item in plan_items if item.milestone_id is not None}
    deps_by_ms: dict[uuid.UUID, set[uuid.UUID]] = {}
    if milestone_ids:
        dep_rows = db.scalars(
            select(GoalMilestoneDependency).where(
                GoalMilestoneDependency.user_id == user_id,
                GoalMilestoneDependency.milestone_id.in_(milestone_ids),
                GoalMilestoneDependency.depends_on_milestone_id.in_(milestone_ids),
            )
        ).all()
        for dep in dep_rows:
            deps_by_ms.setdefault(dep.milestone_id, set()).add(dep.depends_on_milestone_id)

    by_id = {item.id: item for item in plan_items}
    in_degree: dict[uuid.UUID, int] = {item.id: 0 for item in plan_items}
    children: dict[uuid.UUID, list[uuid.UUID]] = {item.id: [] for item in plan_items}

    for item in plan_items:
        if item.milestone_id is None:
            continue
        prereq_ms = deps_by_ms.get(item.milestone_id, set())
        for other in plan_items:
            if other.id != item.id and other.milestone_id in prereq_ms:
                in_degree[item.id] += 1
                children[other.id].append(item.id)

    ready = sorted(
        (item_id for item_id, deg in in_degree.items() if deg == 0),
        key=lambda iid: (by_id[iid].rank_position, str(iid)),
    )
    queue: deque[uuid.UUID] = deque(ready)
    ordered: list[PlanningPlanItem] = []

    while queue:
        curr_id = queue.popleft()
        ordered.append(by_id[curr_id])
        newly_ready: list[uuid.UUID] = []
        for child_id in children[curr_id]:
            in_degree[child_id] -= 1
            if in_degree[child_id] == 0:
                newly_ready.append(child_id)
        if newly_ready:
            combined = sorted(
                list(queue) + newly_ready,
                key=lambda iid: (by_id[iid].rank_position, str(iid)),
            )
            queue = deque(combined)

    if len(ordered) != len(plan_items):
        return sorted(plan_items, key=lambda i: (i.rank_position, str(i.id)))
    return ordered


def _require_fresh_approved_plan(
    db: Session,
    *,
    user: User,
    proposal_id: uuid.UUID,
    now: datetime,
) -> PlanningPlan:
    """Lock and verify an APPROVED, unexpired, fresh PlanningPlan."""
    try:
        plan = _lock_plan(db, user_id=user.id, proposal_id=proposal_id)
    except PlanningNotFoundError as exc:
        raise ExecutionNotFoundError("Planning proposal not found.") from exc

    if plan.status != "APPROVED":
        raise ExecutionConflictError(
            f"Planning proposal must be APPROVED before execution (status={plan.status})."
        )
    is_stale, is_expired, reason = _check_freshness(db, user=user, plan=plan, now=now)
    if is_expired:
        raise ExecutionConflictError(reason or "Planning proposal has expired.")
    if is_stale:
        raise ExecutionConflictError(reason or "Planning proposal is stale.")
    return plan


def _create_workflow_and_evaluate(
    db: Session,
    *,
    user: User,
    plan: PlanningPlan,
    plan_item: PlanningPlanItem,
    spec: ExecutionStepSpec,
    attempt_number: int,
    now: datetime,
) -> tuple[Workflow, str, str | None]:
    """Create Workflow/Plan/PlanStep, evaluate policy, and create A2 ApprovalRequest if gated."""
    wf = Workflow(
        id=uuid.uuid4(),
        user_id=user.id,
        goal_id=plan_item.goal_id,
        original_request=f"Execute plan item '{plan_item.task_title or plan_item.id}'",
        state=WorkflowState.PLANNING.value,
        metadata_json={
            "planning_plan_id": str(plan.id),
            "planning_plan_item_id": str(plan_item.id),
            "attempt_number": attempt_number,
        },
    )
    exec_plan = Plan(
        id=uuid.uuid4(),
        workflow_id=wf.id,
        goal=f"Plan item {plan_item.id} (attempt {attempt_number})",
        validation_status="valid",
    )
    step = PlanStep(
        id=uuid.uuid4(),
        plan_id=exec_plan.id,
        step_key="step_1",
        step_order=1,
        title=plan_item.task_title or f"Execute task {plan_item.task_id}",
        description=f"Controlled execution for planning item {plan_item.id}",
        dependencies_json=[],
        required_capability=spec.required_capability,
        risk_class=spec.risk_class,
        expected_output=spec.expected_output,
        verification_criteria=spec.verification_criteria,
        tool_name=spec.tool_name,
        tool_args_json=dict(spec.tool_args),
        status="planned",
    )
    db.add_all([wf, exec_plan, step])
    db.flush()

    if spec.tool_name not in REGISTERED_MOCK_TOOLS:
        step.policy_decision = "DENY"
        step.policy_reason = f"Tool '{spec.tool_name}' is not in REGISTERED_MOCK_TOOLS."
        step.status = "blocked"
        transition_workflow(
            db,
            wf,
            WorkflowState.BLOCKED,
            event_type="workflow.blocked",
            reason=step.policy_reason,
        )
        return wf, "BLOCKED", step.policy_reason

    if spec.tool_name in get_disabled_tools(db, user_id=user.id):
        step.policy_decision = "DENY"
        step.policy_reason = f"Tool '{spec.tool_name}' is disabled by owner safety control."
        step.status = "blocked"
        transition_workflow(
            db,
            wf,
            WorkflowState.BLOCKED,
            event_type="workflow.blocked",
            reason=step.policy_reason,
        )
        return wf, "BLOCKED", step.policy_reason

    evaluation = evaluate_step_policy(user=user, workflow=wf, step=step)
    step.policy_decision = evaluation.decision
    step.policy_reason = evaluation.reason

    if evaluation.decision == "DENY":
        step.status = "blocked"
        transition_workflow(
            db,
            wf,
            WorkflowState.BLOCKED,
            event_type="workflow.blocked",
            reason=evaluation.reason,
        )
        return wf, "BLOCKED", evaluation.reason

    if evaluation.decision == "REQUIRE_APPROVAL":
        payload_hash = compute_step_payload_hash(step)
        approval = ApprovalRequest(
            id=uuid.uuid4(),
            user_id=user.id,
            workflow_id=wf.id,
            plan_id=exec_plan.id,
            plan_step_id=step.id,
            risk_class=spec.risk_class,
            capability=spec.required_capability,
            action_payload_json={
                "tool_name": spec.tool_name,
                "tool_args": dict(spec.tool_args),
                "planning_plan_item_id": str(plan_item.id),
            },
            payload_hash=payload_hash,
            reason=evaluation.reason,
            status=ApprovalStatus.PENDING.value,
            expires_at=now + timedelta(hours=APPROVAL_EXPIRY_HOURS),
        )
        db.add(approval)
        step.status = "awaiting_approval"
        transition_workflow(
            db,
            wf,
            WorkflowState.WAITING_APPROVAL,
            event_type="workflow.waiting_approval",
            reason=evaluation.reason,
        )
        return wf, "AWAITING_APPROVAL", None

    step.status = "approved"
    transition_workflow(
        db,
        wf,
        WorkflowState.READY,
        event_type="workflow.ready",
        reason="A0/A1 policy allowed; awaiting explicit user run().",
    )
    return wf, "READY", None


def prepare_execution_batch(
    db: Session,
    *,
    user: User,
    proposal_id: uuid.UUID,
    idempotency_key: str,
    item_specs: dict[uuid.UUID, ExecutionStepSpec] | None = None,
    max_items: int = MAX_BATCH_ITEMS,
) -> PlanningExecutionBatch:
    """Tx1: Prepare an execution batch from an APPROVED, fresh PlanningPlan.

    Lock order: planning_input_fences -> planning_plans.
    Never executes tools.
    """
    if not idempotency_key.strip():
        raise ExecutionValidationError("idempotency_key is required.")
    if max_items < 1 or max_items > MAX_BATCH_ITEMS:
        raise ExecutionValidationError(f"max_items must be between 1 and {MAX_BATCH_ITEMS}.")

    _lock_input_fence(db, user_id=user.id)

    existing_batch = db.scalar(
        select(PlanningExecutionBatch)
        .options(selectinload(PlanningExecutionBatch.items))
        .where(
            PlanningExecutionBatch.user_id == user.id,
            PlanningExecutionBatch.idempotency_key == idempotency_key,
        )
    )
    if existing_batch is not None:
        if existing_batch.planning_plan_id != proposal_id:
            raise ExecutionConflictError(
                "idempotency_key is already bound to a different planning proposal."
            )
        return existing_batch

    if is_execution_paused(db, user_id=user.id):
        raise ExecutionConflictError("Execution is globally paused by owner safety control.")

    now = datetime.now(UTC)
    plan = _require_fresh_approved_plan(db, user=user, proposal_id=proposal_id, now=now)

    if not plan.items:
        raise ExecutionValidationError("Approved planning proposal contains no items.")
    owner_batch_cap, _, _ = get_execution_budgets(db, user_id=user.id)
    effective_max_items = min(max_items, owner_batch_cap)
    if len(plan.items) > effective_max_items:
        raise ExecutionValidationError(
            f"Planning proposal has {len(plan.items)} items, exceeding bound {effective_max_items}."
        )

    ordered_items = _order_plan_items_topologically(
        db, user_id=user.id, plan_items=list(plan.items)
    )
    plan_item_ids = [pi.id for pi in ordered_items]
    active_conflicts = set(
        db.scalars(
            select(PlanningExecutionItem.planning_plan_item_id).where(
                PlanningExecutionItem.planning_plan_item_id.in_(plan_item_ids),
                PlanningExecutionItem.execution_status.notin_(
                    ("CANCELLED", "FAILED", "BLOCKED", "SKIPPED")
                ),
            )
        ).all()
    )
    if active_conflicts:
        raise ExecutionConflictError(
            "One or more planning items already have an active execution attempt."
        )

    batch_id = uuid.uuid4()
    eligible_count = 0
    blocked_count = 0
    awaiting_approval_count = 0
    specs = item_specs or {}
    prepared_rows: list[tuple[PlanningPlanItem, uuid.UUID | None, str, str | None]] = []

    for plan_item in ordered_items:
        if plan_item.bucket == "blocked" or plan_item.task_id is None:
            blocked_count += 1
            reason = (
                "Plan item bucket is blocked."
                if plan_item.bucket == "blocked"
                else "Plan item is not linked to a Task."
            )
            prepared_rows.append((plan_item, None, "BLOCKED", reason))
            continue

        spec = specs.get(plan_item.id, ExecutionStepSpec())
        wf, item_status, blocker_reason = _create_workflow_and_evaluate(
            db,
            user=user,
            plan=plan,
            plan_item=plan_item,
            spec=spec,
            attempt_number=1,
            now=now,
        )
        if item_status == "BLOCKED":
            blocked_count += 1
        else:
            eligible_count += 1
            if item_status == "AWAITING_APPROVAL":
                awaiting_approval_count += 1
        prepared_rows.append((plan_item, wf.id, item_status, blocker_reason))

    if eligible_count == 0:
        batch_status = "FAILED"
        failure_reason: str | None = "No eligible items in planning proposal."
    elif awaiting_approval_count > 0:
        batch_status = "AWAITING_AUTHORIZATION"
        failure_reason = None
    else:
        batch_status = "AUTHORIZED"
        failure_reason = None

    batch = PlanningExecutionBatch(
        id=batch_id,
        user_id=user.id,
        planning_plan_id=plan.id,
        planning_plan_version=plan.plan_version,
        source_state_hash=plan.source_state_hash,
        status=batch_status,
        idempotency_key=idempotency_key,
        total_items=len(ordered_items),
        eligible_items=eligible_count,
        blocked_items=blocked_count,
        failure_reason=failure_reason,
    )
    db.add(batch)
    db.flush()

    for plan_item, wf_id, item_status, blocker_reason in prepared_rows:
        if item_status == "BLOCKED":
            db.add(
                PlanningExecutionItem(
                    id=uuid.uuid4(),
                    user_id=user.id,
                    batch_id=batch.id,
                    planning_plan_id=plan.id,
                    planning_plan_item_id=plan_item.id,
                    task_id=plan_item.task_id,
                    goal_id=plan_item.goal_id,
                    milestone_id=plan_item.milestone_id,
                    workflow_id=wf_id,
                    execution_status="BLOCKED",
                    attempt_number=1,
                    idempotency_key=f"{batch.id}:{plan_item.id}:attempt:1",
                    blocker_reason=blocker_reason,
                )
            )
            continue

        exec_item = PlanningExecutionItem(
            id=uuid.uuid4(),
            user_id=user.id,
            batch_id=batch.id,
            planning_plan_id=plan.id,
            planning_plan_item_id=plan_item.id,
            task_id=plan_item.task_id,
            goal_id=plan_item.goal_id,
            milestone_id=plan_item.milestone_id,
            workflow_id=wf_id,
            execution_status="PENDING_ELIGIBILITY",
            attempt_number=1,
            idempotency_key=f"{batch.id}:{plan_item.id}:attempt:1",
            blocker_reason=blocker_reason,
        )
        db.add(exec_item)
        db.flush()
        exec_item.execution_status = "WORKFLOW_CREATED"
        db.flush()
        exec_item.execution_status = item_status
        db.flush()

    record_audit_event(
        db,
        actor_id=user.id,
        event_type="planning_execution.prepared",
        entity_type="planning_execution_batch",
        entity_id=batch.id,
        metadata={
            "planning_plan_id": str(plan.id),
            "status": batch.status,
            "total_items": batch.total_items,
            "eligible_items": batch.eligible_items,
            "blocked_items": batch.blocked_items,
        },
    )
    db.flush()
    return batch


def resolve_execution_approval(
    db: Session,
    *,
    user: User,
    batch_id: uuid.UUID,
    approval_id: uuid.UUID,
    decision: Literal["approve", "reject"],
) -> ApprovalRequest:
    """Tx2: Resolve an A2 ApprovalRequest after revalidating plan freshness under fence lock.

    Lock order: planning_input_fences -> planning_plans -> planning_execution_batches
    -> planning_execution_items -> workflows -> approval_requests.
    """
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
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        batch_stmt = batch_stmt.with_for_update()
    batch = db.scalar(batch_stmt)
    if batch is None:
        raise ExecutionNotFoundError("Execution batch not found.")

    if plan.source_state_hash != batch.source_state_hash:
        raise ExecutionConflictError("Planning source changed since batch preparation.")

    if batch.status in TERMINAL_BATCH_STATES or batch.status == "CANCELLING":
        raise ExecutionConflictError(
            f"Cannot resolve approval for batch in status '{batch.status}'."
        )

    approval_lookup = db.scalar(
        select(ApprovalRequest.workflow_id).where(
            ApprovalRequest.id == approval_id,
            ApprovalRequest.user_id == user.id,
        )
    )
    if approval_lookup is None:
        raise ExecutionNotFoundError("Approval request not found.")

    item_stmt = select(PlanningExecutionItem).where(
        PlanningExecutionItem.batch_id == batch.id,
        PlanningExecutionItem.user_id == user.id,
        PlanningExecutionItem.workflow_id == approval_lookup,
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        item_stmt = item_stmt.with_for_update()
    item = db.scalar(item_stmt)
    if item is None:
        raise ExecutionNotFoundError("Approval request is not associated with this batch.")

    wf_stmt = select(Workflow).where(
        Workflow.id == approval_lookup, Workflow.user_id == user.id
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        wf_stmt = wf_stmt.with_for_update()
    workflow = db.scalar(wf_stmt)
    if workflow is None:
        raise ExecutionNotFoundError("Associated workflow not found.")

    approval_stmt = select(ApprovalRequest).where(
        ApprovalRequest.id == approval_id,
        ApprovalRequest.user_id == user.id,
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        approval_stmt = approval_stmt.with_for_update()
    approval = db.scalar(approval_stmt)
    if approval is None:
        raise ExecutionNotFoundError("Approval request not found.")

    try:
        resolved = resolve_approval(
            db, workflow=workflow, approval=approval, user=user, decision=decision
        )
    except ApprovalLifecycleError as exc:
        raise ExecutionConflictError(str(exc)) from exc

    if decision == "approve":
        item.execution_status = "READY"
        db.flush()
        remaining_awaiting = db.scalar(
            select(PlanningExecutionItem.id).where(
                PlanningExecutionItem.batch_id == batch.id,
                PlanningExecutionItem.execution_status == "AWAITING_APPROVAL",
            )
        )
        if remaining_awaiting is None and batch.status == "AWAITING_AUTHORIZATION":
            batch.status = "AUTHORIZED"
    else:
        item.execution_status = "CANCELLED"
        item.blocker_reason = "Human approval rejected."
        db.flush()
        remaining_ready_or_awaiting = db.scalar(
            select(PlanningExecutionItem.id).where(
                PlanningExecutionItem.batch_id == batch.id,
                PlanningExecutionItem.execution_status.in_(("AWAITING_APPROVAL", "READY")),
            )
        )
        if remaining_ready_or_awaiting is None and batch.status == "AWAITING_AUTHORIZATION":
            batch.status = "CANCELLED"

    record_audit_event(
        db,
        actor_id=user.id,
        event_type=f"planning_execution.approval_{decision}d",
        entity_type="planning_execution_batch",
        entity_id=batch.id,
        metadata={"item_id": str(item.id), "approval_id": str(approval.id)},
    )
    db.flush()
    return resolved


def create_retry_batch(
    db: Session,
    *,
    user: User,
    batch_id: uuid.UUID,
    item_id: uuid.UUID,
    idempotency_key: str,
    item_spec: ExecutionStepSpec | None = None,
) -> tuple[PlanningExecutionBatch, PlanningExecutionItem]:
    """Create a new retry batch and linked attempt for a FAILED/NOT_EXECUTED item.

    Lock order: planning_input_fences -> planning_plans -> planning_execution_batches
    -> planning_execution_items.
    """
    if not idempotency_key.strip():
        raise ExecutionValidationError("idempotency_key is required.")

    _lock_input_fence(db, user_id=user.id)

    existing_retry_batch = db.scalar(
        select(PlanningExecutionBatch)
        .options(selectinload(PlanningExecutionBatch.items))
        .where(
            PlanningExecutionBatch.user_id == user.id,
            PlanningExecutionBatch.idempotency_key == idempotency_key,
        )
    )
    if existing_retry_batch is not None:
        matching_item = next(
            (i for i in existing_retry_batch.items if i.retried_from_item_id == item_id),
            None,
        )
        if existing_retry_batch.retry_of_batch_id != batch_id or matching_item is None:
            raise ExecutionConflictError(
                "idempotency_key is already bound to a different retry batch or item."
            )
        return existing_retry_batch, matching_item

    plan_id_for_batch = db.scalar(
        select(PlanningExecutionBatch.planning_plan_id).where(
            PlanningExecutionBatch.id == batch_id,
            PlanningExecutionBatch.user_id == user.id,
        )
    )
    if plan_id_for_batch is None:
        raise ExecutionNotFoundError("Source execution batch not found.")

    now = datetime.now(UTC)
    plan = _require_fresh_approved_plan(db, user=user, proposal_id=plan_id_for_batch, now=now)

    src_batch_stmt = select(PlanningExecutionBatch).where(
        PlanningExecutionBatch.id == batch_id,
        PlanningExecutionBatch.user_id == user.id,
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        src_batch_stmt = src_batch_stmt.with_for_update()
    src_batch = db.scalar(src_batch_stmt)
    if src_batch is None:
        raise ExecutionNotFoundError("Source execution batch not found.")

    if plan.source_state_hash != src_batch.source_state_hash:
        raise ExecutionConflictError("Planning source changed; cannot retry against stale plan.")

    src_item_stmt = select(PlanningExecutionItem).where(
        PlanningExecutionItem.id == item_id,
        PlanningExecutionItem.batch_id == src_batch.id,
        PlanningExecutionItem.user_id == user.id,
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        src_item_stmt = src_item_stmt.with_for_update()
    src_item = db.scalar(src_item_stmt)
    if src_item is None:
        raise ExecutionNotFoundError("Source execution item not found.")

    if (
        src_item.execution_status != "FAILED"
        or src_item.execution_outcome != "NOT_EXECUTED"
        or not src_item.retry_eligible
    ):
        raise ExecutionConflictError(
            "Item is not retry-eligible (requires FAILED / NOT_EXECUTED / retry_eligible=true)."
        )

    existing_descendant = db.scalar(
        select(PlanningExecutionItem.id).where(
            PlanningExecutionItem.retried_from_item_id == src_item.id
        )
    )
    if existing_descendant is not None:
        raise ExecutionConflictError("Source item has already been retried.")

    plan_item = db.scalar(
        select(PlanningPlanItem).where(
            PlanningPlanItem.id == src_item.planning_plan_item_id,
            PlanningPlanItem.plan_id == plan.id,
            PlanningPlanItem.user_id == user.id,
        )
    )
    if plan_item is None:
        raise ExecutionNotFoundError("Associated planning item not found.")

    spec = item_spec or ExecutionStepSpec()
    next_attempt = src_item.attempt_number + 1
    wf, item_status, blocker_reason = _create_workflow_and_evaluate(
        db,
        user=user,
        plan=plan,
        plan_item=plan_item,
        spec=spec,
        attempt_number=next_attempt,
        now=now,
    )

    batch_status = (
        "FAILED"
        if item_status == "BLOCKED"
        else ("AWAITING_AUTHORIZATION" if item_status == "AWAITING_APPROVAL" else "AUTHORIZED")
    )
    retry_batch = PlanningExecutionBatch(
        id=uuid.uuid4(),
        user_id=user.id,
        planning_plan_id=plan.id,
        planning_plan_version=plan.plan_version,
        source_state_hash=plan.source_state_hash,
        retry_of_batch_id=src_batch.id,
        status=batch_status,
        idempotency_key=idempotency_key,
        total_items=1,
        eligible_items=0 if item_status == "BLOCKED" else 1,
        blocked_items=1 if item_status == "BLOCKED" else 0,
    )
    db.add(retry_batch)
    db.flush()

    retry_item = PlanningExecutionItem(
        id=uuid.uuid4(),
        user_id=user.id,
        batch_id=retry_batch.id,
        planning_plan_id=plan.id,
        planning_plan_item_id=plan_item.id,
        retried_from_item_id=src_item.id,
        task_id=src_item.task_id,
        goal_id=src_item.goal_id,
        milestone_id=src_item.milestone_id,
        workflow_id=wf.id,
        execution_status="BLOCKED" if item_status == "BLOCKED" else "PENDING_ELIGIBILITY",
        attempt_number=next_attempt,
        idempotency_key=f"{retry_batch.id}:{plan_item.id}:attempt:{next_attempt}",
        blocker_reason=blocker_reason,
    )
    db.add(retry_item)
    db.flush()
    if item_status != "BLOCKED":
        retry_item.execution_status = "WORKFLOW_CREATED"
        db.flush()
        retry_item.execution_status = item_status
        db.flush()

    record_audit_event(
        db,
        actor_id=user.id,
        event_type="planning_execution.retry_created",
        entity_type="planning_execution_batch",
        entity_id=retry_batch.id,
        metadata={
            "retry_of_batch_id": str(src_batch.id),
            "retried_from_item_id": str(src_item.id),
            "new_item_id": str(retry_item.id),
            "attempt_number": next_attempt,
        },
    )
    db.flush()
    return retry_batch, retry_item


def cancel_execution_batch(
    db: Session,
    *,
    user: User,
    batch_id: uuid.UUID,
) -> PlanningExecutionBatch:
    """Cancel unstarted items and revoke unconsumed approvals without cancelling in-flight work.

    Lock order: planning_execution_batches -> planning_execution_items (by id)
    -> workflows -> approval_requests.
    """
    batch_stmt = select(PlanningExecutionBatch).where(
        PlanningExecutionBatch.id == batch_id,
        PlanningExecutionBatch.user_id == user.id,
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        batch_stmt = batch_stmt.with_for_update()
    batch = db.scalar(batch_stmt)
    if batch is None:
        raise ExecutionNotFoundError("Execution batch not found.")

    if batch.status in TERMINAL_BATCH_STATES:
        raise ExecutionConflictError(f"Batch is already in terminal state '{batch.status}'.")

    items_stmt = (
        select(PlanningExecutionItem)
        .where(PlanningExecutionItem.batch_id == batch.id)
        .order_by(PlanningExecutionItem.id)
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        items_stmt = items_stmt.with_for_update()
    items = list(db.scalars(items_stmt).all())

    wf_ids_to_cancel: list[uuid.UUID] = []
    for item in items:
        if item.execution_status in PRE_CLAIM_CANCELABLE_ITEM_STATES:
            item.execution_status = "CANCELLED"
            item.blocker_reason = item.blocker_reason or "Batch cancelled before claim."
            if item.workflow_id is not None:
                wf_ids_to_cancel.append(item.workflow_id)

    if wf_ids_to_cancel:
        approvals_stmt = select(ApprovalRequest).where(
            ApprovalRequest.workflow_id.in_(wf_ids_to_cancel),
            ApprovalRequest.user_id == user.id,
            ApprovalRequest.status.in_(
                (ApprovalStatus.PENDING.value, ApprovalStatus.APPROVED.value)
            ),
        )
        if db.bind is not None and db.bind.dialect.name == "postgresql":
            approvals_stmt = approvals_stmt.with_for_update()
        for approval in db.scalars(approvals_stmt).all():
            wf = db.get(Workflow, approval.workflow_id)
            if wf is not None:
                revoke_approval(db, workflow=wf, approval=approval, user=user)

        wfs_stmt = select(Workflow).where(
            Workflow.id.in_(wf_ids_to_cancel),
            Workflow.user_id == user.id,
        )
        if db.bind is not None and db.bind.dialect.name == "postgresql":
            wfs_stmt = wfs_stmt.with_for_update()
        for wf in db.scalars(wfs_stmt).all():
            if WorkflowState(wf.state) in (
                WorkflowState.PLANNING,
                WorkflowState.WAITING_APPROVAL,
                WorkflowState.READY,
            ):
                transition_workflow(
                    db,
                    wf,
                    WorkflowState.CANCELLED,
                    event_type="workflow.cancelled",
                    reason="Execution batch cancelled before claim.",
                )
                step = (
                    db.scalar(select(PlanStep).where(PlanStep.plan_id == wf.plan.id))
                    if wf.plan is not None
                    else None
                )
                if step is not None and step.status in ("planned", "approved", "awaiting_approval"):
                    step.status = "skipped"

    has_active_or_uncertain = any(
        i.execution_status in ACTIVE_OR_UNCERTAIN_ITEM_STATES for i in items
    )
    has_verified = any(i.execution_status in ("VERIFIED", "RECONCILED") for i in items)
    has_executed = any(i.execution_outcome == "EXECUTED" for i in items)

    if has_active_or_uncertain:
        batch.status = "CANCELLING"
    elif has_verified:
        batch.status = "PARTIAL_SUCCESS"
        batch.active_chunk_token = None
        batch.chunk_owner_id = None
        batch.chunk_lease_acquired_at = None
        batch.chunk_lease_expires_at = None
    elif has_executed:
        batch.status = "FAILED"
        batch.active_chunk_token = None
        batch.chunk_owner_id = None
        batch.chunk_lease_acquired_at = None
        batch.chunk_lease_expires_at = None
    else:
        batch.status = "CANCELLED"
        batch.active_chunk_token = None
        batch.chunk_owner_id = None
        batch.chunk_lease_acquired_at = None
        batch.chunk_lease_expires_at = None

    record_audit_event(
        db,
        actor_id=user.id,
        event_type="planning_execution.batch_cancelled",
        entity_type="planning_execution_batch",
        entity_id=batch.id,
        metadata={"resulting_status": batch.status},
    )
    db.flush()
    return batch

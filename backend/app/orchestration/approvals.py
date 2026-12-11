"""Approval lifecycle state machine, resolution, revocation, and atomic consumption."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.db.models import ApprovalRequest, Plan, PlanStep, User, Workflow
from app.orchestration.policy import compute_step_payload_hash, validate_approval_for_step
from app.orchestration.state_machine import WorkflowState, transition_workflow
from app.services.audit import record_audit_event


class ApprovalStatus(StrEnum):
    """Supported approval lifecycle states."""

    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"
    CONSUMED = "CONSUMED"


ALLOWED_APPROVAL_TRANSITIONS: dict[ApprovalStatus, frozenset[ApprovalStatus]] = {
    ApprovalStatus.PENDING: frozenset(
        {
            ApprovalStatus.APPROVED,
            ApprovalStatus.REJECTED,
            ApprovalStatus.EXPIRED,
            ApprovalStatus.REVOKED,
        }
    ),
    ApprovalStatus.APPROVED: frozenset(
        {
            ApprovalStatus.CONSUMED,
            ApprovalStatus.REVOKED,
            ApprovalStatus.EXPIRED,
        }
    ),
    ApprovalStatus.REJECTED: frozenset(),
    ApprovalStatus.EXPIRED: frozenset(),
    ApprovalStatus.REVOKED: frozenset(),
    ApprovalStatus.CONSUMED: frozenset(),
}


class ApprovalLifecycleError(Exception):
    """Base error for invalid approval state transitions or authorization failures."""


class InvalidApprovalTransitionError(ApprovalLifecycleError):
    """Raised when an approval transition is not permitted."""


class ApprovalValidationError(ApprovalLifecycleError):
    """Raised when an approval is missing, expired, tampered, or owned by another user."""


def _transition_approval(
    db: Session,
    approval: ApprovalRequest,
    to_status: ApprovalStatus,
) -> None:
    current = ApprovalStatus(approval.status)
    if to_status not in ALLOWED_APPROVAL_TRANSITIONS[current]:
        raise InvalidApprovalTransitionError(
            f"Invalid approval transition: {current} -> {to_status}"
        )

    now = datetime.now(UTC)
    values: dict[str, Any] = {"status": to_status.value}
    if to_status in (ApprovalStatus.APPROVED, ApprovalStatus.REJECTED):
        values["resolved_at"] = now
        values["decision"] = "approved" if to_status == ApprovalStatus.APPROVED else "rejected"
    if to_status == ApprovalStatus.REVOKED:
        values["revoked_at"] = now
    if to_status == ApprovalStatus.CONSUMED:
        values["consumed_at"] = now

    stmt = (
        update(ApprovalRequest)
        .where(
            ApprovalRequest.id == approval.id,
            ApprovalRequest.status == current.value,
        )
        .values(**values)
    )
    result = cast(CursorResult[Any], db.execute(stmt))
    if result.rowcount != 1:
        raise InvalidApprovalTransitionError(
            f"Concurrent approval modification prevented for approval {approval.id}."
        )

    approval.status = to_status.value
    for key, val in values.items():
        setattr(approval, key, val)


def _is_expired(approval: ApprovalRequest) -> bool:
    if approval.expires_at is None:
        return False
    exp = (
        approval.expires_at.replace(tzinfo=UTC)
        if approval.expires_at.tzinfo is None
        else approval.expires_at.astimezone(UTC)
    )
    return exp <= datetime.now(UTC)


def resolve_approval(
    db: Session,
    *,
    workflow: Workflow,
    approval: ApprovalRequest,
    user: User,
    decision: Literal["approve", "reject"],
) -> ApprovalRequest:
    """Resolve a PENDING approval once; transitions workflow to READY or BLOCKED."""
    if workflow.user_id != user.id or approval.user_id != user.id:
        raise ApprovalValidationError("Only the workflow owner can resolve an approval.")
    if approval.workflow_id != workflow.id:
        raise ApprovalValidationError("Approval does not belong to this workflow.")

    if WorkflowState(workflow.state) != WorkflowState.WAITING_APPROVAL:
        raise InvalidApprovalTransitionError(
            f"Workflow is in state '{workflow.state}', not WAITING_APPROVAL."
        )

    if ApprovalStatus(approval.status) != ApprovalStatus.PENDING:
        raise InvalidApprovalTransitionError(
            f"Approval has already been resolved or closed (status={approval.status})."
        )

    step = db.get(PlanStep, approval.plan_step_id)
    if step is None:
        raise ApprovalValidationError("Associated plan step not found.")

    if _is_expired(approval):
        _transition_approval(db, approval, ApprovalStatus.EXPIRED)
        step.status = "blocked"
        workflow.failure_info_json = {
            "error_class": "ApprovalExpired",
            "reason": "Approval expired before resolution.",
        }
        workflow.current_step = None
        transition_workflow(
            db,
            workflow,
            WorkflowState.EXPIRED,
            event_type="approval.expired",
            reason="Approval expired before user resolution.",
        )
        record_audit_event(
            db,
            actor_id=user.id,
            event_type="approval.expired",
            entity_type="approval_request",
            entity_id=approval.id,
        )
        raise ApprovalValidationError("Approval has expired.")

    # Verify payload has not been altered since approval request creation
    if approval.payload_hash != compute_step_payload_hash(step):
        raise ApprovalValidationError("Step payload changed since approval was requested.")

    if decision == "approve":
        _transition_approval(db, approval, ApprovalStatus.APPROVED)
        approval.decided_by_user_id = user.id
        step.status = "approved"
        record_audit_event(
            db,
            actor_id=user.id,
            event_type="approval.approved",
            entity_type="approval_request",
            entity_id=approval.id,
            metadata={"workflow_id": str(workflow.id), "step_id": str(step.id)},
        )

        # Transition workflow to READY only if no pending approvals remain
        remaining_pending = db.scalar(
            select(ApprovalRequest.id).where(
                ApprovalRequest.workflow_id == workflow.id,
                ApprovalRequest.status == ApprovalStatus.PENDING.value,
            )
        )
        if remaining_pending is None:
            workflow.current_step = None
            transition_workflow(
                db,
                workflow,
                WorkflowState.READY,
                event_type="workflow.ready",
                reason="All required human approvals granted; awaiting explicit execution.",
            )
    else:
        _transition_approval(db, approval, ApprovalStatus.REJECTED)
        approval.decided_by_user_id = user.id
        step.status = "blocked"
        workflow.current_step = None
        workflow.failure_info_json = {
            "error_class": "ApprovalRejected",
            "reason": f"Approval rejected for step '{step.step_key}'.",
        }
        transition_workflow(
            db,
            workflow,
            WorkflowState.BLOCKED,
            event_type="approval.rejected",
            reason=f"User rejected approval for step '{step.step_key}'.",
        )
        record_audit_event(
            db,
            actor_id=user.id,
            event_type="approval.rejected",
            entity_type="approval_request",
            entity_id=approval.id,
            metadata={"workflow_id": str(workflow.id), "step_id": str(step.id)},
        )

    db.flush()
    return approval


def revoke_approval(
    db: Session,
    *,
    workflow: Workflow,
    approval: ApprovalRequest,
    user: User,
) -> ApprovalRequest:
    """Revoke a PENDING or APPROVED approval and block the workflow if not yet running."""
    if workflow.user_id != user.id or approval.user_id != user.id:
        raise ApprovalValidationError("Only the workflow owner can revoke an approval.")
    if approval.workflow_id != workflow.id:
        raise ApprovalValidationError("Approval does not belong to this workflow.")

    _transition_approval(db, approval, ApprovalStatus.REVOKED)
    step = db.get(PlanStep, approval.plan_step_id)
    if step is not None:
        step.status = "blocked"

    if WorkflowState(workflow.state) in (WorkflowState.WAITING_APPROVAL, WorkflowState.READY):
        workflow.current_step = None
        workflow.failure_info_json = {
            "error_class": "ApprovalRevoked",
            "reason": "Required approval was revoked by user.",
        }
        transition_workflow(
            db,
            workflow,
            WorkflowState.BLOCKED,
            event_type="approval.revoked",
            reason="Approval revoked by user.",
        )

    record_audit_event(
        db,
        actor_id=user.id,
        event_type="approval.revoked",
        entity_type="approval_request",
        entity_id=approval.id,
        metadata={"workflow_id": str(workflow.id)},
    )
    db.flush()
    return approval


def verify_and_consume_approval(
    db: Session,
    *,
    user: User,
    workflow: Workflow,
    plan: Plan,
    step: PlanStep,
) -> ApprovalRequest:
    """Validate and atomically consume an APPROVED ApprovalRequest right before step execution."""
    approval = db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.workflow_id == workflow.id,
            ApprovalRequest.plan_step_id == step.id,
        )
    )
    if approval is None:
        raise ApprovalValidationError(
            f"Missing required approval for step '{step.step_key}'."
        )

    if approval.plan_id is not None and approval.plan_id != plan.id:
        raise ApprovalValidationError("Approval is bound to a different plan.")

    if _is_expired(approval) and approval.status in (
        ApprovalStatus.PENDING.value,
        ApprovalStatus.APPROVED.value,
    ):
        _transition_approval(db, approval, ApprovalStatus.EXPIRED)
        raise ApprovalValidationError("Approval has expired.")

    ok, reason = validate_approval_for_step(
        approval=approval, user=user, workflow=workflow, step=step
    )
    if not ok:
        raise ApprovalValidationError(reason)

    _transition_approval(db, approval, ApprovalStatus.CONSUMED)
    record_audit_event(
        db,
        actor_id=user.id,
        event_type="approval.consumed",
        entity_type="approval_request",
        entity_id=approval.id,
        metadata={"workflow_id": str(workflow.id), "step_id": str(step.id)},
    )
    return approval

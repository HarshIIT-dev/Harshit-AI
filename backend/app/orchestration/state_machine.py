"""Explicit deterministic workflow state machine and transition table."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, cast

from sqlalchemy import update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.db.models import Workflow, WorkflowEvent


class WorkflowState(StrEnum):
    """All valid persistent workflow states."""

    CREATED = "CREATED"
    VALIDATING = "VALIDATING"
    PLANNING = "PLANNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    READY = "READY"
    RUNNING = "RUNNING"
    VERIFYING = "VERIFYING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    BLOCKED = "BLOCKED"


TERMINAL_STATES: frozenset[WorkflowState] = frozenset(
    {
        WorkflowState.SUCCEEDED,
        WorkflowState.FAILED,
        WorkflowState.CANCELLED,
        WorkflowState.EXPIRED,
        WorkflowState.BLOCKED,
    }
)

ALLOWED_TRANSITIONS: dict[WorkflowState, frozenset[WorkflowState]] = {
    WorkflowState.CREATED: frozenset(
        {
            WorkflowState.VALIDATING,
            WorkflowState.CANCELLED,
            WorkflowState.EXPIRED,
            WorkflowState.FAILED,
        }
    ),
    WorkflowState.VALIDATING: frozenset(
        {
            WorkflowState.PLANNING,
            WorkflowState.BLOCKED,
            WorkflowState.FAILED,
            WorkflowState.CANCELLED,
            WorkflowState.EXPIRED,
        }
    ),
    WorkflowState.PLANNING: frozenset(
        {
            WorkflowState.WAITING_APPROVAL,
            WorkflowState.READY,
            WorkflowState.BLOCKED,
            WorkflowState.FAILED,
            WorkflowState.CANCELLED,
            WorkflowState.EXPIRED,
        }
    ),
    WorkflowState.WAITING_APPROVAL: frozenset(
        {
            WorkflowState.READY,
            WorkflowState.BLOCKED,
            WorkflowState.CANCELLED,
            WorkflowState.EXPIRED,
        }
    ),
    WorkflowState.READY: frozenset(
        {
            WorkflowState.RUNNING,
            WorkflowState.BLOCKED,
            WorkflowState.CANCELLED,
            WorkflowState.EXPIRED,
        }
    ),
    WorkflowState.RUNNING: frozenset(
        {
            WorkflowState.VERIFYING,
            WorkflowState.FAILED,
            WorkflowState.BLOCKED,
            WorkflowState.CANCELLED,
            WorkflowState.EXPIRED,
        }
    ),
    WorkflowState.VERIFYING: frozenset(
        {
            WorkflowState.SUCCEEDED,
            WorkflowState.FAILED,
            WorkflowState.BLOCKED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.SUCCEEDED: frozenset(),
    WorkflowState.FAILED: frozenset(),
    WorkflowState.CANCELLED: frozenset(),
    WorkflowState.EXPIRED: frozenset(),
    WorkflowState.BLOCKED: frozenset(),
}


class InvalidStateTransitionError(Exception):
    """Raised when a workflow attempts a transition not permitted by ALLOWED_TRANSITIONS."""

    def __init__(self, from_state: WorkflowState, to_state: WorkflowState) -> None:
        self.from_state = from_state
        self.to_state = to_state
        super().__init__(f"Invalid workflow state transition: {from_state} -> {to_state}")


class ConcurrentWorkflowModificationError(Exception):
    """Raised when optimistic concurrency check on state_version fails."""

    def __init__(self, workflow_id: Any, expected_version: int) -> None:
        self.workflow_id = workflow_id
        self.expected_version = expected_version
        super().__init__(
            f"Concurrent modification detected for workflow {workflow_id} "
            f"(expected state_version={expected_version})."
        )


def transition_workflow(
    db: Session,
    workflow: Workflow,
    to_state: WorkflowState,
    *,
    event_type: str,
    reason: str = "",
    metadata: dict[str, Any] | None = None,
) -> WorkflowEvent:
    """Validate and atomically persist a workflow state transition using CAS on state_version."""
    current = WorkflowState(workflow.state)
    allowed = ALLOWED_TRANSITIONS[current]
    if to_state not in allowed:
        raise InvalidStateTransitionError(current, to_state)

    expected_version = workflow.state_version
    next_version = expected_version + 1
    completed_at = workflow.completed_at
    if to_state in TERMINAL_STATES and completed_at is None:
        completed_at = datetime.now(UTC)

    stmt = (
        update(Workflow)
        .where(
            Workflow.id == workflow.id,
            Workflow.state_version == expected_version,
            Workflow.state == current.value,
        )
        .values(
            state=to_state.value,
            state_version=next_version,
            completed_at=completed_at,
        )
    )
    result = cast(CursorResult[Any], db.execute(stmt))
    if result.rowcount != 1:
        raise ConcurrentWorkflowModificationError(workflow.id, expected_version)

    workflow.state = to_state.value
    workflow.state_version = next_version
    workflow.completed_at = completed_at

    event = WorkflowEvent(
        workflow_id=workflow.id,
        from_state=current.value,
        to_state=to_state.value,
        event_type=event_type,
        reason=reason,
        metadata_json=metadata or {},
    )
    db.add(event)
    db.flush()
    return event

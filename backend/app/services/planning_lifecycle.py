"""Explicit deterministic lifecycle state machine for Phase 6D.2 PlanningProposals."""

from __future__ import annotations

import uuid

from app.schemas.planning import PlanStatus

PLAN_TRANSITIONS: dict[str, frozenset[PlanStatus]] = {
    "DRAFT": frozenset({"READY_FOR_REVIEW", "SUPERSEDED", "EXPIRED", "STALE"}),
    "READY_FOR_REVIEW": frozenset(
        {"APPROVED", "REJECTED", "SUPERSEDED", "EXPIRED", "STALE"}
    ),
    "APPROVED": frozenset({"SUPERSEDED"}),
    "REJECTED": frozenset(),
    "SUPERSEDED": frozenset(),
    "EXPIRED": frozenset(),
    "STALE": frozenset(),
}

TERMINAL_PLAN_STATES: frozenset[PlanStatus] = frozenset(
    {"REJECTED", "SUPERSEDED", "EXPIRED", "STALE"}
)


class PlanningLifecycleError(ValueError):
    """Base domain error for Phase 6D.2 planning lifecycle operations."""


class PlanningNotFoundError(PlanningLifecycleError):
    """Raised when a planning proposal does not exist for the authenticated owner."""


class PlanningConflictError(PlanningLifecycleError):
    """Raised on invalid transition, version conflict, or constraint violation."""


class PlanningTerminalTransitionError(PlanningConflictError):
    """Raised when an unpersisted EXPIRED or STALE transition must be recorded post-rollback."""

    def __init__(
        self,
        message: str,
        *,
        proposal_id: uuid.UUID,
        user_id: uuid.UUID,
        target_status: PlanStatus,
        reason: str,
    ) -> None:
        super().__init__(message)
        self.proposal_id = proposal_id
        self.user_id = user_id
        self.target_status = target_status
        self.reason = reason


def validate_plan_transition(current_status: str, target_status: PlanStatus) -> None:
    """Validate planning proposal state transitions deterministically (fail closed)."""
    allowed = PLAN_TRANSITIONS.get(current_status)
    if allowed is None or target_status not in allowed:
        raise PlanningConflictError(
            f"Invalid planning proposal transition: {current_status} -> {target_status}."
        )

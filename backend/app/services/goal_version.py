"""Centralized Goal planning-state version contract and locking helpers."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Goal


class GoalIntelligenceError(ValueError):
    """Base domain error for Goal Intelligence operations."""


class GoalNotFoundError(GoalIntelligenceError):
    """Raised when a goal, milestone, or proposal does not exist for the owner."""


class GoalProposalConflictError(GoalIntelligenceError):
    """Raised on stale goal version, proposal version conflict, or invalid lifecycle transition."""


class GoalVersionConflictError(GoalProposalConflictError):
    """Raised when a caller's expected goal version does not match the current goal version."""


class GoalProposalExpiredError(GoalProposalConflictError):
    """Raised when an unpersisted proposal expiry is detected inside a caller transaction."""

    def __init__(
        self,
        message: str,
        *,
        proposal_id: uuid.UUID,
        goal_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> None:
        super().__init__(message)
        self.proposal_id = proposal_id
        self.goal_id = goal_id
        self.user_id = user_id


def lock_goal_for_mutation(
    db: Session,
    *,
    user_id: uuid.UUID,
    goal_id: uuid.UUID,
) -> Goal:
    """Load an owner-scoped Goal, acquiring FOR UPDATE row lock on PostgreSQL."""
    stmt = select(Goal).where(Goal.id == goal_id, Goal.user_id == user_id)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    goal = db.scalar(stmt)
    if goal is None:
        raise GoalNotFoundError("Goal not found.")
    return goal


def advance_goal_version(
    db: Session,
    *,
    goal: Goal,
    expected_version: int | None = None,
) -> int:
    """Validate optional expected_version and atomically advance goal.version once in-tx."""
    current = int(goal.version)
    if expected_version is not None and current != expected_version:
        raise GoalVersionConflictError(
            f"Stale goal version (expected {expected_version}, actual {current})."
        )
    next_version = current + 1
    goal.version = next_version
    db.flush()
    return next_version

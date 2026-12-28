"""Domain exceptions, bounds, and typed DTOs for Phase 6D.3 execution services."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

MAX_BATCH_ITEMS = 50
MAX_CHUNK_ITEMS = 10
DEFAULT_CHUNK_ITEMS = 5
CHUNK_LEASE_TTL_SECONDS = 60
APPROVAL_EXPIRY_HOURS = 24
MAX_TOOL_WORKERS = 4
MAX_OUTSTANDING_TOOL_INVOCATIONS = 4

TERMINAL_BATCH_STATES: frozenset[str] = frozenset(
    {
        "SUCCEEDED",
        "FAILED",
        "CANCELLED",
        "SUPERSEDED_BLOCKED",
        "EXPIRED",
        "PARTIAL_SUCCESS",
    }
)

ACTIVE_OR_UNCERTAIN_ITEM_STATES: frozenset[str] = frozenset(
    {"CLAIMED", "RUNNING", "OUTCOME_UNCERTAIN"}
)

PRE_CLAIM_CANCELABLE_ITEM_STATES: frozenset[str] = frozenset(
    {
        "PENDING_ELIGIBILITY",
        "BLOCKED",
        "SKIPPED",
        "WORKFLOW_CREATED",
        "AWAITING_APPROVAL",
        "READY",
    }
)


class PlanningExecutionError(Exception):
    """Base error for Phase 6D.3 planning-to-execution services."""


class ExecutionNotFoundError(PlanningExecutionError):
    """Raised when an execution batch, item, or approval does not exist for the owner."""


class ExecutionConflictError(PlanningExecutionError):
    """Raised on stale plan, terminal state, duplicate active item, or lease conflict."""


class ExecutionLeaseError(ExecutionConflictError):
    """Raised when a chunk lease is missing, expired, or owned by another runner."""


class ExecutionValidationError(PlanningExecutionError):
    """Raised on invalid input bounds, missing evidence, or invalid resolution request."""


class ExecutionAuthorizationError(PlanningExecutionError):
    """Raised when policy or approval checks deny execution."""


@dataclass(frozen=True)
class ExecutionStepSpec:
    """Explicit step specification for an eligible PlanningPlanItem."""

    tool_name: str = "research.mock_search"
    required_capability: str = "research.read"
    risk_class: str = "A0"
    tool_args: dict[str, Any] = field(default_factory=dict)
    expected_output: str = "Deterministic mock output matching tool contract."
    verification_criteria: str = "Tool output contains mock=True and matches expected tool."


@dataclass(frozen=True)
class DispatchedStepContext:
    """Committed Tx4a_start dispatch payload passed to the lock-free tool boundary."""

    item_id: uuid.UUID
    workflow_id: uuid.UUID
    plan_id: uuid.UUID
    plan_step_id: uuid.UUID
    execution_record_id: uuid.UUID
    attempt_number: int
    idempotency_key: str
    input_payload_hash: str
    tool_name: str
    tool_args: dict[str, Any]
    expected_output: str
    verification_criteria: str


@dataclass(frozen=True)
class ChunkRunResult:
    """Outcome summary returned by a bounded synchronous execution chunk."""

    batch_id: uuid.UUID
    batch_status: str
    processed_in_chunk: int
    remaining_ready_items: int
    has_more_items: bool
    fenced_out: bool = False
    item_outcomes: list[tuple[uuid.UUID, str]] = field(default_factory=list)

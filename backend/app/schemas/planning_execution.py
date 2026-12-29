"""Response models for planning execution history."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ExecutionCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PrepareExecutionRequest(ExecutionCommand):
    idempotency_key: str = Field(min_length=1, max_length=128)


class RunExecutionRequest(ExecutionCommand):
    max_items: int = Field(default=5, ge=1, le=10)


class ExecutionApprovalDecision(ExecutionCommand):
    decision: Literal["approve", "reject"]


class ResolveUncertainRequest(ExecutionCommand):
    resolution_outcome: Literal["STILL_UNKNOWN", "CONFIRMED_NOT_EXECUTED", "CONFIRMED_EXECUTED"]
    evidence_type: str = Field(min_length=1, max_length=128)
    proof_ref: str = Field(min_length=1, max_length=256)
    evidence_json: dict[str, Any]
    supersession_reason: str | None = Field(default=None, max_length=2000)


class ExecutionChunkView(BaseModel):
    batch_id: uuid.UUID
    batch_status: str
    processed_in_chunk: int
    remaining_ready_items: int
    has_more_items: bool
    fenced_out: bool


class PendingExecutionApproval(BaseModel):
    id: uuid.UUID
    capability: str
    risk_class: str
    reason: str
    payload_hash: str


class ExecutionItemView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    planning_plan_item_id: uuid.UUID
    task_id: uuid.UUID | None
    milestone_id: uuid.UUID | None
    workflow_id: uuid.UUID | None
    execution_status: str
    execution_outcome: str
    verification_outcome: str
    attempt_number: int
    evidence_submitted: bool
    blocker_reason: str | None
    pending_approval_id: uuid.UUID | None = None
    pending_approval: PendingExecutionApproval | None = None


class ExecutionBatchView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    planning_plan_id: uuid.UUID
    planning_plan_version: int
    retry_of_batch_id: uuid.UUID | None
    status: str
    total_items: int
    eligible_items: int
    blocked_items: int
    failure_reason: str | None
    created_at: datetime
    updated_at: datetime
    items: list[ExecutionItemView]

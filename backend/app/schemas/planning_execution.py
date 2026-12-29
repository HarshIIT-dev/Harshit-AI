"""Response models for planning execution history."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ExecutionCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PrepareExecutionRequest(ExecutionCommand):
    idempotency_key: str = Field(min_length=1, max_length=128)


class RunExecutionRequest(ExecutionCommand):
    max_items: int = Field(default=5, ge=1, le=10)


class ExecutionChunkView(BaseModel):
    batch_id: uuid.UUID
    batch_status: str
    processed_in_chunk: int
    remaining_ready_items: int
    has_more_items: bool
    fenced_out: bool


class ExecutionItemView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    planning_plan_item_id: uuid.UUID
    task_id: uuid.UUID | None
    workflow_id: uuid.UUID | None
    execution_status: str
    execution_outcome: str
    verification_outcome: str
    attempt_number: int
    evidence_submitted: bool
    blocker_reason: str | None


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

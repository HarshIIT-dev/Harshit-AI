"""Workflow, plan, agent run, execution, verification, and event response schemas."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class WorkflowCreateRequest(BaseModel):
    """Request payload for submitting a new orchestration workflow."""

    request: str = Field(min_length=3, max_length=4000)
    goal_id: uuid.UUID | None = None


class WorkflowEventResponse(BaseModel):
    """Serialized workflow lifecycle transition event."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workflow_id: uuid.UUID
    from_state: str | None
    to_state: str
    event_type: str
    reason: str
    metadata_json: dict[str, Any]
    created_at: datetime


class AgentRunResponse(BaseModel):
    """Serialized bounded agent invocation record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workflow_id: uuid.UUID
    agent_role: str
    model_provider: str
    model_name: str
    schema_version: str
    status: str
    token_usage_json: dict[str, Any]
    error_message: str | None
    started_at: datetime
    finished_at: datetime | None


class PlanStepResponse(BaseModel):
    """Serialized plan step with policy decision and status."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    step_key: str
    step_order: int
    title: str
    description: str
    dependencies_json: list[str]
    required_capability: str
    risk_class: str
    expected_output: str
    verification_criteria: str
    tool_name: str
    policy_decision: str | None
    policy_reason: str | None
    status: str


class PlanResponse(BaseModel):
    """Serialized validated plan and ordered steps."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workflow_id: uuid.UUID
    goal: str
    validation_status: str
    validation_errors_json: list[str]
    created_at: datetime
    steps: list[PlanStepResponse]


class VerificationRecordResponse(BaseModel):
    """Serialized verification outcome for a step."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    plan_step_id: uuid.UUID
    expected_result: str
    actual_result: str
    status: str
    evidence_json: dict[str, Any]
    failure_explanation: str | None
    verified_at: datetime


class ExecutionRecordResponse(BaseModel):
    """Serialized mock tool execution record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    plan_id: uuid.UUID | None
    plan_step_id: uuid.UUID
    attempt_number: int
    idempotency_key: str
    tool_name: str
    input_payload_hash: str
    status: str
    verification_status: str | None
    output_json: dict[str, Any] | None
    error_message: str | None
    started_at: datetime
    finished_at: datetime | None


class ApprovalResolveRequest(BaseModel):
    """Explicit human approval decision."""

    decision: Literal["approve", "reject"]


class ApprovalRequestResponse(BaseModel):
    """Serialized approval request bound to user, workflow, plan, step, and payload hash."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workflow_id: uuid.UUID
    plan_id: uuid.UUID | None
    plan_step_id: uuid.UUID
    user_id: uuid.UUID
    capability: str
    risk_class: str
    action_payload_json: dict[str, Any]
    payload_hash: str
    reason: str
    status: str
    decision: str | None
    decided_by_user_id: uuid.UUID | None
    expires_at: datetime | None
    created_at: datetime
    resolved_at: datetime | None
    revoked_at: datetime | None
    consumed_at: datetime | None


class WorkflowResponse(BaseModel):
    """Summary workflow representation."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    goal_id: uuid.UUID | None
    original_request: str
    intent_classification: str | None
    state: str
    state_version: int
    current_step: str | None
    retry_count: int
    failure_info_json: dict[str, Any] | None
    metadata_json: dict[str, Any]
    summary: str | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class WorkflowDetailResponse(WorkflowResponse):
    """Detailed workflow view including agent runs, executions, and verifications."""

    agent_runs: list[AgentRunResponse]
    execution_records: list[ExecutionRecordResponse]
    verification_records: list[VerificationRecordResponse]

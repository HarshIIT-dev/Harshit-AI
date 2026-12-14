"""Strict Pydantic schemas for Phase 6B Goal Intelligence, Dependencies, Progress & Health."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

CriterionType = Literal["boolean", "numeric", "count", "date", "evidence"]
MilestoneStatus = Literal["pending", "in_progress", "blocked", "completed", "skipped"]
MilestoneEvidenceStatus = Literal["none", "awaiting_evidence", "ready_for_review", "verified"]
GoalProposalStatus = Literal[
    "DRAFTED",
    "VALIDATING",
    "READY_FOR_REVIEW",
    "APPROVED",
    "REJECTED",
    "EXPIRED",
    "APPLIED",
    "FAILED",
]
GoalHealthState = Literal[
    "HEALTHY",
    "AT_RISK",
    "BLOCKED",
    "OVERDUE",
    "COMPLETED",
    "NEEDS_INFORMATION",
]

MAX_PROPOSED_MILESTONES = 12
MAX_MILESTONE_NESTING_DEPTH = 2


class StrictGoalModel(BaseModel):
    """Base schema forbidding unknown fields."""

    model_config = ConfigDict(extra="forbid")


class SuccessCriterion(StrictGoalModel):
    """Typed, measurable success criterion for a GoalMilestone."""

    criterion_id: str = Field(min_length=1, max_length=64)
    criterion_type: CriterionType
    description: str = Field(min_length=3, max_length=500)
    metric_name: str | None = Field(default=None, max_length=120)
    target_value: float | None = Field(default=None, gt=0.0)
    unit: str | None = Field(default=None, max_length=64)
    target_date: date | None = None
    required_evidence: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _validate_type_fields(self) -> SuccessCriterion:
        if self.criterion_type in ("numeric", "count"):
            if self.target_value is None or not (self.unit and self.unit.strip()):
                raise ValueError(
                    f"Criterion '{self.criterion_id}' of type '{self.criterion_type}' "
                    "requires target_value > 0 and non-empty unit."
                )
        elif self.criterion_type == "date":
            if self.target_date is None:
                raise ValueError(
                    f"Criterion '{self.criterion_id}' of type 'date' requires target_date."
                )
        elif (
            self.criterion_type == "evidence"
            and not (self.required_evidence and self.required_evidence.strip())
        ):
            raise ValueError(
                f"Criterion '{self.criterion_id}' of type 'evidence' "
                "requires required_evidence."
            )
        return self


class ProposedMilestone(StrictGoalModel):
    """Single bounded milestone proposed by Gemini (untrusted until validated & approved)."""

    proposal_milestone_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    parent_proposal_milestone_id: str | None = Field(default=None, max_length=64)
    position: int = Field(ge=0, le=100)
    weight: float = Field(default=1.0, ge=0.0, le=100.0)
    success_criteria: list[SuccessCriterion] = Field(min_length=1, max_length=5)
    evidence_requirements: list[str] = Field(default_factory=list, max_length=5)
    target_date: date | None = None
    estimated_effort_hours: float | None = Field(default=None, gt=0.0, le=2000.0)
    depends_on: list[str] = Field(default_factory=list, max_length=10)
    provenance_type: str = Field(default="ai_inferred", max_length=32)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class GoalDecompositionProposal(StrictGoalModel):
    """Structured output contract returned by the Goal Intelligence agent."""

    outcome_summary: str = Field(min_length=3, max_length=1000)
    milestones: list[ProposedMilestone] = Field(
        min_length=1, max_length=MAX_PROPOSED_MILESTONES
    )
    missing_information: list[str] = Field(default_factory=list, max_length=15)
    risks_and_blockers: list[str] = Field(default_factory=list, max_length=15)
    notes: str | None = Field(default=None, max_length=1000)


class GoalProposalGenerateRequest(StrictGoalModel):
    """Request to generate a new Goal Intelligence decomposition proposal."""

    additional_context: str = Field(default="", max_length=1000)


class GoalProposalDecisionRequest(StrictGoalModel):
    """Request to approve/apply or reject a GoalProposal with optimistic concurrency."""

    expected_proposal_version: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=500)


class MilestoneEvidenceSubmitRequest(StrictGoalModel):
    """User-submitted evidence for a GoalMilestone."""

    summary: str = Field(min_length=3, max_length=1000)
    reference: str | None = Field(default=None, max_length=300)
    mark_ready_for_review: bool = True


class MilestoneStatusUpdateRequest(StrictGoalModel):
    """Explicit owner request to update a GoalMilestone status with optimistic concurrency."""

    status: MilestoneStatus
    expected_goal_version: int = Field(ge=1)


class GoalMilestoneDetailResponse(BaseModel):
    """Serialized GoalMilestone with typed criteria, evidence, and prerequisite IDs."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    goal_id: uuid.UUID
    parent_milestone_id: uuid.UUID | None
    title: str
    description: str
    status: MilestoneStatus
    weight: float
    success_criteria_json: list[dict[str, Any]]
    evidence_status: MilestoneEvidenceStatus
    evidence_json: list[dict[str, Any]]
    estimated_effort_hours: float | None
    provenance_type: str
    target_date: date | None
    completed_at: datetime | None
    position: int
    depends_on_milestone_ids: list[uuid.UUID] = Field(default_factory=list)


class MilestoneDependencyEdge(StrictGoalModel):
    """Directed prerequisite edge: milestone_id depends on depends_on_milestone_id."""

    id: uuid.UUID
    milestone_id: uuid.UUID
    depends_on_milestone_id: uuid.UUID


class MilestoneDependencyGraphResponse(StrictGoalModel):
    """Inspectable milestone dependency graph and topological order for a goal."""

    goal_id: uuid.UUID
    milestones: list[GoalMilestoneDetailResponse]
    edges: list[MilestoneDependencyEdge]
    topological_order: list[uuid.UUID]
    has_cycle: bool = False


class GoalProposalResponse(BaseModel):
    """Serialized persistent GoalProposal."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    goal_id: uuid.UUID
    goal_version_at_creation: int
    proposal_version: int
    status: GoalProposalStatus
    model_provider: str
    model_name: str
    proposal_json: dict[str, Any]
    validation_summary_json: dict[str, Any]
    missing_information_json: list[str]
    failure_reason: str | None
    expires_at: datetime
    approved_at: datetime | None
    applied_at: datetime | None
    created_at: datetime
    updated_at: datetime
    is_stale: bool = False


class GoalProgressResponse(StrictGoalModel):
    """Deterministic progress calculation separated from health and evidence completeness."""

    goal_id: uuid.UUID
    measurable: bool
    progress_state: Literal["not_yet_measurable", "in_progress", "completed"]
    completion_percentage: float | None = Field(default=None, ge=0.0, le=100.0)
    evidence_completeness: float | None = Field(default=None, ge=0.0, le=1.0)
    dependency_readiness: float | None = Field(default=None, ge=0.0, le=1.0)
    total_milestones: int
    completed_count: int
    in_progress_count: int
    blocked_count: int
    pending_count: int
    skipped_count: int
    awaiting_evidence_count: int
    ready_for_review_count: int
    formula_note: str


class GoalHealthResponse(StrictGoalModel):
    """Deterministic goal health assessment with factual explanation."""

    goal_id: uuid.UUID
    health_state: GoalHealthState
    explanation: str
    underlying_facts: list[str] = Field(default_factory=list)
    affected_milestone_ids: list[uuid.UUID] = Field(default_factory=list)

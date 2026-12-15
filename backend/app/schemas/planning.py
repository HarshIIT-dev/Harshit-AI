"""Typed Pydantic schemas for Phase 6D.1 Planning Foundation & Deterministic Scheduling."""

from __future__ import annotations

import math
import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.personal_context import DomainName

PlanningHorizon = Literal["daily", "weekly", "goal", "domain", "cross_domain"]
PlanBucket = Literal["must_do", "should_do", "optional", "deferred", "blocked"]
TaskRole = Literal["milestone_execution", "preparatory"]
PlanStatus = Literal[
    "DRAFT", "READY_FOR_REVIEW", "APPROVED", "REJECTED", "SUPERSEDED", "EXPIRED", "STALE"
]


class StrictPlanningModel(BaseModel):
    """Base schema rejecting unexpected fields."""

    model_config = ConfigDict(extra="forbid")


def validate_effort_hours(value: float | None) -> float | None:
    """Validate optional positive bounded effort estimate (reject 0, negative, NaN, inf, >500)."""
    if value is None:
        return None
    if not math.isfinite(value) or value <= 0.0 or value > 500.0:
        raise ValueError("estimated_effort_hours must be finite, > 0.0, and <= 500.0.")
    return round(float(value), 4)


class CapacitySettingsInput(StrictPlanningModel):
    """Validated user-configurable availability and capacity bounds."""

    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    weekday_capacity_hours: float | None = Field(default=None, ge=0.0, le=16.0)
    weekend_capacity_hours: float | None = Field(default=None, ge=0.0, le=16.0)
    weekly_capacity_hours: float | None = Field(default=None, ge=0.0, le=112.0)
    buffer_ratio: float = Field(default=0.15, ge=0.0, le=0.5)
    max_domain_share_ratio: float = Field(default=0.60, ge=0.25, le=1.0)
    existing_commitments_hours_per_day: dict[str, float] = Field(default_factory=dict)
    day_off_dates_json: list[str] = Field(default_factory=list)

    @field_validator(
        "weekday_capacity_hours", "weekend_capacity_hours", "weekly_capacity_hours"
    )
    @classmethod
    def _validate_finite_hours(cls, v: float | None) -> float | None:
        if v is not None and not math.isfinite(v):
            raise ValueError("Capacity hours must be finite.")
        return v

    @field_validator("existing_commitments_hours_per_day")
    @classmethod
    def _validate_commitments(cls, v: dict[str, float]) -> dict[str, float]:
        for k, hrs in v.items():
            if not math.isfinite(hrs) or hrs < 0.0 or hrs > 24.0:
                raise ValueError(f"Invalid commitment hours for {k!r}: must be 0.0..24.0.")
        return v


class CapacitySettingsState(StrictPlanningModel):
    """Effective capacity configuration state returned by PlanningContext."""

    capacity_configured: bool
    timezone: str = "UTC"
    weekday_capacity_hours: float | None = None
    weekend_capacity_hours: float | None = None
    weekly_capacity_hours: float | None = None
    buffer_ratio: float = 0.15
    max_domain_share_ratio: float = 0.60
    existing_commitments_hours_per_day: dict[str, float] = Field(default_factory=dict)
    day_off_dates: list[str] = Field(default_factory=list)
    version: int | None = None


class ScoreBreakdown(StrictPlanningModel):
    """Normalized [0..1] factors and weighted deterministic priority score."""

    scoring_model_version: str = "6d.1.v1"
    deadline_urgency: float = Field(ge=0.0, le=1.0)
    goal_importance: float = Field(ge=0.0, le=1.0)
    task_importance: float = Field(ge=0.0, le=1.0)
    blocking_impact: float = Field(ge=0.0, le=1.0)
    goal_health_and_neglect: float = Field(ge=0.0, le=1.0)
    domain_and_alignment: float = Field(ge=0.0, le=1.0)
    effort_fit: float = Field(ge=0.0, le=1.0)
    weighted_score: float = Field(ge=0.0, le=100.0)


class PlanItemExplanation(StrictPlanningModel):
    """Deterministic human-readable explanation for a planned/blocked/deferred item."""

    top_factors: list[str]
    deadline_and_dependency_note: str
    comparison_note: str
    postponement_impact: str
    assumptions: list[str] = Field(default_factory=list)


class MissingInformationEntry(StrictPlanningModel):
    """Explicit unresolved gap or missing prerequisite/estimate."""

    code: str
    entity_type: Literal["task", "goal", "milestone", "capacity"]
    entity_id: str | None = None
    title: str
    reason: str


class ScheduledPlanItem(StrictPlanningModel):
    """Single deterministic planned, deferred, or blocked task item."""

    task_id: uuid.UUID
    title: str
    goal_id: uuid.UUID | None = None
    linked_goal_ids: list[uuid.UUID] = Field(default_factory=list)
    milestone_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    domain: DomainName
    bucket: PlanBucket
    rank_position: int = Field(ge=1)
    priority_score: float = Field(ge=0.0, le=100.0)
    estimated_hours: float | None = None
    scheduled_date: date | None = None
    is_hard_deadline: bool = False
    due_date: datetime | None = None
    parallel_prep_allowed: bool = False
    task_role: TaskRole = "milestone_execution"
    score_breakdown: ScoreBreakdown
    explanation: PlanItemExplanation
    blocker_reasons: list[str] = Field(default_factory=list)


class DailyCapacityWindow(StrictPlanningModel):
    """Per-day capacity accounting."""

    plan_date: date
    is_day_off: bool = False
    base_hours: float | None = None
    buffer_hours: float | None = None
    committed_hours: float = 0.0
    net_available_hours: float | None = None
    scheduled_hours: float = 0.0
    remaining_hours: float | None = None


class CapacitySummary(StrictPlanningModel):
    """Overall capacity accounting for the planning horizon."""

    capacity_configured: bool
    total_net_available_hours: float | None = None
    total_scheduled_hours: float = 0.0
    total_remaining_hours: float | None = None
    overcommitted: bool = False
    overcommitment_hours: float = 0.0
    daily_windows: list[DailyCapacityWindow] = Field(default_factory=list)


class NeglectedGoalSummary(StrictPlanningModel):
    """Active goal with zero scheduled work and inactivity/risk signals."""

    goal_id: uuid.UUID
    title: str
    domain: DomainName
    priority: str
    days_since_activity: int | None = None
    health_status: str


class DomainBalanceSummary(StrictPlanningModel):
    """Per-domain scheduled hours and soft-share diagnostics."""

    domain: DomainName
    scheduled_hours: float
    share_ratio: float
    soft_cap_ratio: float
    exceeded_soft_cap_for_utilization: bool = False


class DeterministicPlanResult(StrictPlanningModel):
    """Complete deterministic output of the Phase 6D.1 planning & scheduling engine."""

    horizon: PlanningHorizon
    start_date: date
    end_date: date
    source_state_hash: str
    capacity_summary: CapacitySummary
    items: list[ScheduledPlanItem] = Field(default_factory=list)
    domain_balance: list[DomainBalanceSummary] = Field(default_factory=list)
    neglected_goals: list[NeglectedGoalSummary] = Field(default_factory=list)
    missing_information: list[MissingInformationEntry] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class CapacitySettingsUpdateRequest(CapacitySettingsInput):
    """Optimistic-concurrency update payload for user capacity settings."""

    expected_version: int | None = Field(default=None, ge=1)


class PlanningProposalGenerateRequest(StrictPlanningModel):
    """Request to generate and persist a deterministic planning proposal."""

    horizon: PlanningHorizon = "daily"
    start_date: date
    end_date: date | None = None
    scope_domain: Literal["career", "learning", "projects", "personal"] | None = None
    scope_goal_id: uuid.UUID | None = None
    expires_in_hours: int = Field(default=24, ge=1, le=168)


class PlanningProposalAdjustRequest(StrictPlanningModel):
    """Bounded manual review adjustment on a READY_FOR_REVIEW proposal."""

    expected_version: int = Field(ge=1)
    item_id: uuid.UUID
    action: Literal["move_date", "exclude"]
    target_date: date | None = None
    reason: str = Field(default="", max_length=300)


class PlanningProposalDecisionRequest(StrictPlanningModel):
    """Explicit human approval or rejection request with optimistic version."""

    expected_version: int = Field(ge=1)
    note: str | None = Field(default=None, max_length=1000)


class PlanningProposalItemResponse(StrictPlanningModel):
    """Serialized persisted plan item preserving historical task_title & explanations."""

    id: uuid.UUID
    task_id: uuid.UUID | None = None
    task_title: str
    milestone_id: uuid.UUID | None = None
    goal_id: uuid.UUID | None = None
    domain: DomainName
    scheduled_date: date | None = None
    bucket: PlanBucket
    rank_position: int
    priority_score: float
    estimated_hours: float | None = None
    is_user_pinned: bool = False
    score_breakdown: dict[str, Any]
    explanation: dict[str, Any]
    blocker_reasons: list[str] = Field(default_factory=list)


class PlanningProposalResponse(StrictPlanningModel):
    """Full persistent planning proposal snapshot with freshness and provenance."""

    id: uuid.UUID
    user_id: uuid.UUID
    horizon: PlanningHorizon
    scope_domain: Literal["career", "learning", "projects", "personal"] | None = None
    scope_goal_id: uuid.UUID | None = None
    start_date: date
    end_date: date
    status: PlanStatus
    plan_version: int
    supersedes_plan_id: uuid.UUID | None = None
    source_state_hash: str
    scoring_model_version: str
    is_stale: bool = False
    is_expired: bool = False
    freshness_reason: str | None = None
    capacity_snapshot: dict[str, Any] = Field(default_factory=dict)
    capacity_summary: dict[str, Any] = Field(default_factory=dict)
    cross_domain_summary: dict[str, Any] = Field(default_factory=dict)
    missing_information: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    approval_note: str | None = None
    rejection_reason: str | None = None
    stale_reason: str | None = None
    decision_by_user_id: uuid.UUID | None = None
    expires_at: datetime
    approved_at: datetime | None = None
    rejected_at: datetime | None = None
    stale_at: datetime | None = None
    superseded_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    items: list[PlanningProposalItemResponse] = Field(default_factory=list)


class PlanningProposalListResponse(StrictPlanningModel):
    """Paginated owner-scoped list of planning proposals."""

    items: list[PlanningProposalResponse]
    total: int

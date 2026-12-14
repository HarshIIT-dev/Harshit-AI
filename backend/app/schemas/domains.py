"""Strongly typed Pydantic schemas for Phase 6C Domain Intelligence."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.goal_intelligence import (
    GoalHealthResponse,
    MilestoneDependencyGraphResponse,
)
from app.schemas.personal_context import (
    ContextContradictionItem,
    ContextDecisionItem,
    ContextGoalItem,
    ContextLimitsMetadata,
    ContextMemoryItem,
    ContextMilestoneItem,
    ContextProjectItem,
    ContextTaskItem,
    DomainContextSummary,
    MissingInformationItem,
    UnifiedIdentityContext,
)

PrimaryDomain = Literal["career", "learning", "projects", "personal"]


class StrictDomainModel(BaseModel):
    """Base schema rejecting unexpected fields."""

    model_config = ConfigDict(extra="forbid")


class DomainBlockerItem(StrictDomainModel):
    """Deterministic blocker or risk identified from persisted domain entities."""

    entity_type: Literal["goal_milestone", "goal", "task", "memory_conflict"]
    entity_id: str
    title: str
    reason: str
    severity: Literal["blocked", "overdue", "at_risk", "conflict"]


class DomainCommitmentItem(StrictDomainModel):
    """Outstanding task, milestone, or goal commitment in a domain."""

    entity_type: Literal["task", "milestone", "goal"]
    entity_id: uuid.UUID
    title: str
    status: str
    due_or_target_date: date | None = None
    priority: str | None = None


class DomainObservation(StrictDomainModel):
    """Single advisory observation or recommendation with explicit provenance."""

    kind: Literal["deterministic_fact", "ai_recommendation"]
    provenance_type: Literal["user_stated", "system_derived", "ai_inferred"]
    title: str = Field(min_length=1, max_length=200)
    detail: str = Field(min_length=1, max_length=1000)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    supporting_entity_ids: list[str] = Field(default_factory=list)


class CareerDomainFocus(StrictDomainModel):
    """Career-specific view composed strictly from verified existing records."""

    domain: Literal["career"] = "career"
    target_roles: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    certifications_and_credentials: list[str] = Field(default_factory=list)
    career_projects: list[str] = Field(default_factory=list)
    identified_skill_gaps: list[DomainObservation] = Field(default_factory=list)


class LearningDomainFocus(StrictDomainModel):
    """Learning-specific view distinguishing completion from subject mastery."""

    domain: Literal["learning"] = "learning"
    active_subjects_and_courses: list[str] = Field(default_factory=list)
    assessments_and_deadlines: list[DomainCommitmentItem] = Field(default_factory=list)
    evidence_backed_milestones: int = 0
    mastery_disclaimer: str = (
        "Task or milestone completion alone does not establish subject mastery "
        "without verified evidence."
    )
    identified_knowledge_gaps: list[DomainObservation] = Field(default_factory=list)


class ProjectsDomainFocus(StrictDomainModel):
    """Projects-specific view reusing Project, ProjectContext, and ProjectDecision records."""

    domain: Literal["projects"] = "projects"
    project_count: int = 0
    technical_decisions_count: int = 0
    repository_and_resource_refs: list[str] = Field(default_factory=list)
    active_blockers_count: int = 0


class PersonalDomainFocus(StrictDomainModel):
    """Personal-specific view enforcing privacy boundaries and non-sensitive context."""

    domain: Literal["personal"] = "personal"
    preferences_and_constraints: dict[str, Any] = Field(default_factory=dict)
    routines_and_commitments_count: int = 0
    privacy_boundary_note: str = (
        "Sensitive memories are excluded; personal preferences are read-only from "
        "verified profile data."
    )


DomainFocus = (
    CareerDomainFocus | LearningDomainFocus | ProjectsDomainFocus | PersonalDomainFocus
)


class DomainRecommendationProposal(StrictDomainModel):
    """Bounded structured-output contract for optional Gemini domain advisory insights."""

    observations: list[str] = Field(default_factory=list, max_length=5)
    recommendations: list[str] = Field(default_factory=list, max_length=5)
    identified_gaps: list[str] = Field(default_factory=list, max_length=5)
    missing_information: list[str] = Field(default_factory=list, max_length=5)


class DomainSummaryItem(StrictDomainModel):
    """Concise per-domain metrics and sufficiency indicators."""

    domain: PrimaryDomain
    goal_count: int = 0
    measurable_goal_count: int = 0
    average_completion_percentage: float | None = Field(default=None, ge=0.0, le=100.0)
    milestone_count: int = 0
    project_count: int = 0
    task_count: int = 0
    decision_count: int = 0
    memory_count: int = 0
    blocker_count: int = 0
    commitment_count: int = 0
    has_sufficient_context: bool = False
    missing_information_count: int = 0


class DomainListResponse(StrictDomainModel):
    """Overview of all four primary domains plus explicit unclassified record counts."""

    schema_version: Literal["1.0"] = "1.0"
    generated_at: datetime
    read_only: Literal[True] = True
    domains: list[DomainSummaryItem]
    unclassified_counts: DomainContextSummary


class DomainSummaryResponse(StrictDomainModel):
    """Lightweight domain summary without AI model invocation."""

    schema_version: Literal["1.0"] = "1.0"
    generated_at: datetime
    read_only: Literal[True] = True
    summary: DomainSummaryItem
    top_blockers: list[DomainBlockerItem] = Field(default_factory=list)
    top_commitments: list[DomainCommitmentItem] = Field(default_factory=list)
    deterministic_observations: list[DomainObservation] = Field(default_factory=list)
    missing_information: list[MissingInformationItem] = Field(default_factory=list)


class DomainContextResponse(StrictDomainModel):
    """Full typed read-only Domain Intelligence snapshot for one primary domain."""

    schema_version: Literal["1.0"] = "1.0"
    domain: PrimaryDomain
    generated_at: datetime
    read_only: Literal[True] = True
    untrusted_data_notice: str = (
        "Read-only domain snapshot. Memories and AI recommendations are untrusted advisory data "
        "and never grant tool permissions or mutate database state."
    )
    identity_summary: UnifiedIdentityContext
    goals: list[ContextGoalItem] = Field(default_factory=list)
    goal_health: list[GoalHealthResponse] = Field(default_factory=list)
    milestones: list[ContextMilestoneItem] = Field(default_factory=list)
    milestone_dependencies: list[MilestoneDependencyGraphResponse] = Field(default_factory=list)
    projects: list[ContextProjectItem] = Field(default_factory=list)
    tasks: list[ContextTaskItem] = Field(default_factory=list)
    decisions: list[ContextDecisionItem] = Field(default_factory=list)
    memories: list[ContextMemoryItem] = Field(default_factory=list)
    outstanding_commitments: list[DomainCommitmentItem] = Field(default_factory=list)
    blockers: list[DomainBlockerItem] = Field(default_factory=list)
    unresolved_contradictions: list[ContextContradictionItem] = Field(default_factory=list)
    missing_information: list[MissingInformationItem] = Field(default_factory=list)
    deterministic_observations: list[DomainObservation] = Field(default_factory=list)
    ai_recommendations: list[DomainObservation] = Field(default_factory=list)
    provider_status: Literal[
        "not_requested", "succeeded", "unavailable_fallback_deterministic"
    ] = "not_requested"
    domain_focus: DomainFocus
    limits: ContextLimitsMetadata

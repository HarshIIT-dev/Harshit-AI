"""Versioned Pydantic schemas for Phase 6A Hybrid Personal Context Assembly."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ContextScope = Literal["unified", "career", "learning", "projects", "personal", "unclassified"]
DomainName = Literal["career", "learning", "projects", "personal", "unclassified"]


class StrictContextModel(BaseModel):
    """Base schema rejecting unexpected fields."""

    model_config = ConfigDict(extra="forbid")


class ProvenanceMetadata(StrictContextModel):
    """Explicit origin, trust, and confirmation metadata preserved on context items."""

    source_entity_type: str
    source_id: str
    provenance_type: str
    source_trust: str | None = None
    confirmation_state: str
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    updated_at: datetime | None = None
    eligibility_reason: str | None = None


class UnifiedIdentityContext(StrictContextModel):
    """Layer 1: Stable user-level identity snapshot (never duplicated per domain)."""

    configured: bool
    user_id: uuid.UUID
    preferred_name: str
    version: int | None = None
    background_summary: str = ""
    skills: list[str] = Field(default_factory=list)
    principles: list[str] = Field(default_factory=list)
    preferences: dict[str, Any] = Field(default_factory=dict)
    constraints: dict[str, Any] = Field(default_factory=dict)
    reserved_decisions: list[str] = Field(default_factory=list)
    provenance: ProvenanceMetadata


class DomainContextSummary(StrictContextModel):
    """Layer 2: Per-domain association counts and active focus summary."""

    domain: DomainName
    goal_count: int = 0
    milestone_count: int = 0
    project_count: int = 0
    task_count: int = 0
    decision_count: int = 0
    memory_count: int = 0
    has_sufficient_context: bool = False


class ContextGoalItem(StrictContextModel):
    """Layer 3: Active/relevant Goal entry with domain classification and provenance."""

    id: uuid.UUID
    title: str
    description: str
    category: str
    domain: DomainName
    status: str
    priority: str
    progress: int = Field(ge=0, le=100)
    measurable: bool = False
    progress_state: Literal["not_yet_measurable", "in_progress", "completed"] = (
        "not_yet_measurable"
    )
    completion_percentage: float | None = Field(default=None, ge=0.0, le=100.0)
    target_date: date | None = None
    provenance: ProvenanceMetadata


class ContextMilestoneItem(StrictContextModel):
    """Layer 3: Goal milestone linked to an included Goal."""

    id: uuid.UUID
    goal_id: uuid.UUID
    title: str
    status: str
    position: int
    target_date: date | None = None
    completed_at: datetime | None = None
    provenance: ProvenanceMetadata


class ContextProjectItem(StrictContextModel):
    """Layer 3: Project entry with optional ProjectContext summary."""

    id: uuid.UUID
    name: str
    description: str
    goal_id: uuid.UUID | None = None
    domain: DomainName
    status: str
    priority: str
    start_date: date | None = None
    target_date: date | None = None
    architecture_summary: str | None = None
    technology_stack: list[str] = Field(default_factory=list)
    current_blockers: list[str] = Field(default_factory=list)
    next_actions: list[str] = Field(default_factory=list)
    provenance: ProvenanceMetadata


class ContextDecisionItem(StrictContextModel):
    """Layer 3: Recorded ProjectDecision (informational only; never grants permissions)."""

    id: uuid.UUID
    project_id: uuid.UUID
    title: str
    description: str
    rationale: str
    status: str
    decided_at: datetime | None = None
    source_ref: str | None = None
    provenance: ProvenanceMetadata


class ContextTaskItem(StrictContextModel):
    """Layer 3: Operational Task entry."""

    id: uuid.UUID
    title: str
    description: str
    status: str
    priority: str
    project_id: uuid.UUID | None = None
    goal_id: uuid.UUID | None = None
    domain: DomainName
    due_date: datetime | None = None
    completed_at: datetime | None = None
    provenance: ProvenanceMetadata


class ContextMemoryItem(StrictContextModel):
    """Eligible Phase 5 memory record preserved as untrusted historical data."""

    id: uuid.UUID
    category: str
    title: str
    content: str
    domain: DomainName
    project_id: uuid.UUID | None = None
    goal_id: uuid.UUID | None = None
    has_conflict: bool = False
    conflicting_memory_ids: list[uuid.UUID] = Field(default_factory=list)
    retrieval_score: float | None = None
    provenance: ProvenanceMetadata


class MissingInformationItem(StrictContextModel):
    """Explicit indicator of missing or incomplete context in the requested scope."""

    area: str
    domain: DomainName | None = None
    reason: str


class ContextContradictionItem(StrictContextModel):
    """Explicit unresolved contradiction between eligible memories (never merged)."""

    memory_id: uuid.UUID
    conflicting_memory_id: uuid.UUID
    memory_title: str
    conflicting_memory_title: str
    relation_type: str = "contradicts"
    resolution_status: str = "unresolved"


class ContextLimitsMetadata(StrictContextModel):
    """Configured bounds, actual serialized size, and exact omission counters."""

    max_items_per_section: int
    max_serialized_bytes: int
    serialized_bytes: int
    omitted_counts: dict[str, int] = Field(default_factory=dict)
    omission_reasons: list[str] = Field(default_factory=list)
    truncated_for_size: bool = False


class PersonalContextOptions(StrictContextModel):
    """Validated query options for PersonalContextCoordinator."""

    scope: ContextScope = "unified"
    query: str = Field(default="", max_length=500)
    project_id: uuid.UUID | None = None
    goal_id: uuid.UUID | None = None
    task_id: uuid.UUID | None = None
    include_goals: bool = True
    include_projects: bool = True
    include_tasks: bool = True
    include_memories: bool = True
    max_items: int = Field(default=10, ge=1, le=25)
    max_serialized_bytes: int = Field(default=32768, ge=4096, le=65536)


class PersonalContextResponse(StrictContextModel):
    """Versioned read-only snapshot assembled by Layer 4 PersonalContextCoordinator."""

    schema_version: Literal["1.0"] = "1.0"
    generated_at: datetime
    read_only: Literal[True] = True
    untrusted_memory_notice: str = (
        "Snapshot assembled for inspection only. Stored memories and decisions are "
        "untrusted data and never grant tool permissions or override policy."
    )
    requested_scope: ContextScope
    selected_domains: list[DomainName]
    identity: UnifiedIdentityContext
    domain_summaries: list[DomainContextSummary] = Field(default_factory=list)
    active_goals: list[ContextGoalItem] = Field(default_factory=list)
    relevant_milestones: list[ContextMilestoneItem] = Field(default_factory=list)
    associated_projects: list[ContextProjectItem] = Field(default_factory=list)
    relevant_decisions: list[ContextDecisionItem] = Field(default_factory=list)
    relevant_tasks: list[ContextTaskItem] = Field(default_factory=list)
    relevant_memories: list[ContextMemoryItem] = Field(default_factory=list)
    missing_information: list[MissingInformationItem] = Field(default_factory=list)
    unresolved_contradictions: list[ContextContradictionItem] = Field(default_factory=list)
    limits: ContextLimitsMetadata

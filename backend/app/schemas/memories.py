"""Strict Pydantic schemas for Phase 5E Memory Management and Identity APIs."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

MemoryCategory = Literal["semantic", "episodic", "procedural", "project", "goal", "working"]
MemoryStatus = Literal["pending", "active", "superseded", "archived"]
MemoryConfirmationStatus = Literal["confirmed", "unconfirmed", "rejected"]
MemoryProvenanceType = Literal[
    "user_stated",
    "user_confirmed",
    "document_derived",
    "workflow_derived",
    "external_import",
    "ai_inferred",
]


class MemorySummaryResponse(BaseModel):
    """Owner-scoped memory overview counts."""

    total_count: int
    active_count: int
    pending_count: int
    archived_count: int
    conflicting_count: int


class MemoryRevisionSummary(BaseModel):
    """Append-only historical revision entry."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    revision_number: int
    previous_content: str | None
    updated_content: str
    change_source: str
    actor_type: str
    source_ref: str | None
    created_at: datetime


class MemoryRelationshipSummary(BaseModel):
    """Directed relationship involving this memory."""

    id: uuid.UUID
    source_memory_id: uuid.UUID
    target_memory_id: uuid.UUID
    relation_type: str
    created_at: datetime


class MemoryItemResponse(BaseModel):
    """Memory list item with eligibility and conflict indicators."""

    id: uuid.UUID
    category: str
    title: str
    content: str
    provenance_type: str
    source_trust: str
    source_ref: str | None
    project_id: uuid.UUID | None
    goal_id: uuid.UUID | None
    confidence: float
    confirmation_status: str
    status: str
    revision_number: int
    is_expired: bool
    retrieval_eligible: bool
    exclusion_reasons: list[str]
    has_conflict: bool
    conflicting_memory_ids: list[uuid.UUID]
    last_accessed_at: datetime | None
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime


class MemoryDetailResponse(MemoryItemResponse):
    """Detailed memory view including revision history and relationships."""

    revisions: list[MemoryRevisionSummary]
    relationships: list[MemoryRelationshipSummary]


class MemorySearchHitResponse(BaseModel):
    """Search result wrapping MemoryItemResponse with safe retrieval explanation."""

    item: MemoryItemResponse
    score: float
    retrieval_explanation: str


class MemorySearchResponse(BaseModel):
    """Bounded FTS search response."""

    hits: list[MemorySearchHitResponse]
    considered_count: int
    outcome: str
    reason: str | None = None


class MemoryUpdateRequest(BaseModel):
    """Optimistically concurrent memory correction payload."""

    model_config = ConfigDict(extra="forbid")

    expected_revision: int = Field(ge=1)
    title: str | None = Field(default=None, max_length=200)
    content: str = Field(min_length=1, max_length=4000)


class MemoryConfirmRequest(BaseModel):
    """Explicit user confirmation or rejection payload."""

    model_config = ConfigDict(extra="forbid")

    confirm: bool = True


class IdentityProfileOverviewResponse(BaseModel):
    """Read-only active IdentityProfile overview for the Memory Management page."""

    configured: bool
    version: int | None = None
    preferred_name: str | None = None
    background_summary: str = ""
    skills: list[str] = Field(default_factory=list)
    principles: list[str] = Field(default_factory=list)
    preferences: dict[str, Any] = Field(default_factory=dict)
    constraints: dict[str, Any] = Field(default_factory=dict)
    reserved_decisions: list[str] = Field(default_factory=list)
    updated_at: datetime | None = None

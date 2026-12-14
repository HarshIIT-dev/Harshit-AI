"""Internal Phase 5B persistence service for identity, milestones, project context, and memory.

This module provides owner-scoped, transactionally consistent database operations.
It intentionally does NOT expose public HTTP routes, automatic LLM extraction, or
semantic/full-text search ranking (deferred to Phases 5C–5E).
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, date, datetime
from typing import Any, cast

from sqlalchemy import and_, func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.logging import correlation_id_ctx
from app.db.models import (
    Goal,
    GoalMilestone,
    IdentityProfile,
    MemoryAccessLog,
    MemoryFeedback,
    MemoryItem,
    MemoryRelationship,
    MemoryRevision,
    Project,
    ProjectContext,
    ProjectDecision,
    User,
    Workflow,
)
from app.services.audit import record_audit_event
from app.services.goal_version import (
    GoalNotFoundError,
    advance_goal_version,
    lock_goal_for_mutation,
)
from app.services.memory_sensitivity import screen_memory_sensitivity

DEFAULT_SOURCE_TRUST_BY_PROVENANCE: dict[str, str] = {
    "user_stated": "high",
    "user_confirmed": "high",
    "document_derived": "medium",
    "workflow_derived": "medium",
    "external_import": "low",
    "ai_inferred": "low",
}


class MemoryPersistenceError(ValueError):
    """Base domain error for invalid memory or identity persistence operations."""


class MemoryNotFoundError(MemoryPersistenceError):
    """Raised when a record does not exist or is not owned by the authenticated user."""


class ConcurrentMemoryUpdateError(MemoryPersistenceError):
    """Raised when optimistic concurrency version/revision check fails."""


def _normalize_content_hash(content: str) -> str:
    normalized = " ".join(content.strip().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _log_access(
    db: Session,
    *,
    user_id: uuid.UUID,
    operation_type: str,
    memory_id: uuid.UUID | None = None,
    workflow_id: uuid.UUID | None = None,
) -> MemoryAccessLog:
    entry = MemoryAccessLog(
        user_id=user_id,
        memory_id=memory_id,
        operation_type=operation_type,
        correlation_id=correlation_id_ctx.get(),
        workflow_id=workflow_id,
    )
    db.add(entry)
    return entry


def _assert_owned_goal(db: Session, user_id: uuid.UUID, goal_id: uuid.UUID) -> Goal:
    goal = db.scalar(select(Goal).where(Goal.id == goal_id, Goal.user_id == user_id))
    if goal is None:
        raise MemoryNotFoundError("Goal not found.")
    return goal


def _assert_owned_project(db: Session, user_id: uuid.UUID, project_id: uuid.UUID) -> Project:
    project = db.scalar(
        select(Project).where(Project.id == project_id, Project.user_id == user_id)
    )
    if project is None:
        raise MemoryNotFoundError("Project not found.")
    return project


def _assert_owned_workflow(db: Session, user_id: uuid.UUID, workflow_id: uuid.UUID) -> Workflow:
    wf = db.scalar(
        select(Workflow).where(Workflow.id == workflow_id, Workflow.user_id == user_id)
    )
    if wf is None:
        raise MemoryNotFoundError("Workflow not found.")
    return wf


# ---------------------------------------------------------------------------
# Identity Profile Versioning
# ---------------------------------------------------------------------------


def get_active_identity_profile(db: Session, *, user_id: uuid.UUID) -> IdentityProfile | None:
    """Return the active IdentityProfile snapshot for user_id, if any."""
    return db.scalar(
        select(IdentityProfile).where(
            IdentityProfile.user_id == user_id,
            IdentityProfile.is_active.is_(True),
        )
    )


def list_identity_profile_versions(
    db: Session, *, user_id: uuid.UUID, limit: int = 50
) -> list[IdentityProfile]:
    """Return historical IdentityProfile versions for user_id, newest first."""
    capped = min(max(limit, 1), 100)
    return list(
        db.scalars(
            select(IdentityProfile)
            .where(IdentityProfile.user_id == user_id)
            .order_by(IdentityProfile.version.desc())
            .limit(capped)
        ).all()
    )


def upsert_identity_profile(
    db: Session,
    *,
    user_id: uuid.UUID,
    expected_version: int | None = None,
    preferred_name: str | None = None,
    background_summary: str = "",
    skills: list[str] | None = None,
    principles: list[str] | None = None,
    preferences: dict[str, Any] | None = None,
    constraints: dict[str, Any] | None = None,
    reserved_decisions: list[str] | None = None,
) -> IdentityProfile:
    """Create initial v1 IdentityProfile or atomically advance to a new snapshot version."""
    current = get_active_identity_profile(db, user_id=user_id)
    if current is None:
        if expected_version is not None and expected_version != 0:
            raise ConcurrentMemoryUpdateError(
                "Identity profile does not exist at expected version."
            )
        new_version = 1
    else:
        if expected_version is not None and current.version != expected_version:
            raise ConcurrentMemoryUpdateError(
                f"Identity profile version conflict (expected {expected_version}, "
                f"actual {current.version})."
            )
        new_version = current.version + 1
        res = cast(
            CursorResult[Any],
            db.execute(
                update(IdentityProfile)
                .where(
                    IdentityProfile.id == current.id,
                    IdentityProfile.user_id == user_id,
                    IdentityProfile.version == current.version,
                    IdentityProfile.is_active.is_(True),
                )
                .values(is_active=False)
            ),
        )
        if res.rowcount != 1:
            raise ConcurrentMemoryUpdateError("Concurrent identity profile update detected.")

    profile = IdentityProfile(
        user_id=user_id,
        version=new_version,
        is_active=True,
        preferred_name=preferred_name,
        background_summary=background_summary,
        skills_json=list(skills or []),
        principles_json=list(principles or []),
        preferences_json=dict(preferences or {}),
        constraints_json=dict(constraints or {}),
        reserved_decisions_json=list(reserved_decisions or []),
    )
    db.add(profile)
    try:
        db.flush()
    except IntegrityError as exc:
        raise ConcurrentMemoryUpdateError("Concurrent identity profile version conflict.") from exc

    record_audit_event(
        db,
        actor_id=user_id,
        event_type="identity_profile.version_created",
        entity_type="identity_profile",
        entity_id=profile.id,
        metadata={"version": profile.version},
    )
    return profile


# ---------------------------------------------------------------------------
# Goal Milestones
# ---------------------------------------------------------------------------


def create_goal_milestone(
    db: Session,
    *,
    user_id: uuid.UUID,
    goal_id: uuid.UUID,
    title: str,
    description: str = "",
    status: str = "pending",
    target_date: date | None = None,
    position: int = 0,
) -> GoalMilestone:
    """Create a GoalMilestone on a Goal verified to belong to user_id and advance goal.version."""
    try:
        goal = lock_goal_for_mutation(db, user_id=user_id, goal_id=goal_id)
    except GoalNotFoundError as exc:
        raise MemoryNotFoundError(str(exc)) from exc
    milestone = GoalMilestone(
        user_id=user_id,
        goal_id=goal_id,
        title=title.strip(),
        description=description,
        status=status,
        target_date=target_date,
        completed_at=datetime.now(UTC) if status == "completed" else None,
        position=position,
    )
    db.add(milestone)
    advance_goal_version(db, goal=goal)
    return milestone


def list_goal_milestones(
    db: Session, *, user_id: uuid.UUID, goal_id: uuid.UUID, limit: int = 100
) -> list[GoalMilestone]:
    """List ordered milestones for an owner-verified Goal."""
    _assert_owned_goal(db, user_id, goal_id)
    capped = min(max(limit, 1), 100)
    return list(
        db.scalars(
            select(GoalMilestone)
            .where(GoalMilestone.goal_id == goal_id, GoalMilestone.user_id == user_id)
            .order_by(GoalMilestone.position.asc(), GoalMilestone.created_at.asc())
            .limit(capped)
        ).all()
    )


# ---------------------------------------------------------------------------
# Project Context & Project Decisions
# ---------------------------------------------------------------------------


def upsert_project_context(
    db: Session,
    *,
    user_id: uuid.UUID,
    project_id: uuid.UUID,
    expected_version: int | None = None,
    architecture_summary: str = "",
    technology_stack: list[str] | None = None,
    current_status: str = "active",
    current_blockers: list[str] | None = None,
    next_actions: list[str] | None = None,
) -> ProjectContext:
    """Create or optimistically update ProjectContext for an owner-verified Project."""
    _assert_owned_project(db, user_id, project_id)
    existing = db.scalar(
        select(ProjectContext).where(
            ProjectContext.project_id == project_id,
            ProjectContext.user_id == user_id,
        )
    )
    if existing is None:
        if expected_version is not None and expected_version != 0:
            raise ConcurrentMemoryUpdateError("ProjectContext does not exist at expected version.")
        ctx = ProjectContext(
            user_id=user_id,
            project_id=project_id,
            architecture_summary=architecture_summary,
            technology_stack_json=list(technology_stack or []),
            current_status=current_status,
            current_blockers_json=list(current_blockers or []),
            next_actions_json=list(next_actions or []),
            context_version=1,
        )
        db.add(ctx)
        db.flush()
        return ctx

    target_version = existing.context_version if expected_version is None else expected_version
    res = cast(
        CursorResult[Any],
        db.execute(
            update(ProjectContext)
            .where(
                ProjectContext.id == existing.id,
                ProjectContext.user_id == user_id,
                ProjectContext.context_version == target_version,
            )
            .values(
                architecture_summary=architecture_summary,
                technology_stack_json=list(technology_stack or []),
                current_status=current_status,
                current_blockers_json=list(current_blockers or []),
                next_actions_json=list(next_actions or []),
                context_version=target_version + 1,
                updated_at=datetime.now(UTC),
            )
        ),
    )
    if res.rowcount != 1:
        raise ConcurrentMemoryUpdateError("Concurrent ProjectContext modification detected.")
    db.expire(existing)
    refreshed = db.scalar(
        select(ProjectContext).where(
            ProjectContext.id == existing.id, ProjectContext.user_id == user_id
        )
    )
    assert refreshed is not None
    return refreshed


def create_project_decision(
    db: Session,
    *,
    user_id: uuid.UUID,
    project_id: uuid.UUID,
    title: str,
    description: str = "",
    rationale: str = "",
    alternatives_considered: list[str] | None = None,
    status: str = "accepted",
    decided_at: datetime | None = None,
    source_ref: str | None = None,
) -> ProjectDecision:
    """Record a ProjectDecision on an owner-verified Project (never grants permissions)."""
    _assert_owned_project(db, user_id, project_id)
    decision = ProjectDecision(
        user_id=user_id,
        project_id=project_id,
        title=title.strip(),
        description=description,
        rationale=rationale,
        alternatives_considered_json=list(alternatives_considered or []),
        status=status,
        decided_at=_as_utc(decided_at),
        source_ref=source_ref,
    )
    db.add(decision)
    db.flush()
    return decision


# ---------------------------------------------------------------------------
# Memory Items, Revisions, Relationships, Access Logs, and Feedback
# ---------------------------------------------------------------------------


def create_memory(
    db: Session,
    *,
    user_id: uuid.UUID,
    category: str,
    content: str,
    title: str = "",
    provenance_type: str = "user_stated",
    source_trust: str | None = None,
    source_ref: str | None = None,
    source_workflow_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None,
    goal_id: uuid.UUID | None = None,
    confidence: float = 1.0,
    confirmation_status: str = "confirmed",
    status: str = "active",
    expires_at: datetime | None = None,
    actor_type: str = "user",
) -> MemoryItem:
    """Create a MemoryItem and its initial immutable revision 1 atomically."""
    cleaned_content = content.strip()
    if not cleaned_content:
        raise MemoryPersistenceError("Memory content must not be empty.")
    if not (0.0 <= confidence <= 1.0):
        raise MemoryPersistenceError("Confidence must be between 0.0 and 1.0.")

    utc_expires = _as_utc(expires_at)
    if category == "working":
        if utc_expires is None:
            raise MemoryPersistenceError("Working memory requires an explicit expires_at.")
        if utc_expires <= datetime.now(UTC):
            raise MemoryPersistenceError("Working memory expires_at must be in the future.")

    if project_id is not None:
        _assert_owned_project(db, user_id, project_id)
    if goal_id is not None:
        _assert_owned_goal(db, user_id, goal_id)
    if source_workflow_id is not None:
        _assert_owned_workflow(db, user_id, source_workflow_id)

    resolved_trust = source_trust or DEFAULT_SOURCE_TRUST_BY_PROVENANCE.get(
        provenance_type, "medium"
    )

    item = MemoryItem(
        user_id=user_id,
        category=category,
        title=title.strip(),
        content=cleaned_content,
        content_hash=_normalize_content_hash(cleaned_content),
        provenance_type=provenance_type,
        source_trust=resolved_trust,
        source_ref=source_ref,
        source_workflow_id=source_workflow_id,
        project_id=project_id,
        goal_id=goal_id,
        confidence=confidence,
        confirmation_status=confirmation_status,
        status=status,
        revision_number=1,
        expires_at=utc_expires,
    )
    db.add(item)
    db.flush()

    rev = MemoryRevision(
        memory_id=item.id,
        user_id=user_id,
        revision_number=1,
        previous_content=None,
        updated_content=cleaned_content,
        change_source=provenance_type,
        actor_type=actor_type,
        source_ref=source_ref,
    )
    db.add(rev)
    _log_access(
        db,
        user_id=user_id,
        operation_type="creation",
        memory_id=item.id,
        workflow_id=source_workflow_id,
    )
    record_audit_event(
        db,
        actor_id=user_id,
        event_type="memory.created",
        entity_type="memory_item",
        entity_id=item.id,
        metadata={"category": category, "provenance_type": provenance_type},
    )
    db.flush()
    return item


def get_memory_by_id(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
    record_access: bool = True,
    workflow_id: uuid.UUID | None = None,
) -> MemoryItem:
    """Retrieve an owner-scoped MemoryItem and optionally record a retrieval access log."""
    item = db.scalar(
        select(MemoryItem).where(MemoryItem.id == memory_id, MemoryItem.user_id == user_id)
    )
    if item is None:
        raise MemoryNotFoundError("Memory item not found.")

    if record_access:
        item.last_accessed_at = datetime.now(UTC)
        _log_access(
            db,
            user_id=user_id,
            operation_type="retrieval",
            memory_id=item.id,
            workflow_id=workflow_id,
        )
        db.flush()
    return item


def list_memories(
    db: Session,
    *,
    user_id: uuid.UUID,
    category: str | None = None,
    status: str | None = None,
    confirmation_status: str | None = None,
    project_id: uuid.UUID | None = None,
    goal_id: uuid.UUID | None = None,
    include_expired: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> list[MemoryItem]:
    """List owner-scoped MemoryItems with bounded pagination and optional filters."""
    capped_limit = min(max(limit, 1), 100)
    safe_offset = max(offset, 0)
    stmt = select(MemoryItem).where(MemoryItem.user_id == user_id)
    if category is not None:
        stmt = stmt.where(MemoryItem.category == category)
    if status is not None:
        stmt = stmt.where(MemoryItem.status == status)
    if confirmation_status is not None:
        stmt = stmt.where(MemoryItem.confirmation_status == confirmation_status)
    if project_id is not None:
        stmt = stmt.where(MemoryItem.project_id == project_id)
    if goal_id is not None:
        stmt = stmt.where(MemoryItem.goal_id == goal_id)
    if not include_expired:
        now = datetime.now(UTC)
        stmt = stmt.where((MemoryItem.expires_at.is_(None)) | (MemoryItem.expires_at > now))

    stmt = stmt.order_by(MemoryItem.updated_at.desc()).offset(safe_offset).limit(capped_limit)
    return list(db.scalars(stmt).all())


def list_memories_paginated(
    db: Session,
    *,
    user_id: uuid.UUID,
    category: str | None = None,
    status: str | None = None,
    confirmation_status: str | None = None,
    provenance_type: str | None = None,
    project_id: uuid.UUID | None = None,
    goal_id: uuid.UUID | None = None,
    include_expired: bool = False,
    expired_only: bool = False,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[MemoryItem], int]:
    """List owner-scoped MemoryItems with total count and deterministic ordering."""
    capped_limit = min(max(limit, 1), 100)
    safe_offset = max(offset, 0)
    now = datetime.now(UTC)

    filters: list[Any] = [MemoryItem.user_id == user_id]
    if category is not None:
        filters.append(MemoryItem.category == category)
    if status is not None:
        filters.append(MemoryItem.status == status)
    if confirmation_status is not None:
        filters.append(MemoryItem.confirmation_status == confirmation_status)
    if provenance_type is not None:
        filters.append(MemoryItem.provenance_type == provenance_type)
    if project_id is not None:
        filters.append(MemoryItem.project_id == project_id)
    if goal_id is not None:
        filters.append(MemoryItem.goal_id == goal_id)
    if expired_only:
        filters.append(MemoryItem.expires_at.is_not(None))
        filters.append(MemoryItem.expires_at <= now)
    elif not include_expired:
        filters.append((MemoryItem.expires_at.is_(None)) | (MemoryItem.expires_at > now))

    total = db.scalar(select(func.count()).select_from(MemoryItem).where(*filters)) or 0
    items = list(
        db.scalars(
            select(MemoryItem)
            .where(*filters)
            .order_by(MemoryItem.updated_at.desc(), MemoryItem.id.desc())
            .offset(safe_offset)
            .limit(capped_limit)
        ).all()
    )
    return items, int(total)


def get_memory_detail(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
) -> tuple[MemoryItem, list[MemoryRevision], list[MemoryRelationship]]:
    """Return an owner-scoped MemoryItem with revisions and relationships."""
    item = get_memory_by_id(db, user_id=user_id, memory_id=memory_id, record_access=False)
    revisions = list(
        db.scalars(
            select(MemoryRevision)
            .where(MemoryRevision.memory_id == item.id, MemoryRevision.user_id == user_id)
            .order_by(MemoryRevision.revision_number.desc())
        ).all()
    )
    relationships = list(
        db.scalars(
            select(MemoryRelationship)
            .where(
                MemoryRelationship.user_id == user_id,
                (MemoryRelationship.source_memory_id == item.id)
                | (MemoryRelationship.target_memory_id == item.id),
            )
            .order_by(MemoryRelationship.created_at.desc())
        ).all()
    )
    record_audit_event(
        db,
        actor_id=user_id,
        event_type="memory.viewed",
        entity_type="memory_item",
        entity_id=item.id,
        metadata={"category": item.category},
    )
    db.flush()
    return item, revisions, relationships


def get_memory_summary_counts(db: Session, *, user_id: uuid.UUID) -> dict[str, int]:
    """Compute live owner-scoped memory overview counts from PostgreSQL/SQLite."""
    now = datetime.now(UTC)
    total_count = (
        db.scalar(
            select(func.count()).select_from(MemoryItem).where(MemoryItem.user_id == user_id)
        )
        or 0
    )
    active_count = (
        db.scalar(
            select(func.count())
            .select_from(MemoryItem)
            .where(
                MemoryItem.user_id == user_id,
                MemoryItem.status == "active",
                MemoryItem.confirmation_status == "confirmed",
                (MemoryItem.expires_at.is_(None)) | (MemoryItem.expires_at > now),
            )
        )
        or 0
    )
    pending_count = (
        db.scalar(
            select(func.count())
            .select_from(MemoryItem)
            .where(
                MemoryItem.user_id == user_id,
                MemoryItem.status == "pending",
                (MemoryItem.expires_at.is_(None)) | (MemoryItem.expires_at > now),
            )
        )
        or 0
    )
    archived_count = (
        db.scalar(
            select(func.count())
            .select_from(MemoryItem)
            .where(MemoryItem.user_id == user_id, MemoryItem.status == "archived")
        )
        or 0
    )
    conflict_rels = db.scalars(
        select(MemoryRelationship).where(
            MemoryRelationship.user_id == user_id,
            MemoryRelationship.relation_type == "contradicts",
        )
    ).all()
    conflicting_ids: set[uuid.UUID] = set()
    for rel in conflict_rels:
        conflicting_ids.add(rel.source_memory_id)
        conflicting_ids.add(rel.target_memory_id)

    conflicting_count = 0
    if conflicting_ids:
        conflicting_count = (
            db.scalar(
                select(func.count())
                .select_from(MemoryItem)
                .where(
                    MemoryItem.user_id == user_id,
                    MemoryItem.id.in_(conflicting_ids),
                    MemoryItem.status.in_(("active", "pending")),
                    (MemoryItem.expires_at.is_(None)) | (MemoryItem.expires_at > now),
                )
            )
            or 0
        )

    return {
        "total_count": int(total_count),
        "active_count": int(active_count),
        "pending_count": int(pending_count),
        "archived_count": int(archived_count),
        "conflicting_count": int(conflicting_count),
    }


def update_memory(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
    expected_revision: int,
    new_content: str,
    new_title: str | None = None,
    new_confidence: float | None = None,
    change_source: str = "user_edit",
    actor_type: str = "user",
    source_ref: str | None = None,
) -> MemoryItem:
    """Optimistically update a MemoryItem and insert an immutable MemoryRevision atomically."""
    cleaned_content = new_content.strip()
    if not cleaned_content:
        raise MemoryPersistenceError("Updated memory content must not be empty.")
    if new_confidence is not None and not (0.0 <= new_confidence <= 1.0):
        raise MemoryPersistenceError("Confidence must be between 0.0 and 1.0.")

    existing = db.scalar(
        select(MemoryItem).where(MemoryItem.id == memory_id, MemoryItem.user_id == user_id)
    )
    if existing is None:
        raise MemoryNotFoundError("Memory item not found.")

    if existing.category == "working" and existing.expires_at is not None:
        exp = _as_utc(existing.expires_at)
        if exp is not None and exp <= datetime.now(UTC):
            raise MemoryPersistenceError("Expired working memory cannot be reactivated or edited.")

    if existing.revision_number != expected_revision:
        raise ConcurrentMemoryUpdateError(
            f"Memory revision conflict (expected {expected_revision}, "
            f"actual {existing.revision_number})."
        )

    previous_content = existing.content
    next_rev = expected_revision + 1
    values: dict[str, Any] = {
        "content": cleaned_content,
        "content_hash": _normalize_content_hash(cleaned_content),
        "revision_number": next_rev,
        "updated_at": datetime.now(UTC),
    }
    if new_title is not None:
        values["title"] = new_title.strip()
    if new_confidence is not None:
        values["confidence"] = new_confidence

    res = cast(
        CursorResult[Any],
        db.execute(
            update(MemoryItem)
            .where(
                MemoryItem.id == memory_id,
                MemoryItem.user_id == user_id,
                MemoryItem.revision_number == expected_revision,
            )
            .values(**values)
        ),
    )
    if res.rowcount != 1:
        raise ConcurrentMemoryUpdateError("Concurrent memory update detected.")

    rev = MemoryRevision(
        memory_id=memory_id,
        user_id=user_id,
        revision_number=next_rev,
        previous_content=previous_content,
        updated_content=cleaned_content,
        change_source=change_source,
        actor_type=actor_type,
        source_ref=source_ref,
    )
    db.add(rev)
    _log_access(db, user_id=user_id, operation_type="update", memory_id=memory_id)
    record_audit_event(
        db,
        actor_id=user_id,
        event_type="memory.updated",
        entity_type="memory_item",
        entity_id=memory_id,
        metadata={"revision_number": next_rev, "actor_type": actor_type},
    )
    db.flush()
    db.expire(existing)
    return get_memory_by_id(db, user_id=user_id, memory_id=memory_id, record_access=False)


def confirm_memory(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
    confirm: bool = True,
) -> MemoryItem:
    """Confirm or reject an owner's MemoryItem."""
    item = get_memory_by_id(db, user_id=user_id, memory_id=memory_id, record_access=False)
    if item.category == "working" and item.expires_at is not None:
        exp = _as_utc(item.expires_at)
        if exp is not None and exp <= datetime.now(UTC):
            raise MemoryPersistenceError("Expired working memory cannot be confirmed.")

    item.confirmation_status = "confirmed" if confirm else "rejected"
    if confirm and item.status == "pending":
        item.status = "active"
    elif not confirm:
        item.status = "archived"

    _log_access(db, user_id=user_id, operation_type="confirmation", memory_id=item.id)
    record_audit_event(
        db,
        actor_id=user_id,
        event_type="memory.confirmed" if confirm else "memory.rejected",
        entity_type="memory_item",
        entity_id=item.id,
        metadata={"confirmation_status": item.confirmation_status},
    )
    db.flush()
    return item


def archive_memory(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
) -> MemoryItem:
    """Soft-archive a MemoryItem without deleting revision history."""
    item = get_memory_by_id(db, user_id=user_id, memory_id=memory_id, record_access=False)
    item.status = "archived"
    _log_access(db, user_id=user_id, operation_type="archive", memory_id=item.id)
    record_audit_event(
        db,
        actor_id=user_id,
        event_type="memory.archived",
        entity_type="memory_item",
        entity_id=item.id,
        metadata={"category": item.category},
    )
    db.flush()
    return item


def restore_memory(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
) -> MemoryItem:
    """Restore an archived, non-expired, non-rejected MemoryItem for its owner."""
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(select(User.id).where(User.id == user_id).with_for_update())

    item = get_memory_by_id(db, user_id=user_id, memory_id=memory_id, record_access=False)
    if item.status != "archived":
        raise MemoryPersistenceError("Only archived memories can be restored.")
    if item.confirmation_status == "rejected":
        raise MemoryPersistenceError("Rejected memory cannot be restored.")

    now = datetime.now(UTC)
    if item.expires_at is not None:
        exp = _as_utc(item.expires_at)
        if exp is not None and exp <= now:
            raise MemoryPersistenceError("Expired memory cannot be restored.")

    screening = screen_memory_sensitivity(title=item.title, content=item.content)
    if screening.blocked:
        raise MemoryPersistenceError("Memory cannot be restored due to sensitivity policy.")

    if item.confirmation_status == "confirmed":
        dup_active = db.scalar(
            select(MemoryItem.id).where(
                MemoryItem.user_id == user_id,
                MemoryItem.id != item.id,
                MemoryItem.category == item.category,
                MemoryItem.content_hash == item.content_hash,
                MemoryItem.status == "active",
                (MemoryItem.expires_at.is_(None)) | (MemoryItem.expires_at > now),
            )
        )
        if dup_active is not None:
            raise MemoryPersistenceError("Cannot restore: an active duplicate already exists.")

    item.status = "active" if item.confirmation_status == "confirmed" else "pending"
    _log_access(db, user_id=user_id, operation_type="update", memory_id=item.id)
    record_audit_event(
        db,
        actor_id=user_id,
        event_type="memory.restored",
        entity_type="memory_item",
        entity_id=item.id,
        metadata={"category": item.category, "restored_status": item.status},
    )
    db.flush()
    return item


def delete_memory_permanently(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
) -> None:
    """Permanently delete a MemoryItem and cascade-delete revisions, links, logs, and feedback.

    Writes only a content-free audit_events tombstone (no memory content or title retained).
    """
    item = get_memory_by_id(db, user_id=user_id, memory_id=memory_id, record_access=False)
    category = item.category
    db.delete(item)
    record_audit_event(
        db,
        actor_id=user_id,
        event_type="memory.deleted",
        entity_type="memory_item",
        entity_id=memory_id,
        metadata={"category": category, "permanent": True},
    )
    db.flush()


def create_memory_relationship(
    db: Session,
    *,
    user_id: uuid.UUID,
    source_memory_id: uuid.UUID,
    target_memory_id: uuid.UUID,
    relation_type: str,
) -> MemoryRelationship:
    """Create an owner-scoped directed MemoryRelationship between two owned memories."""
    if source_memory_id == target_memory_id:
        raise MemoryPersistenceError("Self-relationships are not allowed.")

    count = db.scalars(
        select(MemoryItem.id).where(
            and_(
                MemoryItem.user_id == user_id,
                MemoryItem.id.in_([source_memory_id, target_memory_id]),
            )
        )
    ).all()
    if len(set(count)) != 2:
        raise MemoryNotFoundError("Both source and target memories must exist and belong to user.")

    rel = MemoryRelationship(
        user_id=user_id,
        source_memory_id=source_memory_id,
        target_memory_id=target_memory_id,
        relation_type=relation_type,
    )
    db.add(rel)
    db.flush()
    return rel


def record_memory_feedback(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
    feedback_type: str,
    explanation: str | None = None,
) -> MemoryFeedback:
    """Record user feedback for an owned MemoryItem without mutating the memory itself."""
    get_memory_by_id(db, user_id=user_id, memory_id=memory_id, record_access=False)
    feedback = MemoryFeedback(
        user_id=user_id,
        memory_id=memory_id,
        feedback_type=feedback_type,
        explanation=explanation,
    )
    db.add(feedback)
    _log_access(db, user_id=user_id, operation_type="feedback", memory_id=memory_id)
    record_audit_event(
        db,
        actor_id=user_id,
        event_type="memory.feedback_recorded",
        entity_type="memory_item",
        entity_id=memory_id,
        metadata={"feedback_type": feedback_type},
    )
    db.flush()
    return feedback

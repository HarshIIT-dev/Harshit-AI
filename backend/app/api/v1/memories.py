"""Authenticated, owner-scoped Memory Management REST endpoints under /api/v1/memories."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.db.models import MemoryItem, MemoryRelationship, User
from app.db.session import get_db
from app.schemas.common import PaginatedResponse
from app.schemas.memories import (
    MemoryCategory,
    MemoryConfirmationStatus,
    MemoryConfirmRequest,
    MemoryDetailResponse,
    MemoryItemResponse,
    MemoryProvenanceType,
    MemoryRelationshipSummary,
    MemoryRevisionSummary,
    MemorySearchHitResponse,
    MemorySearchResponse,
    MemoryStatus,
    MemorySummaryResponse,
    MemoryUpdateRequest,
)
from app.services.memory import (
    ConcurrentMemoryUpdateError,
    MemoryNotFoundError,
    MemoryPersistenceError,
    _assert_owned_goal,
    _assert_owned_project,
    archive_memory,
    delete_memory_permanently,
    get_memory_detail,
    get_memory_summary_counts,
    list_memories_paginated,
    restore_memory,
    update_memory,
)
from app.services.memory_admission import confirm_candidate_memory
from app.services.memory_retrieval import retrieve_relevant_memories
from app.services.memory_sensitivity import screen_memory_sensitivity

router = APIRouter(prefix="/memories", tags=["memories"])


def _compute_eligibility(item: MemoryItem) -> tuple[bool, bool, list[str]]:
    now = datetime.now(UTC)
    is_expired = False
    if item.expires_at is not None:
        exp = item.expires_at if item.expires_at.tzinfo else item.expires_at.replace(tzinfo=UTC)
        is_expired = exp <= now

    reasons: list[str] = []
    if item.status != "active":
        reasons.append(f"STATUS_{item.status.upper()}")
    if item.confirmation_status != "confirmed":
        reasons.append(f"CONFIRMATION_{item.confirmation_status.upper()}")
    if is_expired:
        reasons.append("EXPIRED")

    return is_expired, len(reasons) == 0, reasons


def _load_conflict_map(
    db: Session, *, user_id: uuid.UUID, memory_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[uuid.UUID]]:
    conflict_map: dict[uuid.UUID, list[uuid.UUID]] = {mid: [] for mid in memory_ids}
    if not memory_ids:
        return conflict_map
    rels = db.scalars(
        select(MemoryRelationship).where(
            MemoryRelationship.user_id == user_id,
            MemoryRelationship.relation_type == "contradicts",
            (MemoryRelationship.source_memory_id.in_(memory_ids))
            | (MemoryRelationship.target_memory_id.in_(memory_ids)),
        )
    ).all()
    for rel in rels:
        if rel.source_memory_id in conflict_map:
            conflict_map[rel.source_memory_id].append(rel.target_memory_id)
        if rel.target_memory_id in conflict_map:
            conflict_map[rel.target_memory_id].append(rel.source_memory_id)
    return conflict_map


def _to_item_response(
    item: MemoryItem, conflicting_ids: list[uuid.UUID]
) -> MemoryItemResponse:
    is_expired, eligible, reasons = _compute_eligibility(item)
    return MemoryItemResponse(
        id=item.id,
        category=item.category,
        title=item.title,
        content=item.content,
        provenance_type=item.provenance_type,
        source_trust=item.source_trust,
        source_ref=item.source_ref,
        project_id=item.project_id,
        goal_id=item.goal_id,
        confidence=round(float(item.confidence), 4),
        confirmation_status=item.confirmation_status,
        status=item.status,
        revision_number=item.revision_number,
        is_expired=is_expired,
        retrieval_eligible=eligible,
        exclusion_reasons=reasons,
        has_conflict=bool(conflicting_ids),
        conflicting_memory_ids=conflicting_ids,
        last_accessed_at=item.last_accessed_at,
        expires_at=item.expires_at,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


@router.get("/summary", response_model=MemorySummaryResponse)
def get_memories_summary(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> MemorySummaryResponse:
    """Return live owner-scoped memory counts."""
    counts = get_memory_summary_counts(db, user_id=user.id)
    return MemorySummaryResponse(**counts)


@router.get("/search", response_model=MemorySearchResponse)
def search_memories(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    q: Annotated[str, Query(max_length=500)] = "",
    category: Annotated[MemoryCategory | None, Query()] = None,
    project_id: Annotated[uuid.UUID | None, Query()] = None,
    goal_id: Annotated[uuid.UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=25)] = 10,
) -> MemorySearchResponse:
    """Search eligible owner-scoped memories using Phase 5D PostgreSQL FTS retrieval."""
    try:
        res = retrieve_relevant_memories(
            db,
            user_id=user.id,
            query=q,
            categories=[category] if category else None,
            project_id=project_id,
            goal_id=goal_id,
            limit=limit,
            record_access=True,
        )
        db.commit()
    except MemoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    hits = [
        MemorySearchHitResponse(
            item=_to_item_response(h.item, h.conflicting_memory_ids),
            score=h.score,
            retrieval_explanation=(
                f"Lexical score {h.score:.2f} (match={h.fts_rank:.2f}, "
                f"scope={h.scope_boost:.2f}, trust={h.trust_weight:.2f})"
                + (" — has conflicting memory" if h.has_conflict else "")
            ),
        )
        for h in res.hits
    ]
    return MemorySearchResponse(
        hits=hits,
        considered_count=res.considered_count,
        outcome=res.outcome,
        reason=res.reason,
    )


@router.get("", response_model=PaginatedResponse[MemoryItemResponse])
def list_memories_endpoint(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    category: Annotated[MemoryCategory | None, Query()] = None,
    status_filter: Annotated[MemoryStatus | None, Query(alias="status")] = None,
    confirmation_status: Annotated[MemoryConfirmationStatus | None, Query()] = None,
    provenance_type: Annotated[MemoryProvenanceType | None, Query()] = None,
    project_id: Annotated[uuid.UUID | None, Query()] = None,
    goal_id: Annotated[uuid.UUID | None, Query()] = None,
    include_expired: Annotated[bool, Query()] = False,
    expired_only: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PaginatedResponse[MemoryItemResponse]:
    """List owner-scoped memories with bounded pagination and filtering."""
    try:
        if project_id is not None:
            _assert_owned_project(db, user.id, project_id)
        if goal_id is not None:
            _assert_owned_goal(db, user.id, goal_id)
    except MemoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    items, total = list_memories_paginated(
        db,
        user_id=user.id,
        category=category,
        status=status_filter,
        confirmation_status=confirmation_status,
        provenance_type=provenance_type,
        project_id=project_id,
        goal_id=goal_id,
        include_expired=include_expired,
        expired_only=expired_only,
        limit=limit,
        offset=offset,
    )
    conflict_map = _load_conflict_map(db, user_id=user.id, memory_ids=[i.id for i in items])
    return PaginatedResponse(
        items=[_to_item_response(i, conflict_map.get(i.id, [])) for i in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{memory_id}", response_model=MemoryDetailResponse)
def get_memory_detail_endpoint(
    memory_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> MemoryDetailResponse:
    """Inspect a single owner-scoped memory with revisions and relationships."""
    try:
        item, revisions, relationships = get_memory_detail(
            db, user_id=user.id, memory_id=memory_id
        )
        db.commit()
    except MemoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    conflict_ids = [
        rel.target_memory_id if rel.source_memory_id == item.id else rel.source_memory_id
        for rel in relationships
        if rel.relation_type == "contradicts"
    ]
    base = _to_item_response(item, conflict_ids)
    return MemoryDetailResponse(
        **base.model_dump(),
        revisions=[MemoryRevisionSummary.model_validate(r) for r in revisions],
        relationships=[
            MemoryRelationshipSummary(
                id=r.id,
                source_memory_id=r.source_memory_id,
                target_memory_id=r.target_memory_id,
                relation_type=r.relation_type,
                created_at=r.created_at,
            )
            for r in relationships
        ],
    )


@router.patch("/{memory_id}", response_model=MemoryItemResponse)
def update_memory_endpoint(
    memory_id: uuid.UUID,
    payload: MemoryUpdateRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> MemoryItemResponse:
    """Correct memory content with optimistic concurrency and sensitivity re-screening."""
    screening = screen_memory_sensitivity(title=payload.title or "", content=payload.content)
    if screening.blocked:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Updated content blocked by sensitivity policy "
                f"({', '.join(screening.reason_codes)})."
            ),
        )

    try:
        updated = update_memory(
            db,
            user_id=user.id,
            memory_id=memory_id,
            expected_revision=payload.expected_revision,
            new_content=payload.content,
            new_title=payload.title,
            change_source="user_edit",
            actor_type="user",
        )
        db.commit()
    except MemoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ConcurrentMemoryUpdateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except MemoryPersistenceError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    conflict_map = _load_conflict_map(db, user_id=user.id, memory_ids=[updated.id])
    return _to_item_response(updated, conflict_map.get(updated.id, []))


@router.post("/{memory_id}/confirm", response_model=MemoryItemResponse)
def confirm_memory_endpoint(
    memory_id: uuid.UUID,
    payload: MemoryConfirmRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> MemoryItemResponse:
    """Explicitly confirm or reject a pending memory candidate via Phase 5C admission."""
    try:
        item = confirm_candidate_memory(
            db, user_id=user.id, memory_id=memory_id, confirm=payload.confirm
        )
        db.commit()
    except MemoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except MemoryPersistenceError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    conflict_map = _load_conflict_map(db, user_id=user.id, memory_ids=[item.id])
    return _to_item_response(item, conflict_map.get(item.id, []))


@router.post("/{memory_id}/archive", response_model=MemoryItemResponse)
def archive_memory_endpoint(
    memory_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> MemoryItemResponse:
    """Soft-archive an owned memory (preserves revisions, excludes from retrieval)."""
    try:
        item = archive_memory(db, user_id=user.id, memory_id=memory_id)
        db.commit()
    except MemoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    conflict_map = _load_conflict_map(db, user_id=user.id, memory_ids=[item.id])
    return _to_item_response(item, conflict_map.get(item.id, []))


@router.post("/{memory_id}/restore", response_model=MemoryItemResponse)
def restore_memory_endpoint(
    memory_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> MemoryItemResponse:
    """Restore an archived, non-expired, non-rejected memory."""
    try:
        item = restore_memory(db, user_id=user.id, memory_id=memory_id)
        db.commit()
    except MemoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except MemoryPersistenceError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    conflict_map = _load_conflict_map(db, user_id=user.id, memory_ids=[item.id])
    return _to_item_response(item, conflict_map.get(item.id, []))


@router.delete("/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_memory_endpoint(
    memory_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """Permanently delete an owned memory with full cascade and content-free tombstone."""
    try:
        delete_memory_permanently(db, user_id=user.id, memory_id=memory_id)
        db.commit()
    except MemoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)

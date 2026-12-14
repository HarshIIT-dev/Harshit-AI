"""Goals CRUD endpoints under /api/v1/goals."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.db.models import Goal, GoalMilestoneDependency, User
from app.db.session import get_db
from app.orchestration.provider import ModelProvider
from app.schemas.common import GoalStatus, PaginatedResponse, Priority
from app.schemas.goal_intelligence import (
    GoalHealthResponse,
    GoalMilestoneDetailResponse,
    GoalProgressResponse,
    GoalProposalDecisionRequest,
    GoalProposalGenerateRequest,
    GoalProposalResponse,
    MilestoneDependencyGraphResponse,
    MilestoneEvidenceSubmitRequest,
    MilestoneStatusUpdateRequest,
)
from app.schemas.goals import GoalCreate, GoalResponse, GoalUpdate
from app.services.audit import record_audit_event
from app.services.goal_intelligence import (
    GoalNotFoundError,
    GoalProposalConflictError,
    GoalProposalExpiredError,
    approve_and_apply_proposal,
    generate_goal_proposal,
    get_goal_proposal,
    list_goal_proposals,
    persist_expired_proposal,
    reject_goal_proposal,
    submit_milestone_evidence,
    update_milestone_status,
)
from app.services.goal_progress import (
    build_goal_response,
    compute_goal_health,
    compute_goal_progress,
    get_milestone_dependency_graph,
)
from app.services.goal_version import advance_goal_version, lock_goal_for_mutation

router = APIRouter(prefix="/goals", tags=["goals"])


@router.get("", response_model=PaginatedResponse[GoalResponse], summary="List goals")
def list_goals(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    status_filter: Annotated[GoalStatus | None, Query(alias="status")] = None,
    category: Annotated[str | None, Query()] = None,
    priority: Annotated[Priority | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PaginatedResponse[GoalResponse]:
    """Return paginated goals owned by the authenticated user."""
    filters = [Goal.user_id == user.id]
    if status_filter is not None:
        filters.append(Goal.status == status_filter)
    if category is not None:
        filters.append(Goal.category == category)
    if priority is not None:
        filters.append(Goal.priority == priority)

    total = db.scalar(select(func.count(Goal.id)).where(*filters)) or 0
    rows = db.scalars(
        select(Goal)
        .where(*filters)
        .order_by(Goal.updated_at.desc(), Goal.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    return PaginatedResponse[GoalResponse](
        items=[build_goal_response(db, user_id=user.id, goal=row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "",
    response_model=GoalResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create goal",
)
def create_goal(
    payload: GoalCreate,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> GoalResponse:
    """Create a new goal and record an audit event."""
    goal = Goal(
        user_id=user.id,
        title=payload.title.strip(),
        description=payload.description.strip(),
        category=payload.category.strip(),
        status=payload.status,
        priority=payload.priority,
        target_date=payload.target_date,
        # Authoritative progress comes exclusively from milestones; new goals start at 0.
        progress=0,
    )
    db.add(goal)
    db.flush()

    record_audit_event(
        db,
        actor_id=user.id,
        event_type="goal.created",
        entity_type="goal",
        entity_id=goal.id,
        metadata={"category": goal.category, "priority": goal.priority},
    )
    return build_goal_response(db, user_id=user.id, goal=goal)


@router.get("/{goal_id}", response_model=GoalResponse, summary="Get goal by ID")
def get_goal(
    goal_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> GoalResponse:
    """Retrieve a single goal owned by the authenticated user."""
    goal = db.scalar(select(Goal).where(Goal.id == goal_id, Goal.user_id == user.id))
    if goal is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Goal not found.")
    return build_goal_response(db, user_id=user.id, goal=goal)


@router.patch("/{goal_id}", response_model=GoalResponse, summary="Update goal")
def update_goal(
    goal_id: uuid.UUID,
    payload: GoalUpdate,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> GoalResponse:
    """Partially update a goal with row locking and centralized version advancement."""
    try:
        goal = lock_goal_for_mutation(db, user_id=user.id, goal_id=goal_id)
    except GoalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    updates = payload.model_dump(exclude_unset=True)
    # Manual progress updates cannot overwrite deterministic milestone-calculated progress.
    updates.pop("progress", None)
    expected_version = updates.pop("expected_version", None)
    for field, value in updates.items():
        if isinstance(value, str):
            value = value.strip()
        setattr(goal, field, value)

    if updates:
        try:
            new_version = advance_goal_version(
                db, goal=goal, expected_version=expected_version
            )
        except GoalProposalConflictError as exc:
            db.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        record_audit_event(
            db,
            actor_id=user.id,
            event_type="goal.updated",
            entity_type="goal",
            entity_id=goal.id,
            metadata={
                "updated_fields": sorted(updates.keys()),
                "status": goal.status,
                "goal_version": new_version,
            },
        )
    elif expected_version is not None and int(goal.version) != expected_version:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Stale goal version (expected {expected_version}, actual {goal.version}).",
        )
    return build_goal_response(db, user_id=user.id, goal=goal)


@router.delete("/{goal_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete goal")
def delete_goal(
    goal_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> None:
    """Delete a goal and record an audit event."""
    goal = db.scalar(select(Goal).where(Goal.id == goal_id, Goal.user_id == user.id))
    if goal is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Goal not found.")

    db.delete(goal)
    record_audit_event(
        db,
        actor_id=user.id,
        event_type="goal.deleted",
        entity_type="goal",
        entity_id=goal_id,
    )


def _get_owned_goal(db: Session, *, user_id: uuid.UUID, goal_id: uuid.UUID) -> Goal:
    goal = db.scalar(select(Goal).where(Goal.id == goal_id, Goal.user_id == user_id))
    if goal is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Goal not found.")
    return goal


@router.post(
    "/{goal_id}/proposals",
    response_model=GoalProposalResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate goal decomposition proposal",
)
def generate_proposal_endpoint(
    goal_id: uuid.UUID,
    payload: GoalProposalGenerateRequest,
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> GoalProposalResponse:
    """Generate a bounded, untrusted AI goal decomposition proposal for user review."""
    provider: ModelProvider = request.app.state.model_provider
    try:
        res = generate_goal_proposal(
            db,
            user=user,
            goal_id=goal_id,
            provider=provider,
            additional_context=payload.additional_context,
        )
        db.commit()
        return res
    except GoalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except GoalProposalConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get(
    "/{goal_id}/proposals",
    response_model=list[GoalProposalResponse],
    summary="List goal decomposition proposals",
)
def list_proposals_endpoint(
    goal_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> list[GoalProposalResponse]:
    """List owner-scoped GoalProposals for a goal."""
    try:
        return list_goal_proposals(db, user_id=user.id, goal_id=goal_id)
    except GoalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except GoalProposalConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get(
    "/{goal_id}/proposals/{proposal_id}",
    response_model=GoalProposalResponse,
    summary="Get goal proposal detail",
)
def get_proposal_endpoint(
    goal_id: uuid.UUID,
    proposal_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> GoalProposalResponse:
    """Retrieve a single owner-scoped GoalProposal."""
    try:
        return get_goal_proposal(db, user_id=user.id, goal_id=goal_id, proposal_id=proposal_id)
    except GoalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except GoalProposalConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post(
    "/{goal_id}/proposals/{proposal_id}/approve",
    response_model=GoalProposalResponse,
    summary="Approve and apply goal proposal",
)
def approve_proposal_endpoint(
    goal_id: uuid.UUID,
    proposal_id: uuid.UUID,
    payload: GoalProposalDecisionRequest,
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> GoalProposalResponse:
    """Explicitly approve and transactionally apply a validated GoalProposal."""
    try:
        res = approve_and_apply_proposal(
            db,
            user_id=user.id,
            goal_id=goal_id,
            proposal_id=proposal_id,
            expected_proposal_version=payload.expected_proposal_version,
        )
        db.commit()
        return res
    except GoalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except GoalProposalExpiredError as exc:
        db.rollback()
        session_factory = getattr(request.app.state, "session_factory", None)
        if session_factory is not None:
            persist_expired_proposal(
                session_factory=session_factory,
                user_id=exc.user_id,
                goal_id=exc.goal_id,
                proposal_id=exc.proposal_id,
            )
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except GoalProposalConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post(
    "/{goal_id}/proposals/{proposal_id}/reject",
    response_model=GoalProposalResponse,
    summary="Reject goal proposal",
)
def reject_proposal_endpoint(
    goal_id: uuid.UUID,
    proposal_id: uuid.UUID,
    payload: GoalProposalDecisionRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> GoalProposalResponse:
    """Explicitly reject a GoalProposal without mutating the goal."""
    try:
        res = reject_goal_proposal(
            db,
            user_id=user.id,
            goal_id=goal_id,
            proposal_id=proposal_id,
            expected_proposal_version=payload.expected_proposal_version,
            reason=payload.reason,
        )
        db.commit()
        return res
    except GoalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except GoalProposalConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get(
    "/{goal_id}/progress",
    response_model=GoalProgressResponse,
    summary="Get deterministic goal progress",
)
def get_goal_progress_endpoint(
    goal_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> GoalProgressResponse:
    """Compute deterministic progress, evidence completeness, and dependency readiness."""
    goal = _get_owned_goal(db, user_id=user.id, goal_id=goal_id)
    return compute_goal_progress(db, user_id=user.id, goal=goal)


@router.get(
    "/{goal_id}/health",
    response_model=GoalHealthResponse,
    summary="Get deterministic goal health",
)
def get_goal_health_endpoint(
    goal_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> GoalHealthResponse:
    """Compute deterministic goal health state and underlying factual explanation."""
    goal = _get_owned_goal(db, user_id=user.id, goal_id=goal_id)
    return compute_goal_health(db, user_id=user.id, goal=goal)


@router.get(
    "/{goal_id}/milestones/dependencies",
    response_model=MilestoneDependencyGraphResponse,
    summary="Get milestone dependency graph",
)
def get_milestone_dependencies_endpoint(
    goal_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> MilestoneDependencyGraphResponse:
    """Return owner-scoped milestones, prerequisite edges, and topological order."""
    _get_owned_goal(db, user_id=user.id, goal_id=goal_id)
    return get_milestone_dependency_graph(db, user_id=user.id, goal_id=goal_id)


@router.post(
    "/{goal_id}/milestones/{milestone_id}/evidence",
    response_model=GoalMilestoneDetailResponse,
    summary="Submit milestone evidence",
)
def submit_milestone_evidence_endpoint(
    goal_id: uuid.UUID,
    milestone_id: uuid.UUID,
    payload: MilestoneEvidenceSubmitRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> GoalMilestoneDetailResponse:
    """Submit user evidence for a GoalMilestone."""
    try:
        ms = submit_milestone_evidence(
            db,
            user_id=user.id,
            goal_id=goal_id,
            milestone_id=milestone_id,
            summary=payload.summary,
            reference=payload.reference,
            mark_ready_for_review=payload.mark_ready_for_review,
        )
        db.commit()
        deps = list(
            db.scalars(
                select(GoalMilestoneDependency.depends_on_milestone_id).where(
                    GoalMilestoneDependency.milestone_id == ms.id,
                    GoalMilestoneDependency.user_id == user.id,
                )
            ).all()
        )
        return GoalMilestoneDetailResponse(
            id=ms.id,
            goal_id=ms.goal_id,
            parent_milestone_id=ms.parent_milestone_id,
            title=ms.title,
            description=ms.description,
            status=ms.status,  # type: ignore[arg-type]
            weight=float(ms.weight),
            success_criteria_json=list(ms.success_criteria_json or []),
            evidence_status=ms.evidence_status,  # type: ignore[arg-type]
            evidence_json=list(ms.evidence_json or []),
            estimated_effort_hours=ms.estimated_effort_hours,
            provenance_type=ms.provenance_type,
            target_date=ms.target_date,
            completed_at=ms.completed_at,
            position=ms.position,
            depends_on_milestone_ids=deps,
        )
    except GoalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except GoalProposalConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.patch(
    "/{goal_id}/milestones/{milestone_id}/status",
    response_model=GoalMilestoneDetailResponse,
    summary="Update milestone status",
)
def update_milestone_status_endpoint(
    goal_id: uuid.UUID,
    milestone_id: uuid.UUID,
    payload: MilestoneStatusUpdateRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> GoalMilestoneDetailResponse:
    """Update GoalMilestone status with deterministic prerequisite and evidence checks."""
    try:
        ms = update_milestone_status(
            db,
            user_id=user.id,
            goal_id=goal_id,
            milestone_id=milestone_id,
            new_status=payload.status,
            expected_goal_version=payload.expected_goal_version,
        )
        db.commit()
        deps = list(
            db.scalars(
                select(GoalMilestoneDependency.depends_on_milestone_id).where(
                    GoalMilestoneDependency.milestone_id == ms.id,
                    GoalMilestoneDependency.user_id == user.id,
                )
            ).all()
        )
        return GoalMilestoneDetailResponse(
            id=ms.id,
            goal_id=ms.goal_id,
            parent_milestone_id=ms.parent_milestone_id,
            title=ms.title,
            description=ms.description,
            status=ms.status,  # type: ignore[arg-type]
            weight=float(ms.weight),
            success_criteria_json=list(ms.success_criteria_json or []),
            evidence_status=ms.evidence_status,  # type: ignore[arg-type]
            evidence_json=list(ms.evidence_json or []),
            estimated_effort_hours=ms.estimated_effort_hours,
            provenance_type=ms.provenance_type,
            target_date=ms.target_date,
            completed_at=ms.completed_at,
            position=ms.position,
            depends_on_milestone_ids=deps,
        )
    except GoalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except GoalProposalConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

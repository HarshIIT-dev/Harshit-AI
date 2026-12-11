"""Goals CRUD endpoints under /api/v1/goals."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.db.models import Goal, User
from app.db.session import get_db
from app.schemas.common import GoalStatus, PaginatedResponse, Priority
from app.schemas.goals import GoalCreate, GoalResponse, GoalUpdate
from app.services.audit import record_audit_event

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
        items=[GoalResponse.model_validate(row) for row in rows],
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
        progress=payload.progress,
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
    return GoalResponse.model_validate(goal)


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
    return GoalResponse.model_validate(goal)


@router.patch("/{goal_id}", response_model=GoalResponse, summary="Update goal")
def update_goal(
    goal_id: uuid.UUID,
    payload: GoalUpdate,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> GoalResponse:
    """Partially update a goal and record an audit event."""
    goal = db.scalar(select(Goal).where(Goal.id == goal_id, Goal.user_id == user.id))
    if goal is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Goal not found.")

    updates = payload.model_dump(exclude_unset=True)
    for field, value in updates.items():
        if isinstance(value, str):
            value = value.strip()
        setattr(goal, field, value)

    if updates:
        db.flush()
        record_audit_event(
            db,
            actor_id=user.id,
            event_type="goal.updated",
            entity_type="goal",
            entity_id=goal.id,
            metadata={"updated_fields": sorted(updates.keys()), "status": goal.status},
        )
    return GoalResponse.model_validate(goal)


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

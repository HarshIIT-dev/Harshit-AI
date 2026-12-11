"""Tasks CRUD endpoints under /api/v1/tasks."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.db.models import Goal, Project, Task, User
from app.db.session import get_db
from app.schemas.common import PaginatedResponse, Priority, TaskStatus
from app.schemas.tasks import TaskCreate, TaskResponse, TaskUpdate
from app.services.audit import record_audit_event

router = APIRouter(prefix="/tasks", tags=["tasks"])


def _verify_links(
    db: Session,
    user_id: uuid.UUID,
    project_id: uuid.UUID | None,
    goal_id: uuid.UUID | None,
) -> None:
    if project_id is not None:
        project = db.scalar(
            select(Project.id).where(Project.id == project_id, Project.user_id == user_id)
        )
        if project is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Associated project not found.",
            )
    if goal_id is not None:
        goal = db.scalar(select(Goal.id).where(Goal.id == goal_id, Goal.user_id == user_id))
        if goal is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Associated goal not found.",
            )


@router.get("", response_model=PaginatedResponse[TaskResponse], summary="List tasks")
def list_tasks(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    status_filter: Annotated[TaskStatus | None, Query(alias="status")] = None,
    priority: Annotated[Priority | None, Query()] = None,
    project_id: Annotated[uuid.UUID | None, Query()] = None,
    goal_id: Annotated[uuid.UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PaginatedResponse[TaskResponse]:
    """Return paginated tasks owned by the authenticated user."""
    filters = [Task.user_id == user.id]
    if status_filter is not None:
        filters.append(Task.status == status_filter)
    if priority is not None:
        filters.append(Task.priority == priority)
    if project_id is not None:
        filters.append(Task.project_id == project_id)
    if goal_id is not None:
        filters.append(Task.goal_id == goal_id)

    total = db.scalar(select(func.count(Task.id)).where(*filters)) or 0
    rows = db.scalars(
        select(Task)
        .where(*filters)
        .order_by(Task.due_date.asc().nulls_last(), Task.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    return PaginatedResponse[TaskResponse](
        items=[TaskResponse.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "",
    response_model=TaskResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create task",
)
def create_task(
    payload: TaskCreate,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> TaskResponse:
    """Create a new task and record an audit event."""
    _verify_links(db, user.id, payload.project_id, payload.goal_id)
    completed_at = datetime.now(UTC) if payload.status == "completed" else None

    task = Task(
        user_id=user.id,
        project_id=payload.project_id,
        goal_id=payload.goal_id,
        title=payload.title.strip(),
        description=payload.description.strip(),
        status=payload.status,
        priority=payload.priority,
        due_date=payload.due_date,
        completed_at=completed_at,
    )
    db.add(task)
    db.flush()

    record_audit_event(
        db,
        actor_id=user.id,
        event_type="task.created",
        entity_type="task",
        entity_id=task.id,
        metadata={"priority": task.priority, "status": task.status},
    )
    return TaskResponse.model_validate(task)


@router.get("/{task_id}", response_model=TaskResponse, summary="Get task by ID")
def get_task(
    task_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> TaskResponse:
    """Retrieve a single task owned by the authenticated user."""
    task = db.scalar(select(Task).where(Task.id == task_id, Task.user_id == user.id))
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")
    return TaskResponse.model_validate(task)


@router.patch("/{task_id}", response_model=TaskResponse, summary="Update task")
def update_task(
    task_id: uuid.UUID,
    payload: TaskUpdate,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> TaskResponse:
    """Partially update a task, manage completed_at, and record an audit event."""
    task = db.scalar(select(Task).where(Task.id == task_id, Task.user_id == user.id))
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")

    updates = payload.model_dump(exclude_unset=True)
    _verify_links(
        db,
        user.id,
        updates.get("project_id"),
        updates.get("goal_id"),
    )

    previous_status = task.status
    for field, value in updates.items():
        if isinstance(value, str):
            value = value.strip()
        setattr(task, field, value)

    if "status" in updates:
        if task.status == "completed" and previous_status != "completed":
            task.completed_at = datetime.now(UTC)
        elif task.status != "completed":
            task.completed_at = None

    if updates:
        db.flush()
        event_type = (
            "task.completed"
            if task.status == "completed" and previous_status != "completed"
            else "task.updated"
        )
        record_audit_event(
            db,
            actor_id=user.id,
            event_type=event_type,
            entity_type="task",
            entity_id=task.id,
            metadata={"updated_fields": sorted(updates.keys()), "status": task.status},
        )
    return TaskResponse.model_validate(task)


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete task")
def delete_task(
    task_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> None:
    """Delete a task and record an audit event."""
    task = db.scalar(select(Task).where(Task.id == task_id, Task.user_id == user.id))
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")

    db.delete(task)
    record_audit_event(
        db,
        actor_id=user.id,
        event_type="task.deleted",
        entity_type="task",
        entity_id=task_id,
    )

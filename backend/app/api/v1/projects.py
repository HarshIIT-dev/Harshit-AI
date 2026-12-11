"""Projects CRUD endpoints under /api/v1/projects."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.db.models import Goal, Project, User
from app.db.session import get_db
from app.schemas.common import PaginatedResponse, Priority, ProjectStatus
from app.schemas.projects import ProjectCreate, ProjectResponse, ProjectUpdate
from app.services.audit import record_audit_event

router = APIRouter(prefix="/projects", tags=["projects"])


def _verify_goal_ownership(db: Session, user_id: uuid.UUID, goal_id: uuid.UUID | None) -> None:
    if goal_id is None:
        return
    goal = db.scalar(select(Goal.id).where(Goal.id == goal_id, Goal.user_id == user_id))
    if goal is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Associated goal not found.",
        )


@router.get("", response_model=PaginatedResponse[ProjectResponse], summary="List projects")
def list_projects(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    status_filter: Annotated[ProjectStatus | None, Query(alias="status")] = None,
    goal_id: Annotated[uuid.UUID | None, Query()] = None,
    priority: Annotated[Priority | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PaginatedResponse[ProjectResponse]:
    """Return paginated projects owned by the authenticated user."""
    filters = [Project.user_id == user.id]
    if status_filter is not None:
        filters.append(Project.status == status_filter)
    if goal_id is not None:
        filters.append(Project.goal_id == goal_id)
    if priority is not None:
        filters.append(Project.priority == priority)

    total = db.scalar(select(func.count(Project.id)).where(*filters)) or 0
    rows = db.scalars(
        select(Project)
        .where(*filters)
        .order_by(Project.updated_at.desc(), Project.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    return PaginatedResponse[ProjectResponse](
        items=[ProjectResponse.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create project",
)
def create_project(
    payload: ProjectCreate,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ProjectResponse:
    """Create a new project and record an audit event."""
    _verify_goal_ownership(db, user.id, payload.goal_id)

    project = Project(
        user_id=user.id,
        goal_id=payload.goal_id,
        name=payload.name.strip(),
        description=payload.description.strip(),
        status=payload.status,
        priority=payload.priority,
        start_date=payload.start_date,
        target_date=payload.target_date,
    )
    db.add(project)
    db.flush()

    record_audit_event(
        db,
        actor_id=user.id,
        event_type="project.created",
        entity_type="project",
        entity_id=project.id,
        metadata={
            "priority": project.priority,
            "goal_id": str(project.goal_id) if project.goal_id else None,
        },
    )
    return ProjectResponse.model_validate(project)


@router.get("/{project_id}", response_model=ProjectResponse, summary="Get project by ID")
def get_project(
    project_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ProjectResponse:
    """Retrieve a single project owned by the authenticated user."""
    project = db.scalar(
        select(Project).where(Project.id == project_id, Project.user_id == user.id)
    )
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")
    return ProjectResponse.model_validate(project)


@router.patch("/{project_id}", response_model=ProjectResponse, summary="Update project")
def update_project(
    project_id: uuid.UUID,
    payload: ProjectUpdate,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ProjectResponse:
    """Partially update a project and record an audit event."""
    project = db.scalar(
        select(Project).where(Project.id == project_id, Project.user_id == user.id)
    )
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")

    updates = payload.model_dump(exclude_unset=True)
    if "goal_id" in updates:
        _verify_goal_ownership(db, user.id, updates["goal_id"])

    for field, value in updates.items():
        if isinstance(value, str):
            value = value.strip()
        setattr(project, field, value)

    if updates:
        db.flush()
        record_audit_event(
            db,
            actor_id=user.id,
            event_type="project.updated",
            entity_type="project",
            entity_id=project.id,
            metadata={"updated_fields": sorted(updates.keys()), "status": project.status},
        )
    return ProjectResponse.model_validate(project)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete project")
def delete_project(
    project_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> None:
    """Delete a project and record an audit event."""
    project = db.scalar(
        select(Project).where(Project.id == project_id, Project.user_id == user.id)
    )
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")

    db.delete(project)
    record_audit_event(
        db,
        actor_id=user.id,
        event_type="project.deleted",
        entity_type="project",
        entity_id=project_id,
    )

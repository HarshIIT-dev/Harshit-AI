"""Read-only authenticated Personal Context endpoint under /api/v1/personal-context."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.db.models import User
from app.db.session import get_db
from app.schemas.personal_context import (
    ContextScope,
    PersonalContextOptions,
    PersonalContextResponse,
)
from app.services.memory import MemoryNotFoundError
from app.services.personal_context import build_personal_context

router = APIRouter(prefix="/personal-context", tags=["personal-context"])

_ALLOWED_QUERY_PARAMS: frozenset[str] = frozenset(
    {
        "scope",
        "q",
        "project_id",
        "goal_id",
        "task_id",
        "include_goals",
        "include_projects",
        "include_tasks",
        "include_memories",
        "max_items",
        "max_serialized_bytes",
    }
)


@router.get("", response_model=PersonalContextResponse)
def get_personal_context(
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    scope: Annotated[ContextScope, Query()] = "unified",
    q: Annotated[str, Query(max_length=500)] = "",
    project_id: Annotated[uuid.UUID | None, Query()] = None,
    goal_id: Annotated[uuid.UUID | None, Query()] = None,
    task_id: Annotated[uuid.UUID | None, Query()] = None,
    include_goals: Annotated[bool, Query()] = True,
    include_projects: Annotated[bool, Query()] = True,
    include_tasks: Annotated[bool, Query()] = True,
    include_memories: Annotated[bool, Query()] = True,
    max_items: Annotated[int, Query(ge=1, le=25)] = 10,
    max_serialized_bytes: Annotated[int, Query(ge=4096, le=65536)] = 32768,
) -> PersonalContextResponse:
    """Assemble and return a read-only, owner-scoped hybrid Personal Context snapshot."""
    unknown_params = sorted(set(request.query_params.keys()) - _ALLOWED_QUERY_PARAMS)
    if unknown_params:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unknown query parameter(s): {', '.join(unknown_params)}",
        )

    options = PersonalContextOptions(
        scope=scope,
        query=q,
        project_id=project_id,
        goal_id=goal_id,
        task_id=task_id,
        include_goals=include_goals,
        include_projects=include_projects,
        include_tasks=include_tasks,
        include_memories=include_memories,
        max_items=max_items,
        max_serialized_bytes=max_serialized_bytes,
    )
    try:
        return build_personal_context(db, user=user, options=options)
    except MemoryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

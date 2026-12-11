"""Activity and audit log query endpoints under /api/v1/activity."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.db.models import AuditEvent, User
from app.db.session import get_db
from app.schemas.common import PaginatedResponse
from app.schemas.dashboard import AuditEventResponse

router = APIRouter(prefix="/activity", tags=["activity"])


@router.get("", response_model=PaginatedResponse[AuditEventResponse], summary="List activity")
def list_activity(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    entity_type: Annotated[str | None, Query()] = None,
    event_type: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PaginatedResponse[AuditEventResponse]:
    """Return paginated audit events for the authenticated user."""
    filters = [AuditEvent.actor_id == user.id]
    if entity_type is not None:
        filters.append(AuditEvent.entity_type == entity_type)
    if event_type is not None:
        filters.append(AuditEvent.event_type == event_type)

    total = db.scalar(select(func.count(AuditEvent.id)).where(*filters)) or 0
    rows = db.scalars(
        select(AuditEvent)
        .where(*filters)
        .order_by(AuditEvent.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    return PaginatedResponse[AuditEventResponse](
        items=[AuditEventResponse.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )

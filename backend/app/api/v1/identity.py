"""Read-only Identity Profile overview endpoint under /api/v1/identity."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.db.models import User
from app.db.session import get_db
from app.schemas.memories import IdentityProfileOverviewResponse
from app.services.memory import get_active_identity_profile

router = APIRouter(prefix="/identity", tags=["identity"])


@router.get("", response_model=IdentityProfileOverviewResponse)
def get_identity_overview(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> IdentityProfileOverviewResponse:
    """Return the authenticated user's active versioned IdentityProfile (read-only)."""
    profile = get_active_identity_profile(db, user_id=user.id)
    if profile is None:
        return IdentityProfileOverviewResponse(
            configured=False,
            preferred_name=user.display_name,
            principles=list(user.identity_principles_json or []),
            preferences=dict(user.preferences_json or {}),
        )
    return IdentityProfileOverviewResponse(
        configured=True,
        version=profile.version,
        preferred_name=profile.preferred_name or user.display_name,
        background_summary=profile.background_summary,
        skills=list(profile.skills_json or []),
        principles=list(profile.principles_json or []),
        preferences=dict(profile.preferences_json or {}),
        constraints=dict(profile.constraints_json or {}),
        reserved_decisions=list(profile.reserved_decisions_json or []),
        updated_at=profile.updated_at,
    )

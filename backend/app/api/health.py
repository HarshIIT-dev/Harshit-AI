"""Health-check endpoint exposing only non-sensitive service metadata."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.core.config import Settings, get_settings

router = APIRouter(tags=["health"])


def get_app_settings(request: Request) -> Settings:
    """Resolve Settings from app.state when available, falling back to cached defaults."""
    state_settings = getattr(request.app.state, "settings", None)
    if isinstance(state_settings, Settings):
        return state_settings
    return get_settings()


class HealthResponse(BaseModel):
    """Public health status response without sensitive configuration."""

    status: Literal["ok"]
    service: str
    version: str
    environment: str


@router.get("/health", response_model=HealthResponse, summary="Service health check")
@router.get(
    "/api/v1/health",
    response_model=HealthResponse,
    summary="Versioned service health check",
)
def health_check(settings: Annotated[Settings, Depends(get_app_settings)]) -> HealthResponse:
    """Return service liveness metadata without exposing secrets or DB credentials."""
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
    )

"""System & model provider status endpoints (never exposes credentials)."""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import get_app_settings, get_current_user
from app.db.models import User
from app.db.session import get_db
from app.services.audit import record_audit_event

router = APIRouter(prefix="/system", tags=["system"])


class ProviderStatusResponse(BaseModel):
    """Non-sensitive model provider configuration and last connection-test status."""

    provider: str
    model: str
    configured: bool
    last_test_ok: bool | None = None
    last_test_message: str | None = None
    last_tested_at: datetime | None = None


def _build_status(request: Request, settings: Settings) -> ProviderStatusResponse:
    provider_name = settings.paios_model_provider
    if provider_name == "gemini":
        has_key = bool(
            settings.gemini_api_key is not None
            and settings.gemini_api_key.get_secret_value().strip()
        )
        model_name = settings.gemini_model
        configured = has_key and bool(model_name.strip())
    else:
        model_name = "paios-deterministic-mock-v1"
        configured = True

    last_test: dict[str, Any] | None = getattr(request.app.state, "provider_test_status", None)
    return ProviderStatusResponse(
        provider=provider_name,
        model=model_name,
        configured=configured,
        last_test_ok=last_test.get("ok") if last_test else None,
        last_test_message=last_test.get("message") if last_test else None,
        last_tested_at=last_test.get("tested_at") if last_test else None,
    )


@router.get(
    "/provider",
    response_model=ProviderStatusResponse,
    summary="Get configured model provider status",
)
def get_provider_status(
    request: Request,
    _user: Annotated[User, Depends(get_current_user)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ProviderStatusResponse:
    """Return configured provider and model metadata without exposing secrets."""
    return _build_status(request, settings)


@router.post(
    "/provider/test",
    response_model=ProviderStatusResponse,
    summary="Run explicit model provider connection test",
)
def test_provider_connection(
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ProviderStatusResponse:
    """Explicitly test configured provider connectivity without creating a workflow."""
    provider = getattr(request.app.state, "model_provider", None)
    if settings.paios_model_provider == "mock":
        ok = True
        message = "Deterministic mock provider is active (no external API call)."
    elif provider is not None and hasattr(provider, "test_connection"):
        ok, message = provider.test_connection()
    else:
        ok = False
        message = "Configured provider does not support connection testing."

    tested_at = datetime.now(UTC)
    request.app.state.provider_test_status = {
        "ok": ok,
        "message": message,
        "tested_at": tested_at,
    }
    record_audit_event(
        db,
        actor_id=user.id,
        event_type="system.provider_tested",
        entity_type="model_provider",
        entity_id=settings.paios_model_provider,
        metadata={"ok": ok},
    )
    return _build_status(request, settings)

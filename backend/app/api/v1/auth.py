"""Single-user authentication, bootstrap, session, and identity profile endpoints."""

import hmac
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import (
    AuthenticatedContext,
    DatabaseLoginRateLimiter,
    clear_auth_cookies,
    create_user_session,
    get_app_settings,
    get_auth_context,
    get_current_user,
    hash_password,
    revoke_session_cookie_if_present,
    set_auth_cookies,
    verify_password,
)
from app.db.models import User
from app.db.session import get_db
from app.schemas.auth import (
    AuthResponse,
    AuthStatusResponse,
    BootstrapRequest,
    LoginRequest,
    UserProfileResponse,
    UserProfileUpdateRequest,
)
from app.services.audit import record_audit_event

router = APIRouter(prefix="/auth", tags=["auth"])


def _to_profile_response(user: User) -> UserProfileResponse:
    return UserProfileResponse(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        status=user.status,
        identity_principles=list(user.identity_principles_json or []),
        preferences=dict(user.preferences_json or {}),
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


def _get_rate_limiter(settings: Settings) -> DatabaseLoginRateLimiter:
    return DatabaseLoginRateLimiter(
        max_attempts=settings.login_rate_limit_max_attempts,
        window_seconds=settings.login_rate_limit_window_seconds,
    )


@router.get("/status", response_model=AuthStatusResponse, summary="Check initialization status")
def auth_status(
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AuthStatusResponse:
    """Return whether the single-user owner account has been bootstrapped."""
    user_count = db.scalar(select(func.count(User.id))) or 0
    return AuthStatusResponse(
        initialized=user_count > 0,
        bootstrap_enabled=settings.bootstrap_enabled and user_count == 0,
    )


@router.post(
    "/bootstrap",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Controlled first-run owner account setup",
)
def bootstrap_owner(
    payload: BootstrapRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AuthResponse:
    """Create the initial single-user owner account when no user exists."""
    if not settings.bootstrap_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account bootstrap is disabled.",
        )

    if settings.bootstrap_secret is not None:
        expected = settings.bootstrap_secret.get_secret_value()
        provided = payload.bootstrap_secret or ""
        if not hmac.compare_digest(provided, expected):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid bootstrap authorization.",
            )

    existing_count = db.scalar(select(func.count(User.id))) or 0
    if existing_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Account has already been initialized.",
        )

    user = User(
        email=payload.email,
        display_name=payload.display_name,
        password_hash=hash_password(payload.password),
        role="owner",
        status="active",
        identity_principles_json=[
            "Prefer meaningful completion over activity volume.",
            "Verify outcomes before reporting completion.",
            "Protect privacy and preserve human authority.",
        ],
        preferences_json={"theme": "dark"},
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Account has already been initialized.",
        ) from exc

    _, raw_session_token, raw_csrf_token = create_user_session(
        db=db, user=user, settings=settings, request=request
    )
    record_audit_event(
        db,
        actor_id=user.id,
        event_type="auth.bootstrap",
        entity_type="user",
        entity_id=user.id,
        metadata={"role": user.role},
    )
    set_auth_cookies(response, settings, raw_session_token, raw_csrf_token)

    return AuthResponse(user=_to_profile_response(user), csrf_token=raw_csrf_token)


@router.post("/login", response_model=AuthResponse, summary="Authenticate with email and password")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AuthResponse:
    """Verify credentials with Argon2id and issue a server-side session cookie."""
    client_ip = request.client.host if request.client else "unknown"
    limiter = _get_rate_limiter(settings)
    limiter.check_allowed(db, client_ip)

    user = db.scalar(select(User).where(User.email == payload.email))
    if user is None or user.status != "active" or not verify_password(
        user.password_hash, payload.password
    ):
        record_audit_event(
            db,
            actor_id=user.id if user else None,
            event_type="auth.login_failed",
            entity_type="login_attempt",
            entity_id=client_ip,
            metadata={"reason": "invalid_credentials"},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials.",
        )

    revoke_session_cookie_if_present(request, db, settings)
    _, raw_session_token, raw_csrf_token = create_user_session(
        db=db, user=user, settings=settings, request=request
    )
    record_audit_event(
        db,
        actor_id=user.id,
        event_type="auth.login",
        entity_type="login_attempt",
        entity_id=client_ip,
        metadata={"method": "password"},
    )
    set_auth_cookies(response, settings, raw_session_token, raw_csrf_token)

    return AuthResponse(user=_to_profile_response(user), csrf_token=raw_csrf_token)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Invalidate current session",
)
def logout(
    response: Response,
    context: Annotated[AuthenticatedContext, Depends(get_auth_context)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    """Revoke the active server-side session and clear auth cookies."""
    context.session.revoked_at = datetime.now(UTC)
    record_audit_event(
        db,
        actor_id=context.user.id,
        event_type="auth.logout",
        entity_type="user_session",
        entity_id=context.session.id,
    )
    clear_auth_cookies(response, settings)


@router.get("/me", response_model=UserProfileResponse, summary="Get current user profile")
def get_me(user: Annotated[User, Depends(get_current_user)]) -> UserProfileResponse:
    """Return the authenticated user's profile and identity principles."""
    return _to_profile_response(user)


@router.patch("/me", response_model=UserProfileResponse, summary="Update profile and identity")
def update_me(
    payload: UserProfileUpdateRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> UserProfileResponse:
    """Update display name, explicit operating principles, or user preferences."""
    changed_fields: list[str] = []
    if payload.display_name is not None:
        user.display_name = payload.display_name.strip()
        changed_fields.append("display_name")
    if payload.identity_principles is not None:
        user.identity_principles_json = [
            item.strip() for item in payload.identity_principles if item.strip()
        ]
        changed_fields.append("identity_principles")
    if payload.preferences is not None:
        user.preferences_json = dict(payload.preferences)
        changed_fields.append("preferences")

    if changed_fields:
        db.flush()
        record_audit_event(
            db,
            actor_id=user.id,
            event_type="user.profile_updated",
            entity_type="user",
            entity_id=user.id,
            metadata={"changed_fields": changed_fields},
        )

    return _to_profile_response(user)

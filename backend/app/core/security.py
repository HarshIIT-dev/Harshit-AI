"""Password hashing, session tokens, CSRF verification, and login rate limiting."""

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Protocol

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import AuditEvent, User, UserSession
from app.db.session import get_db

_password_hasher = PasswordHasher()

CSRF_HEADER_NAME = "X-CSRF-Token"
SAFE_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    try:
        return _password_hasher.verify(password_hash, password)
    except VerifyMismatchError:
        return False
    except Exception:
        return False


def generate_opaque_token() -> str:
    """Generate a cryptographically secure URL-safe token."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Compute SHA-256 hex digest of an opaque session or CSRF token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def ensure_utc(dt: datetime) -> datetime:
    """Normalize naive datetimes (e.g. from SQLite) to UTC-aware datetimes."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class DatabaseLoginRateLimiter:
    """PostgreSQL/DB-backed sliding-window rate limiter for failed login attempts.

    Survives process restarts and works across multiple backend workers without Redis.
    """

    def __init__(self, max_attempts: int = 5, window_seconds: int = 60) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds

    def check_allowed(self, db: Session, key: str) -> None:
        """Raise HTTP 429 if recent failed attempts for key meet or exceed max_attempts."""
        now = datetime.now(UTC)
        window_start = now - timedelta(seconds=self.window_seconds)

        last_success = db.scalar(
            select(func.max(AuditEvent.created_at)).where(
                AuditEvent.event_type == "auth.login",
                AuditEvent.entity_type == "login_attempt",
                AuditEvent.entity_id == key,
                AuditEvent.created_at >= window_start,
            )
        )
        effective_start = window_start
        if last_success is not None:
            last_success_utc = ensure_utc(last_success)
            if last_success_utc > effective_start:
                effective_start = last_success_utc

        failed_count = (
            db.scalar(
                select(func.count(AuditEvent.id)).where(
                    AuditEvent.event_type == "auth.login_failed",
                    AuditEvent.entity_type == "login_attempt",
                    AuditEvent.entity_id == key,
                    AuditEvent.created_at >= effective_start,
                )
            )
            or 0
        )
        if failed_count >= self.max_attempts:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many authentication attempts. Please try again later.",
            )


def revoke_session_cookie_if_present(
    request: Request,
    db: Session,
    settings: Settings,
) -> None:
    """Revoke any existing session referenced by the incoming cookie (session rotation)."""
    raw_token = request.cookies.get(settings.session_cookie_name)
    if not raw_token:
        return
    token_hash = hash_token(raw_token)
    existing = db.scalar(
        select(UserSession).where(
            UserSession.session_token_hash == token_hash,
            UserSession.revoked_at.is_(None),
        )
    )
    if existing is not None:
        existing.revoked_at = datetime.now(UTC)


@dataclass(frozen=True)
class AuthenticatedContext:
    """Resolved authenticated user and active server-side session."""

    user: User
    session: UserSession


class AuthBackend(Protocol):
    """Abstraction allowing future OAuth/OIDC backends without changing route handlers."""

    def authenticate_request(
        self,
        request: Request,
        db: Session,
        settings: Settings,
    ) -> AuthenticatedContext: ...


class SessionCookieAuthBackend:
    """Cookie-backed server-side PostgreSQL session authentication with CSRF protection."""

    def authenticate_request(
        self,
        request: Request,
        db: Session,
        settings: Settings,
    ) -> AuthenticatedContext:
        raw_token = request.cookies.get(settings.session_cookie_name)
        if not raw_token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
            )

        token_hash = hash_token(raw_token)
        session = db.scalar(
            select(UserSession).where(UserSession.session_token_hash == token_hash)
        )
        now = datetime.now(UTC)

        if (
            session is None
            or session.revoked_at is not None
            or ensure_utc(session.expires_at) <= now
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session is invalid or expired.",
            )

        if request.method.upper() not in SAFE_HTTP_METHODS:
            csrf_header = request.headers.get(CSRF_HEADER_NAME)
            if not csrf_header or not hmac.compare_digest(
                hash_token(csrf_header),
                session.csrf_token_hash,
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="CSRF validation failed.",
                )

        user = db.get(User, session.user_id)
        if user is None or user.status != "active":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
            )

        session.last_seen_at = now
        return AuthenticatedContext(user=user, session=session)


_default_auth_backend: AuthBackend = SessionCookieAuthBackend()


def get_app_settings(request: Request) -> Settings:
    """Resolve Settings from app.state when available, falling back to cached defaults."""
    state_settings = getattr(request.app.state, "settings", None)
    if isinstance(state_settings, Settings):
        return state_settings
    return get_settings()


def create_user_session(
    db: Session,
    user: User,
    settings: Settings,
    request: Request | None = None,
) -> tuple[UserSession, str, str]:
    """Create a persisted UserSession and return (session, raw_session_token, raw_csrf_token)."""
    raw_session_token = generate_opaque_token()
    raw_csrf_token = generate_opaque_token()
    now = datetime.now(UTC)
    expires_at = now + timedelta(hours=settings.session_ttl_hours)

    user_agent = request.headers.get("User-Agent") if request else None
    ip_address = request.client.host if (request and request.client) else None

    session = UserSession(
        user_id=user.id,
        session_token_hash=hash_token(raw_session_token),
        csrf_token_hash=hash_token(raw_csrf_token),
        expires_at=expires_at,
        last_seen_at=now,
        user_agent=user_agent[:512] if user_agent else None,
        ip_address=ip_address[:64] if ip_address else None,
    )
    db.add(session)
    db.flush()
    return session, raw_session_token, raw_csrf_token


def set_auth_cookies(
    response: Response,
    settings: Settings,
    raw_session_token: str,
    raw_csrf_token: str,
) -> None:
    """Set HttpOnly session cookie and readable CSRF cookie on response."""
    max_age = settings.session_ttl_hours * 3600
    secure = settings.effective_cookie_secure

    response.set_cookie(
        key=settings.session_cookie_name,
        value=raw_session_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        max_age=max_age,
        path="/",
    )
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=raw_csrf_token,
        httponly=False,
        secure=secure,
        samesite="lax",
        max_age=max_age,
        path="/",
    )


def clear_auth_cookies(response: Response, settings: Settings) -> None:
    """Clear session and CSRF cookies on logout."""
    response.delete_cookie(key=settings.session_cookie_name, path="/")
    response.delete_cookie(key=settings.csrf_cookie_name, path="/")


def get_auth_context(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AuthenticatedContext:
    """FastAPI dependency returning the authenticated user and session."""
    return _default_auth_backend.authenticate_request(request=request, db=db, settings=settings)


def get_current_user(
    context: Annotated[AuthenticatedContext, Depends(get_auth_context)],
) -> User:
    """FastAPI dependency returning the current authenticated User."""
    return context.user

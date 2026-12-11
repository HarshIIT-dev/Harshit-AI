"""Automated tests for authentication, sessions, CSRF, and rate limiting."""

from datetime import UTC, datetime, timedelta

from app.core.config import Settings
from app.db.models import UserSession
from fastapi.testclient import TestClient
from sqlalchemy import select


def test_bootstrap_and_duplicate_rejection(client: TestClient) -> None:
    """First-run bootstrap succeeds once and rejects any second user creation."""
    status_before = client.get("/api/v1/auth/status")
    assert status_before.status_code == 200
    assert status_before.json() == {"initialized": False, "bootstrap_enabled": True}

    first = client.post(
        "/api/v1/auth/bootstrap",
        json={
            "email": "owner@example.com",
            "display_name": "Owner",
            "password": "very-secure-password-123",
        },
    )
    assert first.status_code == 201
    assert "paios_session" in first.cookies
    assert "paios_csrf" in first.cookies

    status_after = client.get("/api/v1/auth/status")
    assert status_after.json() == {"initialized": True, "bootstrap_enabled": False}

    duplicate = client.post(
        "/api/v1/auth/bootstrap",
        json={
            "email": "second@example.com",
            "display_name": "Second",
            "password": "another-secure-password-123",
        },
    )
    assert duplicate.status_code == 409


def test_login_logout_and_invalid_credentials(
    client: TestClient, auth_client: tuple[TestClient, str]
) -> None:
    """Login, logout invalidation, and generic failure messages work properly."""
    c, csrf = auth_client
    logout_resp = c.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})
    assert logout_resp.status_code == 204

    me_after_logout = c.get("/api/v1/auth/me")
    assert me_after_logout.status_code == 401

    bad_pw = c.post(
        "/api/v1/auth/login",
        json={"email": "owner@example.com", "password": "wrong-password"},
    )
    assert bad_pw.status_code == 401
    assert bad_pw.json()["detail"] == "Invalid credentials."

    bad_email = c.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "wrong-password"},
    )
    assert bad_email.status_code == 401
    assert bad_email.json()["detail"] == "Invalid credentials."

    good = c.post(
        "/api/v1/auth/login",
        json={"email": "owner@example.com", "password": "correct-horse-battery-staple"},
    )
    assert good.status_code == 200
    assert c.get("/api/v1/auth/me").status_code == 200


def test_unauthorized_access_blocked(client: TestClient) -> None:
    """Protected endpoints reject unauthenticated requests."""
    for path in (
        "/api/v1/auth/me",
        "/api/v1/goals",
        "/api/v1/projects",
        "/api/v1/tasks",
        "/api/v1/dashboard/summary",
        "/api/v1/activity",
    ):
        resp = client.get(path)
        assert resp.status_code == 401


def test_csrf_protection_enforced(auth_client: tuple[TestClient, str]) -> None:
    """State-changing requests require a valid matching X-CSRF-Token header."""
    c, csrf = auth_client
    missing = c.post("/api/v1/goals", json={"title": "No CSRF"})
    assert missing.status_code == 403

    wrong = c.post(
        "/api/v1/goals",
        json={"title": "Wrong CSRF"},
        headers={"X-CSRF-Token": "invalid-token"},
    )
    assert wrong.status_code == 403

    valid = c.post(
        "/api/v1/goals",
        json={"title": "Valid CSRF"},
        headers={"X-CSRF-Token": csrf},
    )
    assert valid.status_code == 201


def test_session_expiration_rejected(auth_client: tuple[TestClient, str]) -> None:
    """Expired server-side sessions are rejected with 401."""
    c, _ = auth_client
    session_factory = c.app.state.session_factory  # type: ignore[attr-defined]
    with session_factory() as db:
        sess = db.scalar(select(UserSession))
        assert sess is not None
        sess.expires_at = datetime.now(UTC) - timedelta(minutes=5)
        db.commit()

    resp = c.get("/api/v1/auth/me")
    assert resp.status_code == 401


def test_login_rate_limiting(
    auth_client: tuple[TestClient, str], test_settings: Settings
) -> None:
    """Repeated failed logins trigger HTTP 429 rate limiting."""
    c, csrf = auth_client
    c.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})

    for _ in range(test_settings.login_rate_limit_max_attempts):
        resp = c.post(
            "/api/v1/auth/login",
            json={"email": "owner@example.com", "password": "wrong-password"},
        )
        assert resp.status_code == 401

    throttled = c.post(
        "/api/v1/auth/login",
        json={"email": "owner@example.com", "password": "wrong-password"},
    )
    assert throttled.status_code == 429

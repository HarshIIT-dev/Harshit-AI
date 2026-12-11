"""Phase 1.1 security audit tests: bootstrap hardening, IDOR isolation, DB rate limiter, audit."""

from app.core.config import Settings
from app.core.security import hash_password
from app.db.models import AuditEvent, User, UserSession
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, select


def test_bootstrap_disabled_by_default_and_forbidden_in_production() -> None:
    """Bootstrap must default to False and be rejected in production."""
    default_settings = Settings(_env_file=None)
    assert default_settings.bootstrap_enabled is False

    try:
        Settings(_env_file=None, app_env="production", bootstrap_enabled=True)
        raise AssertionError("Expected ValidationError for bootstrap_enabled=True in production")
    except ValidationError:
        pass

    try:
        Settings(_env_file=None, app_env="pilot", bootstrap_enabled=True)
        raise AssertionError("Expected ValidationError for pilot bootstrap without secret")
    except ValidationError:
        pass


def test_bootstrap_endpoint_blocks_when_disabled(test_db_url: str) -> None:
    """POST /api/v1/auth/bootstrap returns 403 when bootstrap_enabled=False."""
    settings = Settings(_env_file=None, app_env="test", database_url=test_db_url)
    assert settings.bootstrap_enabled is False
    app = create_app(settings)
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/auth/bootstrap",
            json={
                "email": "attacker@example.com",
                "display_name": "Attacker",
                "password": "very-secure-password-123",
            },
        )
        assert resp.status_code == 403


def test_cross_user_data_isolation_and_link_checks(test_db_url: str) -> None:
    """User B cannot read, update, delete, or link to User A's goals, projects, or tasks."""
    engine = create_db_engine(test_db_url)
    session_factory = create_session_factory(engine)
    try:
        with session_factory() as db:
            db.add(
                User(
                    email="usera@example.com",
                    display_name="User A",
                    password_hash=hash_password("password-user-a-123"),
                )
            )
            db.add(
                User(
                    email="userb@example.com",
                    display_name="User B",
                    password_hash=hash_password("password-user-b-123"),
                )
            )
            db.commit()
    finally:
        engine.dispose()

    settings = Settings(_env_file=None, app_env="test", database_url=test_db_url)
    app = create_app(settings)

    with TestClient(app) as client_a, TestClient(app) as client_b:
        login_a = client_a.post(
            "/api/v1/auth/login",
            json={"email": "usera@example.com", "password": "password-user-a-123"},
        )
        assert login_a.status_code == 200
        csrf_a = login_a.json()["csrf_token"]
        headers_a = {"X-CSRF-Token": csrf_a}

        goal_a = client_a.post("/api/v1/goals", json={"title": "A Goal"}, headers=headers_a).json()
        proj_a = client_a.post(
            "/api/v1/projects",
            json={"name": "A Project", "goal_id": goal_a["id"]},
            headers=headers_a,
        ).json()
        task_a = client_a.post(
            "/api/v1/tasks",
            json={"title": "A Task", "project_id": proj_a["id"], "goal_id": goal_a["id"]},
            headers=headers_a,
        ).json()

        login_b = client_b.post(
            "/api/v1/auth/login",
            json={"email": "userb@example.com", "password": "password-user-b-123"},
        )
        assert login_b.status_code == 200
        csrf_b = login_b.json()["csrf_token"]
        headers_b = {"X-CSRF-Token": csrf_b}

        # Cross-user GET/PATCH/DELETE must return 404
        assert client_b.get(f"/api/v1/goals/{goal_a['id']}").status_code == 404
        assert (
            client_b.patch(
                f"/api/v1/goals/{goal_a['id']}", json={"title": "Hijacked"}, headers=headers_b
            ).status_code
            == 404
        )
        assert (
            client_b.delete(f"/api/v1/goals/{goal_a['id']}", headers=headers_b).status_code == 404
        )

        assert client_b.get(f"/api/v1/projects/{proj_a['id']}").status_code == 404
        assert (
            client_b.patch(
                f"/api/v1/projects/{proj_a['id']}", json={"name": "Hijacked"}, headers=headers_b
            ).status_code
            == 404
        )
        assert (
            client_b.delete(f"/api/v1/projects/{proj_a['id']}", headers=headers_b).status_code
            == 404
        )

        assert client_b.get(f"/api/v1/tasks/{task_a['id']}").status_code == 404
        assert (
            client_b.patch(
                f"/api/v1/tasks/{task_a['id']}", json={"title": "Hijacked"}, headers=headers_b
            ).status_code
            == 404
        )
        assert (
            client_b.delete(f"/api/v1/tasks/{task_a['id']}", headers=headers_b).status_code == 404
        )

        # Cross-user foreign-key linking must be rejected with 404
        assert (
            client_b.post(
                "/api/v1/projects",
                json={"name": "B Proj", "goal_id": goal_a["id"]},
                headers=headers_b,
            ).status_code
            == 404
        )
        assert (
            client_b.post(
                "/api/v1/tasks",
                json={"title": "B Task", "project_id": proj_a["id"]},
                headers=headers_b,
            ).status_code
            == 404
        )
        assert (
            client_b.post(
                "/api/v1/tasks",
                json={"title": "B Task", "goal_id": goal_a["id"]},
                headers=headers_b,
            ).status_code
            == 404
        )


def test_db_backed_rate_limiter_persists_across_app_restart(test_db_url: str) -> None:
    """Failed login audit events persist and rate limit survives backend restart."""
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=test_db_url,
        bootstrap_enabled=True,
        login_rate_limit_max_attempts=2,
        login_rate_limit_window_seconds=60,
    )
    app1 = create_app(settings)
    with TestClient(app1) as c1:
        r = c1.post(
            "/api/v1/auth/bootstrap",
            json={
                "email": "owner@example.com",
                "display_name": "Owner",
                "password": "very-secure-password-123",
            },
        )
        assert r.status_code == 201
        csrf = r.json()["csrf_token"]
        c1.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})

        for _ in range(2):
            bad = c1.post(
                "/api/v1/auth/login",
                json={"email": "owner@example.com", "password": "wrong"},
            )
            assert bad.status_code == 401

    # Simulate process restart with a brand new FastAPI app instance
    app2 = create_app(settings)
    with TestClient(app2) as c2:
        throttled = c2.post(
            "/api/v1/auth/login",
            json={"email": "owner@example.com", "password": "very-secure-password-123"},
        )
        assert throttled.status_code == 429

        session_factory = app2.state.session_factory
        with session_factory() as db:
            failed_count = db.scalar(
                select(func.count(AuditEvent.id)).where(
                    AuditEvent.event_type == "auth.login_failed"
                )
            )
            assert failed_count == 2


def test_login_rotates_existing_session_and_revokes_previous(
    auth_client: tuple[TestClient, str],
) -> None:
    """Logging in with an active session cookie revokes the old session."""
    c, _ = auth_client
    session_factory = c.app.state.session_factory  # type: ignore[attr-defined]

    with session_factory() as db:
        first_session = db.scalar(select(UserSession))
        assert first_session is not None
        first_id = first_session.id

    login2 = c.post(
        "/api/v1/auth/login",
        json={"email": "owner@example.com", "password": "correct-horse-battery-staple"},
    )
    assert login2.status_code == 200

    with session_factory() as db:
        old = db.get(UserSession, first_id)
        assert old is not None
        assert old.revoked_at is not None

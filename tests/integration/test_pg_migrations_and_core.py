"""PostgreSQL 16 migration, auth/session, CRUD, constraint, and EXPLAIN tests."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.core.config import Settings
from app.core.security import hash_password
from app.db.models import Goal, Task, User, UserSession
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from conftest import run_pg_alembic

pytestmark = pytest.mark.postgres


def test_pg_fresh_migration_downgrade_and_reupgrade(pg_clean_db: str) -> None:
    """Verify full Alembic downgrade to base and upgrade to head on PostgreSQL 16."""
    run_pg_alembic(pg_clean_db, "base", downgrade=True)
    run_pg_alembic(pg_clean_db, "head", downgrade=False)

    engine = create_db_engine(pg_clean_db)
    try:
        with engine.connect() as conn:
            rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            assert rev == "0010_phase6b1_audit_remediation"
            tables = {
                row[0]
                for row in conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'public'"
                    )
                )
            }
            assert {
                "users",
                "user_sessions",
                "goals",
                "projects",
                "tasks",
                "audit_events",
                "workflows",
                "workflow_events",
                "agent_runs",
                "plans",
                "plan_steps",
                "execution_records",
                "verification_records",
                "approval_requests",
                "identity_profiles",
                "goal_milestones",
                "project_contexts",
                "project_decisions",
                "memory_items",
                "memory_revisions",
                "memory_relationships",
                "memory_access_logs",
                "memory_feedback",
                "alembic_version",
            }.issubset(tables)
    finally:
        engine.dispose()


def test_pg_auth_sessions_csrf_and_restart_persistence(
    pg_clean_db: str, pg_settings: Settings
) -> None:
    """Verify Argon2id auth, session revocation/expiry, CSRF, and restart persistence on PG."""
    app1 = create_app(pg_settings)
    with TestClient(app1) as c1:
        boot = c1.post(
            "/api/v1/auth/bootstrap",
            json={
                "email": "pg_owner@example.com",
                "display_name": "PG Owner",
                "password": "very-secure-password-123",
            },
        )
        assert boot.status_code == 201
        csrf = boot.json()["csrf_token"]

        # CSRF required on mutation
        assert c1.post("/api/v1/goals", json={"title": "No CSRF"}).status_code == 403
        g = c1.post(
            "/api/v1/goals",
            json={"title": "PG Goal"},
            headers={"X-CSRF-Token": csrf},
        )
        assert g.status_code == 201

        # Logout revokes session
        assert c1.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 204
        assert c1.get("/api/v1/auth/me").status_code == 401

    # Restart app and verify data + login
    app2 = create_app(pg_settings)
    with TestClient(app2) as c2:
        login = c2.post(
            "/api/v1/auth/login",
            json={"email": "pg_owner@example.com", "password": "very-secure-password-123"},
        )
        assert login.status_code == 200
        goals = c2.get("/api/v1/goals").json()
        assert goals["total"] == 1
        assert goals["items"][0]["title"] == "PG Goal"

        # Session expiration enforced
        sf = app2.state.session_factory
        with sf() as db:
            sess = db.scalar(
                select(UserSession).where(UserSession.revoked_at.is_(None))
            )
            assert sess is not None
            sess.expires_at = datetime.now(UTC) - timedelta(minutes=1)
            db.commit()

        assert c2.get("/api/v1/auth/me").status_code == 401


def test_pg_crud_constraints_fk_and_explain_plans(
    pg_clean_db: str, pg_client: TestClient
) -> None:
    """Verify PostgreSQL CRUD, FK/Check constraints, rollback, and EXPLAIN query plans."""
    boot = pg_client.post(
        "/api/v1/auth/bootstrap",
        json={
            "email": "crud_pg@example.com",
            "display_name": "CRUD PG",
            "password": "very-secure-password-123",
        },
    ).json()
    headers = {"X-CSRF-Token": boot["csrf_token"]}
    user_id = uuid.UUID(boot["user"]["id"])

    goal = pg_client.post(
        "/api/v1/goals", json={"title": "Goal 1", "progress": 25}, headers=headers
    ).json()
    proj = pg_client.post(
        "/api/v1/projects",
        json={"name": "Proj 1", "goal_id": goal["id"]},
        headers=headers,
    ).json()
    task = pg_client.post(
        "/api/v1/tasks",
        json={"title": "Task 1", "project_id": proj["id"], "goal_id": goal["id"]},
        headers=headers,
    ).json()
    assert pg_client.patch(
        f"/api/v1/tasks/{task['id']}", json={"status": "completed"}, headers=headers
    ).json()["completed_at"] is not None

    # Direct DB constraint & rollback verification
    engine = create_db_engine(pg_clean_db)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            # Invalid FK
            db.add(
                Goal(user_id=uuid.uuid4(), title="Orphan Goal", progress=10)
            )
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

            # Check constraint on progress
            db.add(Goal(user_id=user_id, title="Bad Progress", progress=120))
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

            # Session remains usable after rollback
            count = db.execute(
                select(Task).where(Task.user_id == user_id)
            ).scalars().all()
            assert len(count) == 1

            # EXPLAIN representative queries
            plan_rows = db.execute(
                text(
                    "EXPLAIN SELECT id FROM tasks WHERE user_id = :uid AND status = 'completed'"
                ),
                {"uid": user_id},
            ).fetchall()
            assert len(plan_rows) > 0

            # Cross-user isolation
            other = User(
                email="other_pg@example.com",
                display_name="Other",
                password_hash=hash_password("very-secure-password-123"),
            )
            db.add(other)
            db.commit()

        # Verify Project/Goal deletion behavior
        assert pg_client.delete(f"/api/v1/tasks/{task['id']}", headers=headers).status_code == 204
        assert (
            pg_client.delete(f"/api/v1/projects/{proj['id']}", headers=headers).status_code
            == 204
        )
        assert pg_client.delete(f"/api/v1/goals/{goal['id']}", headers=headers).status_code == 204
    finally:
        engine.dispose()

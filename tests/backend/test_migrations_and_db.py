"""Automated tests for Alembic migrations, constraints, relationships, and persistence."""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.core.config import Settings
from app.core.security import hash_password
from app.db.models import Goal, Project, Task, User
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError


def test_alembic_upgrade_downgrade_and_reupgrade(tmp_path: Path) -> None:
    """Fresh database migrates up, downgrades cleanly, and re-upgrades."""
    db_path = tmp_path / "migration_check.db"
    db_url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    backend_dir = Path(__file__).resolve().parents[2] / "backend"
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")


def test_relationships_and_constraints_enforced(test_db_url: str) -> None:
    """Verify foreign keys, check constraints, and ORM relationships."""
    engine = create_db_engine(test_db_url)
    session_factory = create_session_factory(engine)
    try:
        with session_factory() as db:
            user = User(
                email="dbtest@example.com",
                display_name="DB Tester",
                password_hash=hash_password("very-secure-password-123"),
            )
            db.add(user)
            db.flush()

            goal = Goal(user_id=user.id, title="Ship Phase 1", progress=50)
            db.add(goal)
            db.flush()

            project = Project(user_id=user.id, goal_id=goal.id, name="Backend API")
            db.add(project)
            db.flush()

            task = Task(
                user_id=user.id,
                project_id=project.id,
                goal_id=goal.id,
                title="Write migration tests",
            )
            db.add(task)
            db.commit()

            db.refresh(project)
            assert project.goal is not None
            assert project.goal.id == goal.id
            assert len(project.tasks) == 1

        # CheckConstraint: progress > 100 must fail
        with session_factory() as db:
            bad_goal = Goal(user_id=user.id, title="Invalid Progress", progress=150)
            db.add(bad_goal)
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
    finally:
        engine.dispose()


def test_data_persists_across_app_restart(tmp_path: Path) -> None:
    """Data created in one app instance survives engine disposal and app restart."""
    db_path = tmp_path / "restart.db"
    db_url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    backend_dir = Path(__file__).resolve().parents[2] / "backend"
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=db_url,
        bootstrap_enabled=True,
    )
    app1 = create_app(settings)
    with TestClient(app1) as c1:
        r = c1.post(
            "/api/v1/auth/bootstrap",
            json={
                "email": "persist@example.com",
                "display_name": "Persist User",
                "password": "very-secure-password-123",
            },
        )
        assert r.status_code == 201
        csrf = r.json()["csrf_token"]
        g = c1.post(
            "/api/v1/goals",
            json={"title": "Survive Restart"},
            headers={"X-CSRF-Token": csrf},
        )
        assert g.status_code == 201

    app2 = create_app(settings)
    with TestClient(app2) as c2:
        login_resp = c2.post(
            "/api/v1/auth/login",
            json={
                "email": "persist@example.com",
                "password": "very-secure-password-123",
            },
        )
        assert login_resp.status_code == 200
        goals_resp = c2.get("/api/v1/goals")
        assert goals_resp.status_code == 200
        assert goals_resp.json()["total"] == 1
        assert goals_resp.json()["items"][0]["title"] == "Survive Restart"

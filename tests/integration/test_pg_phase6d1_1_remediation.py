"""PostgreSQL 16 integration tests for Phase 6D.1.1 remediation (0012, triggers, priority)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.core.security import hash_password
from app.db.models import (
    Goal,
    GoalMilestone,
    PlanningCapacitySettings,
    Project,
    Task,
    TaskGoalLink,
    User,
)
from app.db.session import create_db_engine, create_session_factory
from app.services.planning_context import build_planning_context
from app.services.planning_scheduler import schedule_plan
from sqlalchemy import inspect, text, update
from sqlalchemy.exc import IntegrityError


@pytest.mark.postgres
def test_pg_phase6d11_migration_0012_upgrade_downgrade_reupgrade(pg_clean_db: str) -> None:
    """Verify migration 0012 upgrade, downgrade to 0011, and re-upgrade on PG 16."""
    backend_dir = Path(__file__).resolve().parents[2] / "backend"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_clean_db)

    engine = create_db_engine(pg_clean_db)
    cols_up = {c["name"] for c in inspect(engine).get_columns("tasks")}
    assert "task_role" in cols_up

    command.downgrade(cfg, "0011_phase6d_planning")
    cols_down = {c["name"] for c in inspect(engine).get_columns("tasks")}
    assert "task_role" not in cols_down

    command.upgrade(cfg, "head")
    cols_reup = {c["name"] for c in inspect(engine).get_columns("tasks")}
    assert "task_role" in cols_reup


@pytest.mark.postgres
def test_pg_phase6d11_db_enforces_milestone_goal_integrity_all_paths(pg_clean_db: str) -> None:
    """Verify PG 16 trigger rejects cross-goal milestones across ORM, bulk update, and raw SQL."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    db = factory()
    try:
        u = User(
            email="pg6d11@example.com",
            display_name="PG 6D1.1",
            password_hash=hash_password("Pg6d11!1234"),
            role="owner",
            status="active",
        )
        db.add(u)
        db.flush()

        g1 = Goal(user_id=u.id, title="Goal 1", category="career", priority="critical")
        g2 = Goal(user_id=u.id, title="Goal 2", category="projects", priority="low")
        db.add_all([g1, g2])
        db.flush()

        p2 = Project(user_id=u.id, goal_id=g2.id, name="Proj 2")
        m1 = GoalMilestone(user_id=u.id, goal_id=g1.id, title="G1 MS")
        m2 = GoalMilestone(user_id=u.id, goal_id=g2.id, title="G2 MS")
        db.add_all([p2, m1, m2])
        db.flush()

        # Valid primary-goal milestone
        t_valid = Task(
            user_id=u.id,
            goal_id=g1.id,
            milestone_id=m1.id,
            title="Valid Primary",
            estimated_effort_hours=2.0,
        )
        db.add(t_valid)
        db.commit()

        # 1. ORM insert with cross-goal milestone rejected at commit
        db.add(Task(user_id=u.id, goal_id=g1.id, milestone_id=m2.id, title="Bad ORM"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # 2. SQLAlchemy bulk update to cross-goal milestone rejected at commit
        with pytest.raises(IntegrityError):
            db.execute(update(Task).where(Task.id == t_valid.id).values(milestone_id=m2.id))
            db.commit()
        db.rollback()

        # 3. Raw SQL update to cross-goal milestone rejected at commit
        with pytest.raises(IntegrityError):
            db.execute(
                text("UPDATE tasks SET milestone_id = :mid WHERE id = :tid"),
                {"mid": m2.id, "tid": t_valid.id},
            )
            db.commit()
        db.rollback()

        # 4. Secondary task_goal_link allows linking m2; deleting it is blocked while m2 is set
        t_sec = Task(user_id=u.id, goal_id=g1.id, title="Secondary Link Task")
        db.add(t_sec)
        db.flush()
        lnk = TaskGoalLink(user_id=u.id, task_id=t_sec.id, goal_id=g2.id)
        db.add(lnk)
        db.flush()
        t_sec.milestone_id = m2.id
        db.commit()

        with pytest.raises(IntegrityError):
            db.execute(text("DELETE FROM task_goal_links WHERE id = :lid"), {"lid": lnk.id})
            db.commit()
        db.rollback()

        # 5. Priority inversion regression on PG 16
        now = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
        today = now.date()
        db.add(
            PlanningCapacitySettings(
                user_id=u.id,
                weekday_capacity_hours=10.0,
                buffer_ratio=0.0,
                max_domain_share_ratio=0.60,
            )
        )
        t_c1 = Task(
            user_id=u.id,
            goal_id=g1.id,
            title="PG Crit 1",
            priority="critical",
            due_date=now,
            is_hard_deadline=True,
            estimated_effort_hours=4.0,
        )
        t_c2 = Task(
            user_id=u.id,
            goal_id=g1.id,
            title="PG Crit 2",
            priority="critical",
            due_date=now,
            is_hard_deadline=True,
            estimated_effort_hours=4.0,
        )
        t_p_lo = Task(
            user_id=u.id,
            goal_id=g2.id,
            title="PG Low Optional",
            priority="low",
            estimated_effort_hours=5.0,
        )
        db.add_all([t_c1, t_c2, t_p_lo])
        db.commit()

        ctx = build_planning_context(
            db, user=u, horizon="cross_domain", start_date=today, end_date=today, reference_now=now
        )
        plan = schedule_plan(ctx)
        by_id = {i.task_id: i for i in plan.items}
        assert by_id[t_c1.id].scheduled_date == today
        assert by_id[t_c2.id].scheduled_date == today
        assert by_id[t_p_lo.id].bucket == "deferred"
    finally:
        db.close()

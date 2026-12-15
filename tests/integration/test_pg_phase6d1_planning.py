"""PostgreSQL 16 integration tests for Phase 6D.1 migration, constraints, and context."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.core.security import hash_password
from app.db.models import (
    Goal,
    GoalMilestone,
    PlanningCapacitySettings,
    Task,
    TaskGoalLink,
    User,
)
from app.db.session import create_db_engine, create_session_factory
from app.services.planning_context import (
    PlanningValidationError,
    build_planning_context,
    validate_task_associations,
)
from app.services.planning_scheduler import schedule_plan
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError


@pytest.mark.postgres
def test_pg_phase6d1_migration_upgrade_downgrade_and_reupgrade(pg_clean_db: str) -> None:
    """Verify migration 0011 upgrade, downgrade to 0010, and re-upgrade on PG 16."""
    backend_dir = Path(__file__).resolve().parents[2] / "backend"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_clean_db)

    engine = create_db_engine(pg_clean_db)
    insp = inspect(engine)
    assert "task_goal_links" in insp.get_table_names()
    assert "planning_capacity_settings" in insp.get_table_names()
    assert "planning_plans" in insp.get_table_names()
    assert "planning_plan_items" in insp.get_table_names()

    command.downgrade(cfg, "0010_phase6b1_audit_remediation")
    insp_down = inspect(engine)
    assert "task_goal_links" not in insp_down.get_table_names()
    assert "planning_plans" not in insp_down.get_table_names()

    command.upgrade(cfg, "head")
    insp_up = inspect(engine)
    assert "task_goal_links" in insp_up.get_table_names()
    assert "planning_plan_items" in insp_up.get_table_names()


@pytest.mark.postgres
def test_pg_phase6d1_composite_ownership_multi_goal_and_isolation(pg_clean_db: str) -> None:
    """Verify PG 16 composite owner FKs, effort bounds, multi-goal links, and read-only context."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    db = factory()
    try:
        alice = User(
            email="pg6d1-alice@example.com",
            display_name="Alice 6D1",
            password_hash=hash_password("Pg6d1Pass!123"),
            role="owner",
            status="active",
        )
        bob = User(
            email="pg6d1-bob@example.com",
            display_name="Bob 6D1",
            password_hash=hash_password("Pg6d1Pass!123"),
            role="owner",
            status="active",
        )
        db.add_all([alice, bob])
        db.flush()

        g_alice_1 = Goal(user_id=alice.id, title="Alice Career", category="career", priority="high")
        g_alice_2 = Goal(
            user_id=alice.id, title="Alice Learning", category="learning", priority="medium"
        )
        g_bob = Goal(user_id=bob.id, title="Bob Secret Goal", category="career", priority="high")
        db.add_all([g_alice_1, g_alice_2, g_bob])
        db.flush()

        m_bob = GoalMilestone(user_id=bob.id, goal_id=g_bob.id, title="Bob Milestone")
        db.add(m_bob)
        db.flush()

        t_alice = Task(
            user_id=alice.id,
            goal_id=g_alice_1.id,
            title="Alice Multi-Goal Task",
            priority="high",
            estimated_effort_hours=2.0,
        )
        db.add(t_alice)
        db.flush()

        # Multi-goal link for same owner succeeds
        db.add(TaskGoalLink(user_id=alice.id, task_id=t_alice.id, goal_id=g_alice_2.id))
        db.commit()

        # Duplicate task-goal link rejected by uq_task_goal_links_pair
        db.add(TaskGoalLink(user_id=alice.id, task_id=t_alice.id, goal_id=g_alice_2.id))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

        # Cross-user task_goal_link rejected by composite FK
        db.add(TaskGoalLink(user_id=alice.id, task_id=t_alice.id, goal_id=g_bob.id))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

        # Cross-user Task.milestone_id rejected by composite FK fk_tasks_milestone_user
        with pytest.raises(IntegrityError):
            db.execute(
                text("UPDATE tasks SET milestone_id = :mid WHERE id = :tid"),
                {"mid": m_bob.id, "tid": t_alice.id},
            )
            db.flush()
        db.rollback()

        # Negative effort rejected by check constraint task_effort_positive_bounded
        with pytest.raises(IntegrityError):
            db.execute(
                text("UPDATE tasks SET estimated_effort_hours = -2.0 WHERE id = :tid"),
                {"tid": t_alice.id},
            )
            db.flush()
        db.rollback()

        # Service-level validation rejects cross-user goal/milestone
        with pytest.raises(PlanningValidationError):
            validate_task_associations(
                db, user_id=alice.id, goal_id=g_bob.id, project_id=None, milestone_id=None
            )

        # Read-only planning context & isolation check
        db.add(
            PlanningCapacitySettings(
                user_id=alice.id, weekday_capacity_hours=6.0, buffer_ratio=0.10
            )
        )
        db.commit()

        now = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
        today = date(2026, 12, 15)
        alice_ctx = build_planning_context(
            db, user=alice, horizon="daily", start_date=today, end_date=today, reference_now=now
        )
        bob_ctx = build_planning_context(
            db, user=bob, horizon="daily", start_date=today, end_date=today, reference_now=now
        )
        assert len(alice_ctx.tasks) == 1
        assert set(alice_ctx.tasks[0].linked_goal_ids) == {g_alice_1.id, g_alice_2.id}
        assert len(bob_ctx.tasks) == 0

        alice_plan = schedule_plan(alice_ctx)
        assert alice_plan.items[0].scheduled_date == today
        assert alice_plan.capacity_summary.total_scheduled_hours == 2.0
    finally:
        db.close()

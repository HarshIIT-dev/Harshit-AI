"""Deterministic unit tests for Phase 6D.1 Planning Foundation & Scheduling."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta

import pytest
from app.core.security import hash_password
from app.db.base import Base
from app.db.models import (
    Goal,
    GoalMilestone,
    GoalMilestoneDependency,
    PlanningCapacitySettings,
    Task,
    TaskGoalLink,
    User,
)
from app.db.session import create_db_engine, create_session_factory
from app.schemas.planning import CapacitySettingsInput, validate_effort_hours
from app.services.planning_context import (
    PlanningValidationError,
    build_planning_context,
    validate_task_associations,
)
from app.services.planning_scheduler import schedule_plan
from pydantic import ValidationError
from sqlalchemy.orm import Session


def _setup_sqlite_db() -> Session:
    engine = create_db_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    return factory()


def _create_user(db: Session, email: str = "plan6d1@example.com") -> User:
    u = User(
        email=email,
        display_name="Planner User",
        password_hash=hash_password("PlanPass!1234"),
        role="owner",
        status="active",
    )
    db.add(u)
    db.flush()
    return u


def test_phase6d1_effort_and_capacity_validation() -> None:
    """Reject 0, negative, NaN, inf, >500 effort estimates and invalid capacity bounds."""
    assert validate_effort_hours(None) is None
    assert validate_effort_hours(2.5) == 2.5

    for bad in (0.0, -1.0, 500.1, math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError):
            validate_effort_hours(bad)

    with pytest.raises(ValidationError):
        CapacitySettingsInput(weekday_capacity_hours=20.0)
    with pytest.raises(ValidationError):
        CapacitySettingsInput(buffer_ratio=0.75)
    with pytest.raises(ValidationError):
        CapacitySettingsInput(max_domain_share_ratio=0.10)
    with pytest.raises(ValidationError):
        CapacitySettingsInput(existing_commitments_hours_per_day={"mon": 30.0})


def test_phase6d1_empty_capacity_and_missing_effort_never_invented() -> None:
    """Unconfigured capacity -> capacity_configured=False; NULL effort -> missing_information."""
    db = _setup_sqlite_db()
    try:
        u = _create_user(db)
        g = Goal(user_id=u.id, title="Career Growth", category="career", priority="high")
        db.add(g)
        db.flush()

        t_no_eff = Task(
            user_id=u.id,
            goal_id=g.id,
            title="Unestimated Task",
            priority="high",
            estimated_effort_hours=None,
        )
        t_with_eff = Task(
            user_id=u.id,
            goal_id=g.id,
            title="Estimated Task",
            priority="medium",
            estimated_effort_hours=2.0,
        )
        db.add_all([t_no_eff, t_with_eff])
        db.commit()

        today = date(2026, 12, 15)
        ctx = build_planning_context(
            db, user=u, horizon="daily", start_date=today, end_date=today
        )
        assert ctx.capacity.capacity_configured is False
        codes = {m.code for m in ctx.missing_information}
        assert "CAPACITY_NOT_CONFIGURED" in codes
        assert "MISSING_EFFORT_ESTIMATE" in codes

        plan = schedule_plan(ctx)
        assert plan.capacity_summary.capacity_configured is False
        assert plan.capacity_summary.total_scheduled_hours == 0.0
        assert all(item.scheduled_date is None for item in plan.items)
        assert all(item.bucket == "deferred" for item in plan.items)
    finally:
        db.close()


def test_phase6d1_priority_scoring_urgency_neglect_multi_goal_and_stable_order() -> None:
    """Verify normalized scoring, deadline urgency, goal neglect, multi-goal, and stability."""
    db = _setup_sqlite_db()
    try:
        u = _create_user(db)
        now = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
        today = now.date()

        db.add(
            PlanningCapacitySettings(
                user_id=u.id,
                weekday_capacity_hours=8.0,
                weekend_capacity_hours=4.0,
                buffer_ratio=0.0,
                max_domain_share_ratio=0.60,
            )
        )
        g_crit = Goal(
            user_id=u.id,
            title="Critical Career",
            category="career",
            priority="critical",
            updated_at=now,
        )
        g_neglected = Goal(
            user_id=u.id,
            title="Neglected Learning",
            category="learning",
            priority="high",
            updated_at=now - timedelta(days=20),
        )
        db.add_all([g_crit, g_neglected])
        db.flush()

        t_overdue = Task(
            user_id=u.id,
            goal_id=g_crit.id,
            title="Overdue Interview Prep",
            priority="high",
            due_date=now - timedelta(days=1),
            is_hard_deadline=True,
            estimated_effort_hours=2.0,
        )
        t_multi = Task(
            user_id=u.id,
            goal_id=g_crit.id,
            title="Multi-Goal System Design",
            priority="medium",
            due_date=now + timedelta(days=5),
            estimated_effort_hours=2.0,
        )
        t_low = Task(
            user_id=u.id,
            title="Low Unlinked Chore",
            priority="low",
            estimated_effort_hours=1.0,
        )
        db.add_all([t_overdue, t_multi, t_low])
        db.flush()
        db.add(TaskGoalLink(user_id=u.id, task_id=t_multi.id, goal_id=g_neglected.id))
        db.commit()

        ctx1 = build_planning_context(
            db,
            user=u,
            horizon="daily",
            start_date=today,
            end_date=today,
            reference_now=now,
        )
        ctx2 = build_planning_context(
            db,
            user=u,
            horizon="daily",
            start_date=today,
            end_date=today,
            reference_now=now,
        )
        assert ctx1.source_state_hash == ctx2.source_state_hash

        plan1 = schedule_plan(ctx1)
        plan2 = schedule_plan(ctx2)
        assert [i.task_id for i in plan1.items] == [t_overdue.id, t_multi.id, t_low.id]
        assert plan1.model_dump() == plan2.model_dump()
        assert plan1.items[0].score_breakdown.deadline_urgency == 1.0
        assert plan1.items[1].linked_goal_ids == [g_crit.id, g_neglected.id]
        assert plan1.items[1].score_breakdown.goal_health_and_neglect == 1.0
        assert any(g.goal_id == g_neglected.id for g in plan1.neglected_goals) is False
    finally:
        db.close()


def test_phase6d1_dependency_blocking_downstream_impact_and_parallel_prep() -> None:
    """High-score blocked tasks stay blocked; parallel_prep_allowed tasks stay eligible."""
    db = _setup_sqlite_db()
    try:
        u = _create_user(db)
        now = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
        today = now.date()

        db.add(
            PlanningCapacitySettings(
                user_id=u.id,
                weekday_capacity_hours=8.0,
                buffer_ratio=0.0,
            )
        )
        g = Goal(user_id=u.id, title="Launch MVP", category="projects", priority="critical")
        db.add(g)
        db.flush()

        m_prereq = GoalMilestone(
            user_id=u.id, goal_id=g.id, title="DB Schema", status="in_progress", position=1
        )
        m_dep = GoalMilestone(
            user_id=u.id, goal_id=g.id, title="API Endpoints", status="pending", position=2
        )
        m_blocked = GoalMilestone(
            user_id=u.id, goal_id=g.id, title="Deploy Prod", status="blocked", position=3
        )
        db.add_all([m_prereq, m_dep, m_blocked])
        db.flush()

        db.add(
            GoalMilestoneDependency(
                user_id=u.id,
                goal_id=g.id,
                milestone_id=m_dep.id,
                depends_on_milestone_id=m_prereq.id,
            )
        )

        t_prereq = Task(
            user_id=u.id,
            goal_id=g.id,
            milestone_id=m_prereq.id,
            title="Finish Schema",
            priority="high",
            estimated_effort_hours=2.0,
        )
        t_dep_blocked = Task(
            user_id=u.id,
            goal_id=g.id,
            milestone_id=m_dep.id,
            title="Build API (Strict)",
            priority="critical",
            due_date=now,
            is_hard_deadline=True,
            estimated_effort_hours=2.0,
            parallel_prep_allowed=False,
        )
        t_dep_parallel = Task(
            user_id=u.id,
            goal_id=g.id,
            milestone_id=m_dep.id,
            title="Draft API Spec (Parallel)",
            priority="medium",
            estimated_effort_hours=1.0,
            parallel_prep_allowed=True,
            task_role="preparatory",
        )
        t_ms_blocked = Task(
            user_id=u.id,
            goal_id=g.id,
            milestone_id=m_blocked.id,
            title="Deploy",
            priority="critical",
            estimated_effort_hours=1.0,
        )
        db.add_all([t_prereq, t_dep_blocked, t_dep_parallel, t_ms_blocked])
        db.commit()

        ctx = build_planning_context(
            db, user=u, horizon="daily", start_date=today, end_date=today, reference_now=now
        )
        plan = schedule_plan(ctx)
        by_id = {i.task_id: i for i in plan.items}

        assert by_id[t_prereq.id].score_breakdown.blocking_impact > 0.0
        assert by_id[t_prereq.id].scheduled_date == today
        assert by_id[t_dep_blocked.id].bucket == "blocked"
        assert by_id[t_dep_blocked.id].scheduled_date is None
        assert by_id[t_ms_blocked.id].bucket == "blocked"
        assert by_id[t_dep_parallel.id].bucket != "blocked"
        assert by_id[t_dep_parallel.id].scheduled_date == today
    finally:
        db.close()


def test_phase6d1_overloaded_day_and_cross_domain_soft_balancing() -> None:
    """Overloaded day flags overcommitted=True; weekly 0.60 soft cap never wastes capacity."""
    db = _setup_sqlite_db()
    try:
        u = _create_user(db)
        now = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
        today = now.date()

        db.add(
            PlanningCapacitySettings(
                user_id=u.id,
                weekday_capacity_hours=5.0,
                weekend_capacity_hours=5.0,
                buffer_ratio=0.20,  # net = 4.0h/day
                max_domain_share_ratio=0.60,
                existing_commitments_hours_per_day={},
            )
        )
        g_proj = Goal(user_id=u.id, title="Build App", category="projects", priority="high")
        g_car = Goal(user_id=u.id, title="Job Hunt", category="career", priority="high")
        db.add_all([g_proj, g_car])
        db.flush()

        # Daily overload: two 3.0h must-do tasks vs 4.0h net capacity
        t1 = Task(
            user_id=u.id,
            goal_id=g_proj.id,
            title="Proj Task 1",
            priority="critical",
            due_date=now,
            is_hard_deadline=True,
            estimated_effort_hours=3.0,
        )
        t2 = Task(
            user_id=u.id,
            goal_id=g_proj.id,
            title="Proj Task 2",
            priority="critical",
            due_date=now,
            is_hard_deadline=True,
            estimated_effort_hours=3.0,
        )
        t3 = Task(
            user_id=u.id,
            goal_id=g_car.id,
            title="Career Prep",
            priority="high",
            estimated_effort_hours=1.0,
        )
        db.add_all([t1, t2, t3])
        db.commit()

        daily_ctx = build_planning_context(
            db, user=u, horizon="daily", start_date=today, end_date=today, reference_now=now
        )
        daily_plan = schedule_plan(daily_ctx)
        assert daily_plan.capacity_summary.total_net_available_hours == 4.0
        assert daily_plan.capacity_summary.overcommitted is True
        assert daily_plan.capacity_summary.overcommitment_hours == 2.0
        assert daily_plan.capacity_summary.total_scheduled_hours <= 4.0

        # Weekly cross_domain: projects exceeds 0.60 if needed to fill remaining capacity
        weekly_ctx = build_planning_context(
            db,
            user=u,
            horizon="cross_domain",
            start_date=today,
            end_date=today + timedelta(days=1),  # 8.0h total net
            reference_now=now,
        )
        weekly_plan = schedule_plan(weekly_ctx)
        assert weekly_plan.capacity_summary.total_scheduled_hours == 7.0
        proj_bal = next(b for b in weekly_plan.domain_balance if b.domain == "projects")
        assert proj_bal.share_ratio > 0.60
        assert proj_bal.exceeded_soft_cap_for_utilization is True
    finally:
        db.close()


def test_phase6d1_invalid_cross_goal_milestone_rejected() -> None:
    """Reject cross-goal milestone links in validation and surface in context."""
    db = _setup_sqlite_db()
    try:
        u = _create_user(db)
        g1 = Goal(user_id=u.id, title="Goal 1", category="career")
        g2 = Goal(user_id=u.id, title="Goal 2", category="learning")
        db.add_all([g1, g2])
        db.flush()

        m_g2 = GoalMilestone(user_id=u.id, goal_id=g2.id, title="G2 Milestone")
        db.add(m_g2)
        db.flush()

        with pytest.raises(PlanningValidationError, match="does not belong"):
            validate_task_associations(
                db, user_id=u.id, goal_id=g1.id, project_id=None, milestone_id=m_g2.id
            )

        # Even if persisted directly, PlanningContext flags it and blocks scheduling
        bad_task = Task(
            user_id=u.id,
            goal_id=g1.id,
            milestone_id=m_g2.id,
            title="Bad Milestone Link",
            estimated_effort_hours=1.0,
        )
        db.add(bad_task)
        db.commit()

        today = date(2026, 12, 15)
        ctx = build_planning_context(
            db, user=u, horizon="daily", start_date=today, end_date=today
        )
        assert any(m.code == "INVALID_CROSS_GOAL_MILESTONE" for m in ctx.missing_information)
        plan = schedule_plan(ctx)
        assert plan.items[0].bucket == "blocked"
        assert "INVALID_CROSS_GOAL_MILESTONE" in plan.items[0].blocker_reasons
    finally:
        db.close()

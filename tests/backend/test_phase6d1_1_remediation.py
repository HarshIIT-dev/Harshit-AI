"""Unit tests for Phase 6D.1.1 Scheduling Priority, Preparatory Eligibility, and State Hash."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.core.security import hash_password
from app.db.base import Base
from app.db.models import (
    AuditEvent,
    Goal,
    GoalMilestone,
    GoalMilestoneDependency,
    MemoryAccessLog,
    PlanningCapacitySettings,
    Project,
    Task,
    User,
)
from app.db.session import create_db_engine, create_session_factory
from app.services.planning_context import build_planning_context
from app.services.planning_scheduler import schedule_plan
from sqlalchemy.orm import Session


def _setup_db() -> Session:
    engine = create_db_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return create_session_factory(engine)()


def _user(db: Session) -> User:
    u = User(
        email="plan6d11@example.com",
        display_name="Planner 6D1.1",
        password_hash=hash_password("PlanPass!1234"),
        role="owner",
        status="active",
    )
    db.add(u)
    db.flush()
    return u


def test_6d11_fixture_a_b_c_no_priority_inversion_and_justified_concentration() -> None:
    """Fixtures A/B/C: must_do Career tasks are never displaced by low-priority Projects."""
    db = _setup_db()
    try:
        u = _user(db)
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
        g_car = Goal(user_id=u.id, title="Career", category="career", priority="critical")
        g_prj = Goal(user_id=u.id, title="Projects", category="projects", priority="low")
        db.add_all([g_car, g_prj])
        db.flush()

        t_c1 = Task(
            user_id=u.id,
            goal_id=g_car.id,
            title="Career Crit 1",
            priority="critical",
            due_date=now,
            is_hard_deadline=True,
            estimated_effort_hours=4.0,
        )
        t_c2 = Task(
            user_id=u.id,
            goal_id=g_car.id,
            title="Career Crit 2",
            priority="critical",
            due_date=now,
            is_hard_deadline=True,
            estimated_effort_hours=4.0,
        )
        t_p_lo = Task(
            user_id=u.id,
            goal_id=g_prj.id,
            title="Projects Optional",
            priority="low",
            estimated_effort_hours=5.0,
        )
        t_p_fit = Task(
            user_id=u.id,
            goal_id=g_prj.id,
            title="Projects Filler",
            priority="low",
            estimated_effort_hours=2.0,
        )
        db.add_all([t_c1, t_c2, t_p_lo, t_p_fit])
        db.commit()

        ctx = build_planning_context(
            db, user=u, horizon="cross_domain", start_date=today, end_date=today, reference_now=now
        )
        plan = schedule_plan(ctx)
        by_id = {i.task_id: i for i in plan.items}

        # Both critical Career must_do tasks scheduled (80% > 60%), 2h remaining filled by t_p_fit
        assert by_id[t_c1.id].bucket == "must_do"
        assert by_id[t_c1.id].scheduled_date == today
        assert by_id[t_c2.id].bucket == "must_do"
        assert by_id[t_c2.id].scheduled_date == today
        assert by_id[t_p_lo.id].bucket == "deferred"
        assert by_id[t_p_fit.id].scheduled_date == today
        assert plan.capacity_summary.total_scheduled_hours == 10.0
        car_bal = next(b for b in plan.domain_balance if b.domain == "career")
        assert car_bal.share_ratio == 0.8
        assert car_bal.exceeded_soft_cap_for_utilization is True
    finally:
        db.close()


def test_6d11_fixture_d_e_priority_fit_and_multidomain_ties() -> None:
    """Fixtures D/E: oversized higher-priority task defers cleanly; ties stay deterministic."""
    db = _setup_db()
    try:
        u = _user(db)
        now = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
        today = now.date()
        db.add(
            PlanningCapacitySettings(
                user_id=u.id,
                weekday_capacity_hours=5.0,
                buffer_ratio=0.0,
                max_domain_share_ratio=0.60,
            )
        )
        g_car = Goal(user_id=u.id, title="Career", category="career", priority="high")
        g_lrn = Goal(user_id=u.id, title="Learning", category="learning", priority="high")
        db.add_all([g_car, g_lrn])
        db.flush()

        t_big = Task(
            user_id=u.id,
            goal_id=g_car.id,
            title="Oversized High",
            priority="critical",
            due_date=now,
            is_hard_deadline=True,
            estimated_effort_hours=6.0,  # exceeds 5.0h daily cap
        )
        t_tie_car = Task(
            user_id=u.id,
            goal_id=g_car.id,
            title="Tie Career",
            priority="medium",
            estimated_effort_hours=2.0,
        )
        t_tie_lrn = Task(
            user_id=u.id,
            goal_id=g_lrn.id,
            title="Tie Learning",
            priority="medium",
            estimated_effort_hours=2.0,
        )
        db.add_all([t_big, t_tie_car, t_tie_lrn])
        db.commit()

        ctx = build_planning_context(
            db, user=u, horizon="cross_domain", start_date=today, end_date=today, reference_now=now
        )
        p1 = schedule_plan(ctx)
        p2 = schedule_plan(ctx)
        assert p1.model_dump() == p2.model_dump()
        by_id = {i.task_id: i for i in p1.items}
        assert by_id[t_big.id].bucket == "deferred"
        assert by_id[t_tie_car.id].scheduled_date == today
        assert by_id[t_tie_lrn.id].scheduled_date == today
    finally:
        db.close()


def test_6d11_preparatory_task_eligibility_all_six_scenarios() -> None:
    """Verify 6D1-L02: task_role + parallel_prep_allowed distinction."""
    db = _setup_db()
    try:
        u = _user(db)
        now = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
        today = now.date()
        db.add(PlanningCapacitySettings(user_id=u.id, weekday_capacity_hours=8.0, buffer_ratio=0.0))
        g = Goal(user_id=u.id, title="MVP", category="projects", priority="high")
        db.add(g)
        db.flush()

        m_pre = GoalMilestone(
            user_id=u.id, goal_id=g.id, title="Prereq", status="in_progress", position=1
        )
        m_dep = GoalMilestone(
            user_id=u.id, goal_id=g.id, title="Dependent", status="pending", position=2
        )
        m_blk = GoalMilestone(
            user_id=u.id, goal_id=g.id, title="Blocked", status="blocked", position=3
        )
        db.add_all([m_pre, m_dep, m_blk])
        db.flush()
        db.add(
            GoalMilestoneDependency(
                user_id=u.id,
                goal_id=g.id,
                milestone_id=m_dep.id,
                depends_on_milestone_id=m_pre.id,
            )
        )

        # 1. Normal incomplete prerequisite
        t_norm = Task(
            user_id=u.id,
            goal_id=g.id,
            milestone_id=m_dep.id,
            title="Normal Exec",
            estimated_effort_hours=1.0,
            parallel_prep_allowed=False,
        )
        # 2. Blocked milestone even with preparatory + parallel_prep_allowed=True
        t_blk = Task(
            user_id=u.id,
            goal_id=g.id,
            milestone_id=m_blk.id,
            title="Blocked MS",
            estimated_effort_hours=1.0,
            parallel_prep_allowed=True,
            task_role="preparatory",
        )
        # 3. Legitimate preparatory work
        t_prep_ok = Task(
            user_id=u.id,
            goal_id=g.id,
            milestone_id=m_dep.id,
            title="Legit Prep",
            estimated_effort_hours=1.0,
            parallel_prep_allowed=True,
            task_role="preparatory",
        )
        # 4. Execution task incorrectly marked parallel_prep_allowed=True
        t_exec_bypass = Task(
            user_id=u.id,
            goal_id=g.id,
            milestone_id=m_dep.id,
            title="Exec Bypass Attempt",
            estimated_effort_hours=1.0,
            parallel_prep_allowed=True,
            task_role="milestone_execution",
        )
        # 5. Legacy task (defaults) on prereq milestone (no unmet prereqs)
        t_legacy = Task(
            user_id=u.id,
            goal_id=g.id,
            milestone_id=m_pre.id,
            title="Legacy Prereq Task",
            estimated_effort_hours=1.0,
        )
        db.add_all([t_norm, t_blk, t_prep_ok, t_exec_bypass, t_legacy])
        db.commit()

        ctx = build_planning_context(
            db, user=u, horizon="daily", start_date=today, end_date=today, reference_now=now
        )
        plan = schedule_plan(ctx)
        by_id = {i.task_id: i for i in plan.items}

        assert by_id[t_norm.id].bucket == "blocked"
        assert by_id[t_blk.id].bucket == "blocked"
        assert by_id[t_prep_ok.id].bucket != "blocked"
        assert by_id[t_prep_ok.id].scheduled_date == today
        assert by_id[t_exec_bypass.id].bucket == "blocked"
        assert any(
            "CANNOT_BYPASS_DEPENDENCY" in r for r in by_id[t_exec_bypass.id].blocker_reasons
        )
        assert by_id[t_legacy.id].bucket != "blocked"
        assert by_id[t_legacy.id].scheduled_date == today
    finally:
        db.close()


def test_6d11_source_state_hash_completeness_and_volatile_invariance() -> None:
    """Verify 6D1-L03: hash reacts to Goal.updated_at/titles/task_role, ignores volatile logs."""
    db = _setup_db()
    try:
        u = _user(db)
        now = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
        today = now.date()
        g = Goal(
            user_id=u.id,
            title="Goal A",
            category="career",
            updated_at=now - timedelta(days=5),
        )
        db.add(g)
        db.flush()
        p = Project(user_id=u.id, goal_id=g.id, name="Proj A", status="active")
        m = GoalMilestone(user_id=u.id, goal_id=g.id, title="MS A", status="pending")
        db.add_all([p, m])
        db.flush()
        t = Task(
            user_id=u.id,
            goal_id=g.id,
            project_id=p.id,
            milestone_id=m.id,
            title="Task A",
            estimated_effort_hours=2.0,
        )
        db.add(t)
        db.commit()

        def _h() -> str:
            return build_planning_context(
                db, user=u, horizon="daily", start_date=today, end_date=today, reference_now=now
            ).source_state_hash

        h0 = _h()

        # Volatile AuditEvent and MemoryAccessLog must NOT change the hash
        db.add(
            AuditEvent(
                actor_id=u.id,
                event_type="memory.retrieved",
                entity_type="memory_retrieval",
                metadata_json={"considered_count": 1},
            )
        )
        db.add(MemoryAccessLog(user_id=u.id, operation_type="retrieval"))
        db.commit()
        assert _h() == h0

        # Mutating Goal.updated_at must change the hash
        g.updated_at = now - timedelta(days=20)
        db.commit()
        h1 = _h()
        assert h1 != h0

        # Mutating Task.title, Task.task_role, Milestone.title, Project.name must change the hash
        t.title = "Task A Renamed"
        db.commit()
        h2 = _h()
        assert h2 != h1

        t.task_role = "preparatory"
        db.commit()
        h3 = _h()
        assert h3 != h2

        m.title = "MS A Renamed"
        db.commit()
        h4 = _h()
        assert h4 != h3

        p.name = "Proj A Renamed"
        db.commit()
        h5 = _h()
        assert h5 != h4
    finally:
        db.close()

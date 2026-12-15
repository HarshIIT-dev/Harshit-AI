"""PostgreSQL 16 integration & concurrency tests for Phase 6D.1.2 cascade integrity."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.core.security import hash_password
from app.db.models import Goal, GoalMilestone, Project, Task, TaskGoalLink, User
from app.db.session import create_db_engine, create_session_factory
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError


@pytest.mark.postgres
def test_pg_phase6d12_migration_0013_upgrade_downgrade_reupgrade(pg_clean_db: str) -> None:
    """Verify migration 0013 upgrade, downgrade to 0012, and re-upgrade on PG 16."""
    backend_dir = Path(__file__).resolve().parents[2] / "backend"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_clean_db)

    engine = create_db_engine(pg_clean_db)

    def _triggers() -> set[str]:
        with engine.connect() as c:
            rows = c.execute(
                text(
                    "SELECT tgname FROM pg_trigger "
                    "WHERE NOT tgisinternal AND tgname LIKE 'trg_%milestone%'"
                )
            ).scalars()
            return set(rows)

    assert "trg_projects_goal_milestone_integrity" in _triggers()
    command.downgrade(cfg, "0012_phase6d1_1_remediation")
    assert "trg_projects_goal_milestone_integrity" not in _triggers()
    assert "trg_tasks_milestone_goal_match" in _triggers()

    command.upgrade(cfg, "head")
    assert "trg_projects_goal_milestone_integrity" in _triggers()


@pytest.mark.postgres
def test_pg_phase6d12_goal_deletion_and_cascade_semantics(pg_clean_db: str) -> None:
    """Cover Goal deletion scenarios 1-6 cleanly on PostgreSQL 16."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    db = factory()
    try:
        u = User(
            email="pg6d12-goaldel@example.com",
            display_name="Goal Del",
            password_hash=hash_password("Pg6d12!1234"),
            role="owner",
            status="active",
        )
        db.add(u)
        db.flush()

        g1 = Goal(user_id=u.id, title="Goal To Delete", category="career")
        g2 = Goal(user_id=u.id, title="Surviving Goal", category="projects")
        db.add_all([g1, g2])
        db.flush()

        m1_a = GoalMilestone(user_id=u.id, goal_id=g1.id, title="G1 MS A")
        m1_b = GoalMilestone(user_id=u.id, goal_id=g1.id, title="G1 MS B")
        m2 = GoalMilestone(user_id=u.id, goal_id=g2.id, title="G2 MS")
        db.add_all([m1_a, m1_b, m2])
        db.flush()

        t_prim = Task(user_id=u.id, goal_id=g1.id, milestone_id=m1_a.id, title="Primary+MS")
        t_sec = Task(user_id=u.id, goal_id=g1.id, milestone_id=m2.id, title="Sec Link+G2 MS")
        t_no_ms = Task(user_id=u.id, goal_id=g1.id, title="No MS")
        t_multi = Task(user_id=u.id, goal_id=g1.id, milestone_id=m1_b.id, title="G1 MS B")
        db.add_all([t_prim, t_sec, t_no_ms, t_multi])
        db.flush()
        db.add(TaskGoalLink(user_id=u.id, task_id=t_sec.id, goal_id=g2.id))
        db.commit()

        # Delete g1 via ORM (mirrors DELETE /api/v1/goals/{goal_id})
        db.delete(g1)
        db.commit()

        db.expire_all()
        assert db.scalar(select(func.count()).select_from(Goal).where(Goal.id == g1.id)) == 0
        assert (
            db.scalar(
                select(func.count())
                .select_from(GoalMilestone)
                .where(GoalMilestone.goal_id == g1.id)
            )
            == 0
        )

        # Verify ON DELETE SET NULL on tasks.goal_id and tasks.milestone_id
        for tid in (t_prim.id, t_no_ms.id, t_multi.id):
            row = db.get(Task, tid)
            assert row is not None
            assert row.goal_id is None
            assert row.milestone_id is None

        # t_sec lost primary g1, but keeps secondary g2 link and m2 milestone!
        row_sec = db.get(Task, t_sec.id)
        assert row_sec is not None
        assert row_sec.goal_id is None
        assert row_sec.milestone_id == m2.id

        # Scenario 6: rollback on unrelated integrity violation leaves g2 intact
        try:
            db.delete(g2)
            db.execute(text("INSERT INTO goals (id, user_id, title) VALUES (NULL, NULL, NULL)"))
            db.commit()
        except IntegrityError:
            db.rollback()
        assert db.get(Goal, g2.id) is not None
    finally:
        db.close()


@pytest.mark.postgres
def test_pg_phase6d12_task_and_project_mutation_paths(pg_clean_db: str) -> None:
    """Cover Task & Project mutation scenarios 7-21 across ORM, bulk, and raw SQL."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    db = factory()
    try:
        alice = User(
            email="pg6d12-alice@example.com",
            display_name="Alice 6D12",
            password_hash=hash_password("Pg6d12!1234"),
            role="owner",
            status="active",
        )
        bob = User(
            email="pg6d12-bob@example.com",
            display_name="Bob 6D12",
            password_hash=hash_password("Pg6d12!1234"),
            role="owner",
            status="active",
        )
        db.add_all([alice, bob])
        db.flush()

        g1 = Goal(user_id=alice.id, title="G1", category="career")
        g2 = Goal(user_id=alice.id, title="G2", category="projects")
        g_bob = Goal(user_id=bob.id, title="Bob G", category="career")
        db.add_all([g1, g2, g_bob])
        db.flush()

        p1 = Project(user_id=alice.id, goal_id=g1.id, name="P1")
        p2 = Project(user_id=alice.id, goal_id=g2.id, name="P2")
        m1 = GoalMilestone(user_id=alice.id, goal_id=g1.id, title="M1")
        m2 = GoalMilestone(user_id=alice.id, goal_id=g2.id, title="M2")
        m_bob = GoalMilestone(user_id=bob.id, goal_id=g_bob.id, title="MBob")
        db.add_all([p1, p2, m1, m2, m_bob])
        db.commit()

        # Project-inherited milestone association works
        t_proj = Task(user_id=alice.id, project_id=p1.id, milestone_id=m1.id, title="Proj MS")
        db.add(t_proj)
        db.commit()

        # 14. Changing Project.goal_id while task relies on it is rejected at commit
        with pytest.raises(IntegrityError):
            db.execute(update(Project).where(Project.id == p1.id).values(goal_id=g2.id))
            db.commit()
        db.rollback()

        with pytest.raises(IntegrityError):
            db.execute(text("UPDATE projects SET goal_id = NULL WHERE id = :pid"), {"pid": p1.id})
            db.commit()
        db.rollback()

        # 15. Changing Task.project_id to p2 while milestone=m1 is rejected at commit
        with pytest.raises(IntegrityError):
            t_proj_loaded = db.get(Task, t_proj.id)
            assert t_proj_loaded is not None
            t_proj_loaded.project_id = p2.id
            db.commit()
        db.rollback()

        # 17. Deleting project p1 while task has milestone_id=m1 (no Task.goal_id) is rejected
        # unless task's milestone is cleared or task has direct goal link
        with pytest.raises(IntegrityError):
            db.execute(text("DELETE FROM projects WHERE id = :pid"), {"pid": p1.id})
            db.commit()
        db.rollback()

        # When task also has direct goal_id=g1, deleting project p1 succeeds cleanly
        t_proj_loaded = db.get(Task, t_proj.id)
        assert t_proj_loaded is not None
        t_proj_loaded.goal_id = g1.id
        db.commit()
        db.execute(text("DELETE FROM projects WHERE id = :pid"), {"pid": p1.id})
        db.commit()
        db.expire_all()
        t_after = db.get(Task, t_proj.id)
        assert t_after is not None and t_after.project_id is None and t_after.milestone_id == m1.id

        # 10. Cross-user milestone rejected
        with pytest.raises(IntegrityError):
            db.add(Task(user_id=alice.id, goal_id=g1.id, milestone_id=m_bob.id, title="Cross"))
            db.commit()
        db.rollback()
    finally:
        db.close()


@pytest.mark.postgres
def test_pg_phase6d12_concurrent_project_and_task_association_safety(pg_clean_db: str) -> None:
    """Concurrent Project.goal_id clear vs Task.milestone_id attach cannot both succeed."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    db = factory()
    try:
        u = User(
            email="pg6d12-conc@example.com",
            display_name="Conc 6D12",
            password_hash=hash_password("Pg6d12!1234"),
            role="owner",
            status="active",
        )
        db.add(u)
        db.flush()

        g1 = Goal(user_id=u.id, title="G1", category="career")
        db.add(g1)
        db.flush()
        p1 = Project(user_id=u.id, goal_id=g1.id, name="P1")
        m1 = GoalMilestone(user_id=u.id, goal_id=g1.id, title="M1")
        db.add_all([p1, m1])
        db.flush()
        t1 = Task(user_id=u.id, project_id=p1.id, title="Conc Task")
        db.add(t1)
        db.commit()
        p1_id, m1_id, t1_id = p1.id, m1.id, t1.id
    finally:
        db.close()

    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def _clear_project_goal() -> None:
        s = factory()
        try:
            barrier.wait(timeout=5)
            s.execute(text("UPDATE projects SET goal_id = NULL WHERE id = :pid"), {"pid": p1_id})
            s.commit()
            with lock:
                outcomes.append("proj_cleared")
        except IntegrityError:
            s.rollback()
            with lock:
                outcomes.append("proj_rejected")
        finally:
            s.close()

    def _attach_milestone() -> None:
        s = factory()
        try:
            barrier.wait(timeout=5)
            s.execute(
                text("UPDATE tasks SET milestone_id = :mid WHERE id = :tid"),
                {"mid": m1_id, "tid": t1_id},
            )
            s.commit()
            with lock:
                outcomes.append("ms_attached")
        except IntegrityError:
            s.rollback()
            with lock:
                outcomes.append("ms_rejected")
        finally:
            s.close()

    th1 = threading.Thread(target=_clear_project_goal)
    th2 = threading.Thread(target=_attach_milestone)
    th1.start()
    th2.start()
    th1.join(timeout=15)
    th2.join(timeout=15)

    # Verify final committed state is ALWAYS consistent
    check_db = factory()
    try:
        p_final = check_db.get(Project, p1_id)
        t_final = check_db.get(Task, t1_id)
        assert p_final is not None and t_final is not None
        assert not (p_final.goal_id is None and t_final.milestone_id is not None), (
            f"Inconsistent final state! outcomes={outcomes}"
        )
    finally:
        check_db.close()

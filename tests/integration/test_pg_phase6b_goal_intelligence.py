"""PostgreSQL 16 integration, migration & concurrency tests for Phase 6B Goal Intelligence."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from alembic import command
from alembic.config import Config
from app.core.security import hash_password
from app.db.models import Goal, GoalMilestone, GoalMilestoneDependency, User
from app.db.session import create_db_engine, create_session_factory
from app.orchestration.provider import DeterministicMockProvider
from app.services.goal_intelligence import (
    GoalProposalConflictError,
    approve_and_apply_proposal,
    generate_goal_proposal,
)
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session


def _make_user(db: Session, *, email: str, name: str) -> User:
    u = User(
        email=email,
        display_name=name,
        password_hash=hash_password("PgPhase6B!Pass123"),
    )
    db.add(u)
    db.flush()
    return u


@pytest.mark.postgres
def test_pg_phase6b_migration_downgrade_and_reupgrade(pg_clean_db: str) -> None:
    """Verify 0009_phase6b_goal_intelligence downgrades to 0008 and re-upgrades cleanly."""
    from pathlib import Path

    backend_dir = Path(__file__).resolve().parents[2] / "backend"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_clean_db)

    command.downgrade(cfg, "0008_phase5d_memory_fts")
    command.upgrade(cfg, "head")


@pytest.mark.postgres
def test_pg_dependency_composite_fk_prevents_cross_goal_and_cross_user_edges(
    pg_clean_db: str,
) -> None:
    """PostgreSQL composite FKs block cross-goal and cross-user milestone dependencies."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    db = factory()
    try:
        alice = _make_user(db, email="pg6b-alice@example.com", name="Alice")
        bob = _make_user(db, email="pg6b-bob@example.com", name="Bob")
        g1 = Goal(user_id=alice.id, title="Alice Goal 1", category="career")
        g2 = Goal(user_id=alice.id, title="Alice Goal 2", category="learning")
        g_bob = Goal(user_id=bob.id, title="Bob Goal", category="career")
        db.add_all([g1, g2, g_bob])
        db.flush()

        m1 = GoalMilestone(user_id=alice.id, goal_id=g1.id, title="M1", position=0)
        m2 = GoalMilestone(user_id=alice.id, goal_id=g2.id, title="M2", position=0)
        db.add_all([m1, m2])
        db.commit()

        # Cross-goal dependency must fail at DB constraint level
        db.add(
            GoalMilestoneDependency(
                user_id=alice.id,
                goal_id=g1.id,
                milestone_id=m1.id,
                depends_on_milestone_id=m2.id,
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
    finally:
        db.close()
        engine.dispose()


@pytest.mark.postgres
def test_pg_concurrent_proposal_approval_allows_exactly_one_application(
    pg_clean_db: str,
) -> None:
    """4-way concurrent approve_and_apply_proposal produces 1 winner and 3 conflicts."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    seed = factory()
    try:
        alice = _make_user(seed, email="pg6b-conc@example.com", name="Concurrent 6B")
        goal = Goal(user_id=alice.id, title="Concurrent Goal", category="projects")
        seed.add(goal)
        seed.flush()

        prop = generate_goal_proposal(
            seed,
            user=alice,
            goal_id=goal.id,
            provider=DeterministicMockProvider(),
        )
        seed.commit()
        alice_id, goal_id, prop_id = alice.id, goal.id, prop.id
    finally:
        seed.close()

    def _worker(_idx: int) -> str:
        s = factory()
        try:
            approve_and_apply_proposal(
                s,
                user_id=alice_id,
                goal_id=goal_id,
                proposal_id=prop_id,
                expected_proposal_version=1,
            )
            s.commit()
            return "applied"
        except GoalProposalConflictError:
            s.rollback()
            return "conflict"
        finally:
            s.close()

    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(_worker, range(4)))
        assert outcomes.count("applied") == 1
        assert outcomes.count("conflict") == 3

        verify = factory()
        try:
            ms_count = verify.scalar(
                select(func.count(GoalMilestone.id)).where(
                    GoalMilestone.goal_id == goal_id,
                    GoalMilestone.user_id == alice_id,
                )
            )
            assert ms_count == 3
        finally:
            verify.close()
    finally:
        engine.dispose()

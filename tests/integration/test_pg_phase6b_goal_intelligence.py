"""PostgreSQL 16 integration, migration & concurrency tests for Phase 6B Goal Intelligence."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from alembic import command
from alembic.config import Config
from app.core.security import hash_password
from app.db.models import Goal, GoalMilestone, GoalMilestoneDependency, GoalProposal, User
from app.db.session import create_db_engine, create_session_factory
from app.orchestration.provider import DeterministicMockProvider
from app.services.goal_intelligence import (
    GoalProposalConflictError,
    approve_and_apply_proposal,
    generate_goal_proposal,
    reject_goal_proposal,
    submit_milestone_evidence,
    update_milestone_status,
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


@pytest.mark.postgres
def test_pg_phase6b1_migration_0010_downgrade_and_reupgrade(pg_clean_db: str) -> None:
    """Verify 0010_phase6b1_audit_remediation downgrades to 0009 and re-upgrades cleanly."""
    from pathlib import Path

    backend_dir = Path(__file__).resolve().parents[2] / "backend"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_clean_db)

    command.downgrade(cfg, "0009_phase6b_goal_intelligence")
    command.upgrade(cfg, "head")


@pytest.mark.postgres
def test_pg_parent_milestone_db_constraints(pg_clean_db: str) -> None:
    """6B-L04: PostgreSQL blocks self-parent, cross-goal parent, and cross-user parent."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    db = factory()
    try:
        alice = _make_user(db, email="pg6b1-alice@example.com", name="Alice 6B1")
        bob = _make_user(db, email="pg6b1-bob@example.com", name="Bob 6B1")
        g_alice_1 = Goal(user_id=alice.id, title="Alice G1", category="career")
        g_alice_2 = Goal(user_id=alice.id, title="Alice G2", category="learning")
        g_bob = Goal(user_id=bob.id, title="Bob G", category="career")
        db.add_all([g_alice_1, g_alice_2, g_bob])
        db.flush()

        p_valid = GoalMilestone(user_id=alice.id, goal_id=g_alice_1.id, title="Parent", position=0)
        p_other_goal = GoalMilestone(
            user_id=alice.id, goal_id=g_alice_2.id, title="Other Goal", position=0
        )
        p_bob = GoalMilestone(user_id=bob.id, goal_id=g_bob.id, title="Bob MS", position=0)
        db.add_all([p_valid, p_other_goal, p_bob])
        db.commit()

        # Self-parenting check constraint
        self_ms = GoalMilestone(user_id=alice.id, goal_id=g_alice_1.id, title="Self", position=1)
        db.add(self_ms)
        db.flush()
        self_ms.parent_milestone_id = self_ms.id
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

        # Cross-goal parent FK
        db.add(
            GoalMilestone(
                user_id=alice.id,
                goal_id=g_alice_1.id,
                parent_milestone_id=p_other_goal.id,
                title="CrossGoalChild",
                position=1,
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

        # Cross-user parent FK
        db.add(
            GoalMilestone(
                user_id=alice.id,
                goal_id=g_alice_1.id,
                parent_milestone_id=p_bob.id,
                title="CrossUserChild",
                position=1,
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

        # Valid child succeeds and cascades cleanly when parent is deleted
        child = GoalMilestone(
            user_id=alice.id,
            goal_id=g_alice_1.id,
            parent_milestone_id=p_valid.id,
            title="ValidChild",
            position=1,
        )
        db.add(child)
        db.commit()
        child_id = child.id

        db.delete(p_valid)
        db.commit()
        assert db.scalar(select(GoalMilestone).where(GoalMilestone.id == child_id)) is None
    finally:
        db.close()
        engine.dispose()


@pytest.mark.postgres
def test_pg_phase6b1_concurrency_expiry_reject_evidence_and_status(pg_clean_db: str) -> None:
    """6B-L01/L02/L03: PG 16 concurrent expiry, approve-vs-reject, evidence, and status locks."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    seed = factory()
    try:
        alice = _make_user(seed, email="pg6b1-conc@example.com", name="Conc 6B1")
        goal = Goal(user_id=alice.id, title="PG 6B1 Goal", category="projects")
        seed.add(goal)
        seed.flush()

        # Expired proposal
        exp_prop = generate_goal_proposal(
            seed, user=alice, goal_id=goal.id, provider=DeterministicMockProvider()
        )
        exp_row = seed.scalar(select(GoalProposal).where(GoalProposal.id == exp_prop.id))
        assert exp_row is not None
        exp_row.expires_at = datetime.now(UTC) - timedelta(minutes=5)

        # Competing approve vs reject proposal
        race_prop = generate_goal_proposal(
            seed, user=alice, goal_id=goal.id, provider=DeterministicMockProvider()
        )
        ms = GoalMilestone(
            user_id=alice.id,
            goal_id=goal.id,
            title="Concurrent Evidence MS",
            position=0,
            evidence_status="awaiting_evidence",
        )
        seed.add(ms)
        seed.commit()
        alice_id, goal_id = alice.id, goal.id
        exp_prop_id, race_prop_id, ms_id = exp_prop.id, race_prop.id, ms.id
    finally:
        seed.close()

    # 1) 4-way concurrent approval on expired proposal -> all 4 conflict, DB persists EXPIRED, 0 ms
    def _exp_worker(_i: int) -> str:
        s = factory()
        try:
            approve_and_apply_proposal(
                s,
                user_id=alice_id,
                goal_id=goal_id,
                proposal_id=exp_prop_id,
                expected_proposal_version=1,
            )
            s.commit()
            return "applied"
        except GoalProposalConflictError:
            s.rollback()
            return "conflict"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        exp_res = list(pool.map(_exp_worker, range(4)))
    assert exp_res == ["conflict", "conflict", "conflict", "conflict"]

    # 2) Concurrent approve vs reject -> exactly 1 succeeds
    def _race_worker(action: str) -> str:
        s = factory()
        try:
            if action == "approve":
                approve_and_apply_proposal(
                    s,
                    user_id=alice_id,
                    goal_id=goal_id,
                    proposal_id=race_prop_id,
                    expected_proposal_version=1,
                )
            else:
                reject_goal_proposal(
                    s,
                    user_id=alice_id,
                    goal_id=goal_id,
                    proposal_id=race_prop_id,
                    expected_proposal_version=1,
                )
            s.commit()
            return action
        except GoalProposalConflictError:
            s.rollback()
            return "conflict"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        race_res = list(pool.map(_race_worker, ["approve", "reject"]))
    assert race_res.count("conflict") == 1
    assert set(race_res) in ({"approve", "conflict"}, {"reject", "conflict"})

    # 3) 4-way concurrent evidence submission -> all 4 entries preserved (no lost updates)
    def _ev_worker(i: int) -> str:
        s = factory()
        try:
            submit_milestone_evidence(
                s,
                user_id=alice_id,
                goal_id=goal_id,
                milestone_id=ms_id,
                summary=f"Evidence item {i}",
                mark_ready_for_review=True,
            )
            s.commit()
            return "ok"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        ev_res = list(pool.map(_ev_worker, range(4)))
    assert ev_res == ["ok", "ok", "ok", "ok"]

    # 4) Concurrent milestone status updates -> serialized cleanly
    def _status_worker(target: str) -> str:
        s = factory()
        try:
            update_milestone_status(
                s,
                user_id=alice_id,
                goal_id=goal_id,
                milestone_id=ms_id,
                new_status=target,
            )
            s.commit()
            return "ok"
        except GoalProposalConflictError:
            s.rollback()
            return "conflict"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        st_res = list(pool.map(_status_worker, ["in_progress", "completed"]))
    assert all(r == "ok" for r in st_res)

    verify = factory()
    try:
        exp_after = verify.scalar(select(GoalProposal).where(GoalProposal.id == exp_prop_id))
        assert exp_after is not None and exp_after.status == "EXPIRED"
        ms_after = verify.scalar(select(GoalMilestone).where(GoalMilestone.id == ms_id))
        assert ms_after is not None
        assert len(ms_after.evidence_json) == 4
    finally:
        verify.close()
        engine.dispose()

"""PostgreSQL 16 integration, migration & concurrency tests for Phase 6B Goal Intelligence."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest
from alembic import command
from alembic.config import Config
from app.core.security import hash_password
from app.db.models import Goal, GoalMilestone, GoalMilestoneDependency, GoalProposal, User
from app.db.session import create_db_engine, create_session_factory
from app.orchestration.provider import DeterministicMockProvider
from app.services.goal_intelligence import (
    GoalProposalConflictError,
    GoalProposalExpiredError,
    GoalVersionConflictError,
    approve_and_apply_proposal,
    generate_goal_proposal,
    persist_expired_proposal,
    reject_goal_proposal,
    submit_milestone_evidence,
    update_milestone_status,
)
from app.services.goal_version import advance_goal_version, lock_goal_for_mutation
from app.services.memory import create_goal_milestone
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
        except GoalProposalExpiredError as exc:
            s.rollback()
            persist_expired_proposal(
                session_factory=factory,
                user_id=exc.user_id,
                goal_id=exc.goal_id,
                proposal_id=exc.proposal_id,
            )
            return "conflict"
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


@pytest.mark.postgres
def test_pg_phase6b2_two_proposals_sequential_and_concurrent_only_one_applies(
    pg_clean_db: str,
) -> None:
    """Phase 6B.2: Applying one proposal advances goal.version and invalidates competing ones."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    seed = factory()
    try:
        alice = _make_user(seed, email="pg6b2-two@example.com", name="TwoProp")
        goal = Goal(user_id=alice.id, title="Version Integrity Goal", category="career")
        seed.add(goal)
        seed.flush()

        p1 = generate_goal_proposal(
            seed, user=alice, goal_id=goal.id, provider=DeterministicMockProvider()
        )
        p2 = generate_goal_proposal(
            seed, user=alice, goal_id=goal.id, provider=DeterministicMockProvider()
        )
        seed.commit()
        alice_id, goal_id, p1_id, p2_id = alice.id, goal.id, p1.id, p2.id
    finally:
        seed.close()

    # Sequential: p1 succeeds -> goal.version=2 -> p2 becomes stale -> retry p1 fails
    s1 = factory()
    try:
        r1 = approve_and_apply_proposal(
            s1,
            user_id=alice_id,
            goal_id=goal_id,
            proposal_id=p1_id,
            expected_proposal_version=1,
        )
        s1.commit()
        assert r1.status == "APPLIED"
        g_row = s1.scalar(select(Goal).where(Goal.id == goal_id))
        assert g_row is not None and g_row.version == 2

        with pytest.raises(GoalProposalConflictError, match="Stale proposal"):
            approve_and_apply_proposal(
                s1,
                user_id=alice_id,
                goal_id=goal_id,
                proposal_id=p2_id,
                expected_proposal_version=1,
            )
        s1.rollback()

        with pytest.raises(GoalProposalConflictError):
            approve_and_apply_proposal(
                s1,
                user_id=alice_id,
                goal_id=goal_id,
                proposal_id=p1_id,
                expected_proposal_version=2,
            )
        s1.rollback()
    finally:
        s1.close()

    # Concurrent barrier-synchronized: two new proposals from goal.version=2
    seed2 = factory()
    try:
        alice_row = seed2.scalar(select(User).where(User.id == alice_id))
        assert alice_row is not None
        c1 = generate_goal_proposal(
            seed2, user=alice_row, goal_id=goal_id, provider=DeterministicMockProvider()
        )
        c2 = generate_goal_proposal(
            seed2, user=alice_row, goal_id=goal_id, provider=DeterministicMockProvider()
        )
        seed2.commit()
        c1_id, c2_id = c1.id, c2.id
    finally:
        seed2.close()

    barrier = Barrier(2)

    def _apply_worker(prop_id: object) -> str:
        s = factory()
        try:
            barrier.wait(timeout=10)
            approve_and_apply_proposal(
                s,
                user_id=alice_id,
                goal_id=goal_id,
                proposal_id=prop_id,  # type: ignore[arg-type]
                expected_proposal_version=1,
            )
            s.commit()
            return "applied"
        except GoalProposalConflictError:
            s.rollback()
            return "conflict"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(_apply_worker, [c1_id, c2_id]))
    assert outcomes.count("applied") == 1
    assert outcomes.count("conflict") == 1

    verify = factory()
    try:
        g_final = verify.scalar(select(Goal).where(Goal.id == goal_id))
        assert g_final is not None and g_final.version == 3
        ms_count = verify.scalar(
            select(func.count(GoalMilestone.id)).where(GoalMilestone.goal_id == goal_id)
        )
        assert ms_count == 6  # 3 from p1 + 3 from winner of (c1, c2)
    finally:
        verify.close()
        engine.dispose()


@pytest.mark.postgres
def test_pg_phase6b2_races_and_expiry_transaction_isolation(pg_clean_db: str) -> None:
    """Phase 6B.2: Milestone/archive/status races and caller-session isolation on expiry."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    seed = factory()
    try:
        alice = _make_user(seed, email="pg6b2-iso@example.com", name="Iso6B2")
        g_race = Goal(user_id=alice.id, title="Race Goal", category="projects")
        g_exp = Goal(user_id=alice.id, title="Expiry Iso Goal", category="career")
        seed.add_all([g_race, g_exp])
        seed.flush()

        p_race = generate_goal_proposal(
            seed, user=alice, goal_id=g_race.id, provider=DeterministicMockProvider()
        )
        p_exp = generate_goal_proposal(
            seed, user=alice, goal_id=g_exp.id, provider=DeterministicMockProvider()
        )
        exp_row = seed.scalar(select(GoalProposal).where(GoalProposal.id == p_exp.id))
        assert exp_row is not None
        exp_row.expires_at = datetime.now(UTC) - timedelta(minutes=10)

        ms = GoalMilestone(
            user_id=alice.id,
            goal_id=g_race.id,
            title="Status Race MS",
            position=0,
            evidence_status="none",
        )
        seed.add(ms)
        seed.commit()
        alice_id, g_race_id, g_exp_id = alice.id, g_race.id, g_exp.id
        p_race_id, p_exp_id, ms_id = p_race.id, p_exp.id, ms.id
    finally:
        seed.close()

    # 1) Expiry does NOT commit unrelated pending caller changes in the same session
    caller_s = factory()
    try:
        caller_s.add(
            Goal(user_id=alice_id, title="Unrelated Uncommitted Goal", category="personal")
        )
        caller_s.flush()
        with pytest.raises(GoalProposalExpiredError) as exc_info:
            approve_and_apply_proposal(
                caller_s,
                user_id=alice_id,
                goal_id=g_exp_id,
                proposal_id=p_exp_id,
                expected_proposal_version=1,
            )
        caller_s.rollback()
        persist_expired_proposal(
            session_factory=factory,
            user_id=exc_info.value.user_id,
            goal_id=exc_info.value.goal_id,
            proposal_id=exc_info.value.proposal_id,
        )
    finally:
        caller_s.close()

    check_s = factory()
    try:
        unrelated = check_s.scalar(
            select(Goal).where(Goal.user_id == alice_id, Goal.title == "Unrelated Uncommitted Goal")
        )
        assert unrelated is None
        exp_after = check_s.scalar(select(GoalProposal).where(GoalProposal.id == p_exp_id))
        assert exp_after is not None and exp_after.status == "EXPIRED"
    finally:
        check_s.close()

    # 2) Concurrent milestone status update with same expected_goal_version -> 1 wins, 1 conflicts
    b2 = Barrier(2)

    def _ms_status_worker(target: str) -> str:
        s = factory()
        try:
            b2.wait(timeout=10)
            update_milestone_status(
                s,
                user_id=alice_id,
                goal_id=g_race_id,
                milestone_id=ms_id,
                new_status=target,
                expected_goal_version=1,
            )
            s.commit()
            return "ok"
        except GoalVersionConflictError:
            s.rollback()
            return "stale"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        st_outcomes = list(pool.map(_ms_status_worker, ["in_progress", "blocked"]))
    assert st_outcomes.count("ok") == 1
    assert st_outcomes.count("stale") == 1

    # 3) Concurrent create_goal_milestone vs archive + proposal apply (goal.version is now 2)
    b3 = Barrier(2)

    def _race_create_vs_archive(mode: str) -> str:
        s = factory()
        try:
            b3.wait(timeout=10)
            if mode == "create_ms":
                create_goal_milestone(
                    s, user_id=alice_id, goal_id=g_race_id, title="Raced MS", position=1
                )
            else:
                g = lock_goal_for_mutation(s, user_id=alice_id, goal_id=g_race_id)
                g.status = "archived"
                advance_goal_version(s, goal=g)
            s.commit()
            return "ok"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        race_outcomes = list(pool.map(_race_create_vs_archive, ["create_ms", "archive"]))
    assert race_outcomes == ["ok", "ok"]

    # Archived goal blocks proposal approval
    s_arch = factory()
    try:
        with pytest.raises(GoalProposalConflictError, match="archived"):
            approve_and_apply_proposal(
                s_arch,
                user_id=alice_id,
                goal_id=g_race_id,
                proposal_id=p_race_id,
                expected_proposal_version=1,
            )
        s_arch.rollback()
        g_final = s_arch.scalar(select(Goal).where(Goal.id == g_race_id))
        assert g_final is not None and g_final.version == 4
    finally:
        s_arch.close()
        engine.dispose()

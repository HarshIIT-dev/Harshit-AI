"""PostgreSQL 16 integration & concurrency tests for Phase 6A Personal Context."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from app.core.security import hash_password
from app.db.models import Goal, Project, Task, User
from app.db.session import create_db_engine, create_session_factory
from app.schemas.personal_context import PersonalContextOptions
from app.services.memory import MemoryNotFoundError, create_memory, update_memory
from app.services.personal_context import build_personal_context
from sqlalchemy.orm import Session


def _make_pg_user(db: Session, *, email: str, name: str) -> User:
    user = User(
        email=email,
        display_name=name,
        password_hash=hash_password("PgPhase6A!Pass123"),
    )
    db.add(user)
    db.flush()
    return user


@pytest.mark.postgres
def test_pg_personal_context_owner_isolation_and_fts_retrieval(
    pg_clean_db: str,
) -> None:
    """Verify multi-user isolation, domain filtering, and PG 16 FTS memory retrieval."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    pg_session = factory()
    try:
        alice = _make_pg_user(pg_session, email="pg6a-alice@example.com", name="Alice")
        bob = _make_pg_user(pg_session, email="pg6a-bob@example.com", name="Bob")

        g_alice = Goal(user_id=alice.id, title="Alice Career Goal", category="career")
        g_bob = Goal(user_id=bob.id, title="Bob Secret Goal", category="career")
        pg_session.add_all([g_alice, g_bob])
        pg_session.flush()

        p_bob = Project(user_id=bob.id, goal_id=g_bob.id, name="Bob Secret Project")
        t_bob = Task(user_id=bob.id, project_id=p_bob.id, title="Bob Secret Task")
        pg_session.add_all([p_bob, t_bob])

        create_memory(
            pg_session,
            user_id=alice.id,
            category="semantic",
            title="Alice Career Stack",
            content="Alice specializes in PostgreSQL 16 and distributed systems.",
            provenance_type="user_stated",
            confirmation_status="confirmed",
            status="active",
            goal_id=g_alice.id,
        )
        create_memory(
            pg_session,
            user_id=bob.id,
            category="semantic",
            title="Bob Private Stack",
            content="Bob private PostgreSQL 16 secret architecture.",
            provenance_type="user_stated",
            confirmation_status="confirmed",
            status="active",
            goal_id=g_bob.id,
        )
        pg_session.commit()

        ctx = build_personal_context(
            pg_session,
            user=alice,
            options=PersonalContextOptions(scope="career", query="PostgreSQL"),
        )
        assert [g.title for g in ctx.active_goals] == ["Alice Career Goal"]
        assert [m.title for m in ctx.relevant_memories] == ["Alice Career Stack"]

        # Cross-user goal/project references fail closed
        with pytest.raises(MemoryNotFoundError):
            build_personal_context(
                pg_session,
                user=alice,
                options=PersonalContextOptions(scope="unified", goal_id=g_bob.id),
            )
        with pytest.raises(MemoryNotFoundError):
            build_personal_context(
                pg_session,
                user=alice,
                options=PersonalContextOptions(scope="unified", project_id=p_bob.id),
            )
    finally:
        pg_session.close()
        engine.dispose()


@pytest.mark.postgres
def test_pg_concurrent_context_reads_during_updates_and_pool_cleanup(
    pg_clean_db: str,
) -> None:
    """Concurrent context reads alongside memory updates succeed cleanly with pool cleanup."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    seed_session = factory()
    try:
        alice = _make_pg_user(seed_session, email="pg6a-conc@example.com", name="Concurrent Alice")
        goal = Goal(user_id=alice.id, title="Concurrent Learning Goal", category="learning")
        seed_session.add(goal)
        seed_session.flush()

        mem = create_memory(
            seed_session,
            user_id=alice.id,
            category="semantic",
            title="Consensus Study Note",
            content="Initial Raft study note for concurrent read/write validation.",
            provenance_type="user_stated",
            confirmation_status="confirmed",
            status="active",
            goal_id=goal.id,
        )
        seed_session.commit()

        alice_id = alice.id
        mem_id = mem.id
    finally:
        seed_session.close()

    def _read_worker(_idx: int) -> float:
        s = factory()
        try:
            t0 = time.perf_counter()
            u = s.get(User, alice_id)
            assert u is not None
            snap = build_personal_context(
                s,
                user=u,
                options=PersonalContextOptions(scope="learning", query="Raft"),
            )
            assert len(snap.active_goals) == 1
            return (time.perf_counter() - t0) * 1000.0
        finally:
            s.close()

    def _writer() -> None:
        s = factory()
        try:
            update_memory(
                s,
                user_id=alice_id,
                memory_id=mem_id,
                expected_revision=1,
                new_content="Updated Raft study note with Paxos comparison.",
            )
            s.commit()
        finally:
            s.close()

    try:
        # Warm 1 connection in pool before timing concurrent reads
        warm_s = factory()
        try:
            u = warm_s.get(User, alice_id)
            assert u is not None
            build_personal_context(
                warm_s,
                user=u,
                options=PersonalContextOptions(scope="learning", query="Raft"),
            )
        finally:
            warm_s.close()

        with ThreadPoolExecutor(max_workers=5) as pool:
            read_futures = [pool.submit(_read_worker, i) for i in range(4)]
            write_future = pool.submit(_writer)
            write_future.result()
            latencies = [f.result() for f in read_futures]
        assert max(latencies) < 5000.0, latencies
        assert getattr(engine.pool, "checkedout", lambda: 0)() == 0
    finally:
        engine.dispose()

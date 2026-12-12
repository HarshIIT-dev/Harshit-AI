"""PostgreSQL 16 integration & concurrency tests for Phase 5B identity and memory tables."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from app.core.security import hash_password
from app.db.models import (
    Goal,
    GoalMilestone,
    ImmutableRevisionError,
    MemoryFeedback,
    MemoryItem,
    MemoryRelationship,
    MemoryRevision,
    Project,
    User,
    Workflow,
)
from app.db.session import create_db_engine, create_session_factory
from app.services.memory import (
    ConcurrentMemoryUpdateError,
    create_memory,
    delete_memory_permanently,
    record_memory_feedback,
    update_memory,
    upsert_identity_profile,
)
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

pytestmark = pytest.mark.postgres


def test_pg_phase5b_composite_fks_and_cascade_deletion(pg_clean_db: str) -> None:
    """Verify PostgreSQL 16 composite FKs block cross-user links and cascades delete cleanly."""
    engine = create_db_engine(pg_clean_db)
    SessionLocal = create_session_factory(engine)
    try:
        with SessionLocal() as db:
            u1 = User(
                email="pg_u1@example.com",
                display_name="U1",
                password_hash=hash_password("Pw123456!"),
            )
            u2 = User(
                email="pg_u2@example.com",
                display_name="U2",
                password_hash=hash_password("Pw123456!"),
            )
            db.add_all([u1, u2])
            db.flush()

            g1 = Goal(user_id=u1.id, title="PG Goal")
            db.add(g1)
            db.commit()

            # Cross-user milestone blocked by PostgreSQL composite FK
            db.add(GoalMilestone(user_id=u2.id, goal_id=g1.id, title="Cross-user"))
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

            m1 = create_memory(db, user_id=u1.id, category="semantic", content="PG fact 1")
            m2 = create_memory(db, user_id=u1.id, category="semantic", content="PG fact 2")
            db.commit()

            # Cross-user relationship blocked by PostgreSQL composite FK
            db.add(
                MemoryRelationship(
                    user_id=u2.id,
                    source_memory_id=m1.id,
                    target_memory_id=m2.id,
                    relation_type="related_to",
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

            # Re-fetch after rollback and test valid feedback + hard delete cascade
            m1_db = db.scalar(
                select(MemoryItem).where(
                    MemoryItem.user_id == u1.id, MemoryItem.content == "PG fact 1"
                )
            )
            assert m1_db is not None
            record_memory_feedback(db, user_id=u1.id, memory_id=m1_db.id, feedback_type="correct")
            db.commit()

            m1_id = m1_db.id
            delete_memory_permanently(db, user_id=u1.id, memory_id=m1_id)
            db.commit()

            assert db.scalar(select(MemoryItem).where(MemoryItem.id == m1_id)) is None
            assert (
                db.scalars(select(MemoryRevision).where(MemoryRevision.memory_id == m1_id)).all()
                == []
            )
            assert (
                db.scalars(select(MemoryFeedback).where(MemoryFeedback.memory_id == m1_id)).all()
                == []
            )
    finally:
        engine.dispose()


def test_pg_phase5b_revision_trigger_and_nullable_owner_fks(pg_clean_db: str) -> None:
    """Verify PG trigger blocks revision updates and composite FKs block cross-user links."""
    engine = create_db_engine(pg_clean_db)
    SessionLocal = create_session_factory(engine)
    try:
        with SessionLocal() as db:
            u1 = User(
                email="pg_aud1@example.com",
                display_name="Aud1",
                password_hash=hash_password("Pw123456!"),
            )
            u2 = User(
                email="pg_aud2@example.com",
                display_name="Aud2",
                password_hash=hash_password("Pw123456!"),
            )
            db.add_all([u1, u2])
            db.flush()

            p1 = Project(user_id=u1.id, name="U1 Project")
            g1 = Goal(user_id=u1.id, title="U1 Goal")
            wf1 = Workflow(user_id=u1.id, original_request="U1 Workflow")
            db.add_all([p1, g1, wf1])
            db.flush()

            mem_u1 = create_memory(
                db,
                user_id=u1.id,
                category="project",
                content="Owned project memory",
                project_id=p1.id,
                goal_id=g1.id,
                source_workflow_id=wf1.id,
            )
            db.commit()

            # 1. ORM, bulk SQLAlchemy, and direct SQL UPDATEs on memory_revisions fail
            rev_row = db.scalar(
                select(MemoryRevision).where(MemoryRevision.memory_id == mem_u1.id)
            )
            assert rev_row is not None
            rev_row.updated_content = "orm hacked"
            with pytest.raises(ImmutableRevisionError):
                db.flush()
            db.rollback()

            with pytest.raises(DBAPIError):
                db.execute(
                    update(MemoryRevision)
                    .where(MemoryRevision.memory_id == mem_u1.id)
                    .values(updated_content="bulk hacked")
                )
            db.rollback()

            with pytest.raises(DBAPIError):
                db.execute(text("UPDATE memory_revisions SET updated_content = 'sql hacked'"))
            db.rollback()

            # 2. PostgreSQL composite FKs block cross-user project_id, goal_id, source_workflow_id
            for kwargs in (
                {"project_id": p1.id},
                {"goal_id": g1.id},
                {"source_workflow_id": wf1.id},
            ):
                db.add(
                    MemoryItem(
                        user_id=u2.id,
                        category="semantic",
                        content="Cross-user link attempt",
                        content_hash="a" * 64,
                        provenance_type="user_stated",
                        **kwargs,
                    )
                )
                with pytest.raises(IntegrityError):
                    db.flush()
                db.rollback()

            # 3. Deleting Project, Goal, and Workflow sets ONLY that column to NULL
            p1_ref = db.scalar(select(Project).where(Project.id == p1.id))
            assert p1_ref is not None
            db.delete(p1_ref)
            db.commit()
            db.expire_all()

            refreshed = db.scalar(select(MemoryItem).where(MemoryItem.id == mem_u1.id))
            assert refreshed is not None
            assert refreshed.project_id is None
            assert refreshed.goal_id == g1.id
            assert refreshed.source_workflow_id == wf1.id
            assert refreshed.user_id == u1.id

            g1_ref = db.scalar(select(Goal).where(Goal.id == g1.id))
            assert g1_ref is not None
            db.delete(g1_ref)
            db.commit()
            db.expire_all()

            refreshed = db.scalar(select(MemoryItem).where(MemoryItem.id == mem_u1.id))
            assert refreshed is not None
            assert refreshed.project_id is None
            assert refreshed.goal_id is None
            assert refreshed.source_workflow_id == wf1.id
            assert refreshed.user_id == u1.id

            wf1_ref = db.scalar(select(Workflow).where(Workflow.id == wf1.id))
            assert wf1_ref is not None
            db.delete(wf1_ref)
            db.commit()
            db.expire_all()

            refreshed = db.scalar(select(MemoryItem).where(MemoryItem.id == mem_u1.id))
            assert refreshed is not None
            assert refreshed.project_id is None
            assert refreshed.goal_id is None
            assert refreshed.source_workflow_id is None
            assert refreshed.user_id == u1.id
    finally:
        engine.dispose()


def test_pg_phase5b_concurrent_memory_and_profile_updates(pg_clean_db: str) -> None:
    """Verify independent PostgreSQL 16 sessions cannot silently overwrite concurrent updates."""
    engine = create_db_engine(pg_clean_db)
    SessionLocal = create_session_factory(engine)
    try:
        with SessionLocal() as db:
            user = User(
                email="pg_conc@example.com",
                display_name="Conc",
                password_hash=hash_password("Pw123456!"),
            )
            db.add(user)
            db.flush()
            mem = create_memory(db, user_id=user.id, category="semantic", content="Initial")
            upsert_identity_profile(db, user_id=user.id, preferred_name="Initial")
            db.commit()
            user_id = user.id
            mem_id = mem.id

        def worker_update_memory(idx: int) -> str:
            with SessionLocal() as s:
                try:
                    update_memory(
                        s,
                        user_id=user_id,
                        memory_id=mem_id,
                        expected_revision=1,
                        new_content=f"Writer {idx}",
                    )
                    s.commit()
                    return "ok"
                except ConcurrentMemoryUpdateError:
                    s.rollback()
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            mem_results = list(pool.map(worker_update_memory, [1, 2]))

        assert sorted(mem_results) == ["conflict", "ok"]

        def worker_update_profile(idx: int) -> str:
            with SessionLocal() as s:
                try:
                    upsert_identity_profile(
                        s,
                        user_id=user_id,
                        expected_version=1,
                        preferred_name=f"Name {idx}",
                    )
                    s.commit()
                    return "ok"
                except ConcurrentMemoryUpdateError:
                    s.rollback()
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            prof_results = list(pool.map(worker_update_profile, [1, 2]))

        assert sorted(prof_results) == ["conflict", "ok"]
    finally:
        engine.dispose()

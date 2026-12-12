"""Unit, constraint, ownership, revision, concurrency, and deletion tests for Phase 5B."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.core.security import hash_password
from app.db.models import (
    AuditEvent,
    Goal,
    GoalMilestone,
    ImmutableRevisionError,
    MemoryAccessLog,
    MemoryFeedback,
    MemoryItem,
    MemoryRelationship,
    MemoryRevision,
    Project,
    ProjectContext,
    ProjectDecision,
    User,
)
from app.db.session import create_db_engine, create_session_factory
from app.services.memory import (
    ConcurrentMemoryUpdateError,
    MemoryNotFoundError,
    MemoryPersistenceError,
    archive_memory,
    confirm_memory,
    create_goal_milestone,
    create_memory,
    create_memory_relationship,
    create_project_decision,
    delete_memory_permanently,
    get_active_identity_profile,
    get_memory_by_id,
    list_identity_profile_versions,
    list_memories,
    record_memory_feedback,
    update_memory,
    upsert_identity_profile,
    upsert_project_context,
)
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session


def _create_user(db: Session, email: str) -> User:
    u = User(
        email=email,
        display_name=email.split("@")[0],
        password_hash=hash_password("StrongPassword123!"),
    )
    db.add(u)
    db.flush()
    return u


def test_memory_item_constraints_and_provenance_separation(test_db_url: str) -> None:
    """Verify categories, provenance vs trust vs confidence, and working-memory TTL checks."""
    engine = create_db_engine(test_db_url)
    SessionLocal = create_session_factory(engine)
    try:
        with SessionLocal() as db:
            user = _create_user(db, "owner@example.com")
            # Provenance, source_trust, and confidence remain distinct
            item = create_memory(
                db,
                user_id=user.id,
                category="semantic",
                title="Language preference",
                content="Prefers Python 3.12 with strict typing.",
                provenance_type="ai_inferred",
                source_trust="low",
                confidence=0.82,
                confirmation_status="unconfirmed",
            )
            assert item.provenance_type == "ai_inferred"
            assert item.source_trust == "low"
            assert item.confidence == pytest.approx(0.82)
            assert item.revision_number == 1
            db.commit()

            # Working memory requires expires_at
            with pytest.raises(MemoryPersistenceError):
                create_memory(
                    db,
                    user_id=user.id,
                    category="working",
                    content="Temporary focus",
                    expires_at=None,
                )

            # DB-level check constraint rejects invalid category
            bad_cat = MemoryItem(
                user_id=user.id,
                category="invalid_cat",
                content="bad",
                content_hash="x" * 64,
                provenance_type="user_stated",
            )
            db.add(bad_cat)
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

            # DB-level check constraint rejects confidence > 1.0
            bad_conf = MemoryItem(
                user_id=user.id,
                category="semantic",
                content="bad conf",
                content_hash="y" * 64,
                provenance_type="user_stated",
                confidence=1.5,
            )
            db.add(bad_conf)
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()
    finally:
        engine.dispose()


def test_cross_user_isolation_service_and_db_constraints(test_db_url: str) -> None:
    """Verify cross-user associations fail at both service and database FK levels."""
    engine = create_db_engine(test_db_url)
    SessionLocal = create_session_factory(engine)
    try:
        with SessionLocal() as db:
            alice = _create_user(db, "alice@example.com")
            bob = _create_user(db, "bob@example.com")

            alice_goal = Goal(user_id=alice.id, title="Alice Goal")
            alice_proj = Project(user_id=alice.id, name="Alice Project")
            db.add_all([alice_goal, alice_proj])
            db.flush()

            alice_mem = create_memory(
                db, user_id=alice.id, category="semantic", content="Alice private fact"
            )
            bob_mem = create_memory(
                db, user_id=bob.id, category="semantic", content="Bob private fact"
            )
            db.commit()

            # Service-level isolation
            with pytest.raises(MemoryNotFoundError):
                get_memory_by_id(db, user_id=bob.id, memory_id=alice_mem.id)
            with pytest.raises(MemoryNotFoundError):
                create_goal_milestone(db, user_id=bob.id, goal_id=alice_goal.id, title="Hijack")
            with pytest.raises(MemoryNotFoundError):
                upsert_project_context(
                    db, user_id=bob.id, project_id=alice_proj.id, architecture_summary="Hijack"
                )
            with pytest.raises(MemoryNotFoundError):
                create_project_decision(
                    db, user_id=bob.id, project_id=alice_proj.id, title="Hijack"
                )
            with pytest.raises(MemoryNotFoundError):
                create_memory_relationship(
                    db,
                    user_id=bob.id,
                    source_memory_id=bob_mem.id,
                    target_memory_id=alice_mem.id,
                    relation_type="related_to",
                )
            with pytest.raises(MemoryNotFoundError):
                record_memory_feedback(
                    db, user_id=bob.id, memory_id=alice_mem.id, feedback_type="incorrect"
                )

            # Database-level composite FK enforcement (bypassing service checks)
            db.add(GoalMilestone(user_id=bob.id, goal_id=alice_goal.id, title="DB Hijack"))
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

            db.add(ProjectContext(user_id=bob.id, project_id=alice_proj.id))
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

            db.add(ProjectDecision(user_id=bob.id, project_id=alice_proj.id, title="DB Hijack"))
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

            db.add(
                MemoryRevision(
                    memory_id=alice_mem.id,
                    user_id=bob.id,
                    revision_number=99,
                    previous_content=None,
                    updated_content="Spoof",
                    change_source="spoof",
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

            db.add(
                MemoryRelationship(
                    user_id=bob.id,
                    source_memory_id=bob_mem.id,
                    target_memory_id=alice_mem.id,
                    relation_type="related_to",
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

            db.add(
                MemoryFeedback(
                    user_id=bob.id,
                    memory_id=alice_mem.id,
                    feedback_type="do_not_use",
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()
    finally:
        engine.dispose()


def test_revisions_immutability_and_optimistic_concurrency(test_db_url: str) -> None:
    """Verify atomic revision creation, immutability, and stale-version rejection."""
    engine = create_db_engine(test_db_url)
    SessionLocal = create_session_factory(engine)
    try:
        with SessionLocal() as db:
            user = _create_user(db, "rev@example.com")
            mem = create_memory(db, user_id=user.id, category="semantic", content="v1 content")
            db.commit()

            updated = update_memory(
                db,
                user_id=user.id,
                memory_id=mem.id,
                expected_revision=1,
                new_content="v2 content",
            )
            db.commit()
            assert updated.revision_number == 2

            revs = list(
                db.scalars(
                    select(MemoryRevision)
                    .where(MemoryRevision.memory_id == mem.id)
                    .order_by(MemoryRevision.revision_number.asc())
                ).all()
            )
            assert [r.revision_number for r in revs] == [1, 2]
            assert revs[1].previous_content == "v1 content"
            assert revs[1].updated_content == "v2 content"

            # Stale revision rejected
            with pytest.raises(ConcurrentMemoryUpdateError):
                update_memory(
                    db,
                    user_id=user.id,
                    memory_id=mem.id,
                    expected_revision=1,
                    new_content="stale overwrite",
                )

            # Historical revision cannot be mutated
            revs[0].updated_content = "tampered"
            with pytest.raises(ImmutableRevisionError):
                db.flush()
            db.rollback()

            # Identity profile versioning + stale conflict
            p1 = upsert_identity_profile(
                db, user_id=user.id, preferred_name="Harshit", principles=["Verify first"]
            )
            p2 = upsert_identity_profile(
                db,
                user_id=user.id,
                expected_version=1,
                preferred_name="Harshit",
                principles=["Verify first", "Keep it simple"],
            )
            db.commit()
            assert p1.version == 1 and p2.version == 2
            active = get_active_identity_profile(db, user_id=user.id)
            assert active is not None and active.version == 2
            versions = list_identity_profile_versions(db, user_id=user.id)
            assert len(versions) == 2
            # Historical v1 preserved intact
            assert versions[1].version == 1
            assert versions[1].is_active is False
            assert versions[1].principles_json == ["Verify first"]
            assert versions[0].version == 2
            assert versions[0].is_active is True
            assert versions[0].principles_json == ["Verify first", "Keep it simple"]

            # Bulk SQLAlchemy update and direct SQL UPDATE on MemoryRevision blocked at DB level
            with pytest.raises(IntegrityError):
                db.execute(
                    update(MemoryRevision)
                    .where(MemoryRevision.memory_id == mem.id)
                    .values(updated_content="bulk tampered")
                )
            db.rollback()

            with pytest.raises(IntegrityError):
                db.execute(
                    text("UPDATE memory_revisions SET updated_content = 'raw tampered'")
                )
            db.rollback()

            with pytest.raises(ConcurrentMemoryUpdateError):
                upsert_identity_profile(db, user_id=user.id, expected_version=1, preferred_name="X")

            # Cross-user nullable links (project_id, goal_id) blocked at DB level
            other = _create_user(db, "other@example.com")
            other_proj = Project(user_id=other.id, name="Other Project")
            other_goal = Goal(user_id=other.id, title="Other Goal")
            db.add_all([other_proj, other_goal])
            db.commit()

            db.add(
                MemoryItem(
                    user_id=user.id,
                    category="project",
                    content="Cross-user project link",
                    content_hash="z" * 64,
                    provenance_type="user_stated",
                    project_id=other_proj.id,
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

            db.add(
                MemoryItem(
                    user_id=user.id,
                    category="goal",
                    content="Cross-user goal link",
                    content_hash="w" * 64,
                    provenance_type="user_stated",
                    goal_id=other_goal.id,
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()
    finally:
        engine.dispose()


def test_archive_permanent_deletion_cascade_and_working_ttl(test_db_url: str) -> None:
    """Verify archival, permanent cascade deletion, content-free tombstone, and expired TTL."""
    engine = create_db_engine(test_db_url)
    SessionLocal = create_session_factory(engine)
    try:
        with SessionLocal() as db:
            user = _create_user(db, "del@example.com")
            m1 = create_memory(
                db,
                user_id=user.id,
                category="semantic",
                content="Secret project codename Alpha",
                confirmation_status="unconfirmed",
            )
            m2 = create_memory(
                db, user_id=user.id, category="semantic", content="Unrelated memory"
            )
            confirm_memory(db, user_id=user.id, memory_id=m1.id, confirm=True)
            create_memory_relationship(
                db,
                user_id=user.id,
                source_memory_id=m1.id,
                target_memory_id=m2.id,
                relation_type="related_to",
            )
            record_memory_feedback(
                db, user_id=user.id, memory_id=m1.id, feedback_type="correct"
            )
            archive_memory(db, user_id=user.id, memory_id=m2.id)
            assert m2.status == "archived"

            # Permanent deletion cascades m1 completely
            m1_id = m1.id
            delete_memory_permanently(db, user_id=user.id, memory_id=m1_id)
            db.commit()

            assert db.scalar(select(MemoryItem).where(MemoryItem.id == m1_id)) is None
            assert (
                db.scalars(select(MemoryRevision).where(MemoryRevision.memory_id == m1_id)).all()
                == []
            )
            assert (
                db.scalars(
                    select(MemoryRelationship).where(
                        (MemoryRelationship.source_memory_id == m1_id)
                        | (MemoryRelationship.target_memory_id == m1_id)
                    )
                ).all()
                == []
            )
            assert (
                db.scalars(select(MemoryFeedback).where(MemoryFeedback.memory_id == m1_id)).all()
                == []
            )
            assert (
                db.scalars(
                    select(MemoryAccessLog).where(MemoryAccessLog.memory_id == m1_id)
                ).all()
                == []
            )

            # Unrelated m2 preserved
            assert db.scalar(select(MemoryItem).where(MemoryItem.id == m2.id)) is not None

            # Audit tombstone exists and contains NO deleted content
            tombstone = db.scalar(
                select(AuditEvent).where(
                    AuditEvent.event_type == "memory.deleted",
                    AuditEvent.entity_id == str(m1_id),
                )
            )
            assert tombstone is not None
            assert "Alpha" not in str(tombstone.metadata_json)

            # Working memory expiration check
            wm = create_memory(
                db,
                user_id=user.id,
                category="working",
                content="Short-lived constraint",
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
            wm.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            db.commit()

            assert list_memories(db, user_id=user.id, category="working") == []
            with pytest.raises(MemoryPersistenceError):
                update_memory(
                    db,
                    user_id=user.id,
                    memory_id=wm.id,
                    expected_revision=1,
                    new_content="Cannot revive",
                )
    finally:
        engine.dispose()

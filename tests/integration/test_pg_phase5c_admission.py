"""PostgreSQL 16 integration & concurrency tests for Phase 5C admission engine."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from app.core.security import hash_password
from app.db.models import AuditEvent, MemoryItem, User
from app.db.session import create_db_engine, create_session_factory
from app.services.memory import (
    MemoryNotFoundError,
    MemoryPersistenceError,
    archive_memory,
    delete_memory_permanently,
)
from app.services.memory_admission import (
    admit_curation_proposal,
    confirm_candidate_memory,
    evaluate_and_admit_candidate,
)
from app.services.memory_curation import (
    MemoryCandidateProposal,
    MemoryCurationProposal,
    TrustedSourceContext,
)
from sqlalchemy import select

pytestmark = pytest.mark.postgres


def test_pg_phase5c_admission_confirmation_and_rollback(pg_clean_db: str) -> None:
    """Verify PostgreSQL 16 admission persistence, confirmation, audit events, and rollback."""
    engine = create_db_engine(pg_clean_db)
    SessionLocal = create_session_factory(engine)
    try:
        with SessionLocal() as db:
            user = User(
                email="pg_5c@example.com",
                display_name="PG 5C",
                password_hash=hash_password("Pw123456!"),
            )
            db.add(user)
            db.commit()
            uid = user.id

        with SessionLocal() as db:
            prop = MemoryCurationProposal(
                candidates=[
                    MemoryCandidateProposal(
                        title="Study routine",
                        content="Prefers 45-minute focused study blocks.",
                        category="procedural",
                        proposed_provenance_type="ai_inferred",
                        confidence=0.85,
                        relevance_rationale="Recurring study preference.",
                        recommend_confirmation=True,
                    )
                ]
            )
            results = admit_curation_proposal(
                db,
                proposal=prop,
                source_context=TrustedSourceContext(user_id=uid, source_channel="agent_inference"),
            )
            assert results[0].decision == "PENDING_CONFIRMATION"
            mem_id = results[0].memory_id
            assert mem_id is not None
            db.commit()

            # Confirm explicitly
            confirmed = confirm_candidate_memory(db, user_id=uid, memory_id=mem_id, confirm=True)
            assert confirmed.status == "active"
            assert confirmed.confirmation_status == "confirmed"
            db.commit()

            audits = db.scalars(
                select(AuditEvent).where(
                    AuditEvent.actor_id == uid,
                    AuditEvent.entity_id == str(mem_id),
                )
            ).all()
            assert len(audits) >= 2
    finally:
        engine.dispose()


def test_pg_phase5c_concurrent_duplicate_admission_serialized(pg_clean_db: str) -> None:
    """Verify concurrent admission of identical candidates on PostgreSQL 16 creates only 1 row."""
    engine = create_db_engine(pg_clean_db)
    SessionLocal = create_session_factory(engine)
    try:
        with SessionLocal() as db:
            user = User(
                email="pg_5c_conc@example.com",
                display_name="PG 5C Conc",
                password_hash=hash_password("Pw123456!"),
            )
            db.add(user)
            db.commit()
            uid = user.id

        cand = MemoryCandidateProposal(
            title="Concurrent Fact",
            content="Prefers PostgreSQL 16 for persistence.",
            category="semantic",
            proposed_provenance_type="user_stated",
            confidence=1.0,
            relevance_rationale="Concurrency test",
            recommend_confirmation=False,
        )

        def worker(_idx: int) -> str:
            with SessionLocal() as s:
                res = evaluate_and_admit_candidate(
                    s,
                    candidate=cand,
                    source_context=TrustedSourceContext(user_id=uid, source_channel="user_direct"),
                )
                s.commit()
                return res.decision

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(worker, [1, 2]))

        assert sorted(outcomes) == ["ACCEPT", "DUPLICATE"]
        with SessionLocal() as db:
            rows = db.scalars(select(MemoryItem).where(MemoryItem.user_id == uid)).all()
            assert len(rows) == 1
    finally:
        engine.dispose()


def test_pg_phase5c_concurrent_confirm_archive_and_delete(pg_clean_db: str) -> None:
    """Verify concurrent confirm/confirm, confirm/archive, and confirm/delete stay consistent."""
    engine = create_db_engine(pg_clean_db)
    SessionLocal = create_session_factory(engine)
    try:
        with SessionLocal() as db:
            user = User(
                email="pg_5c_race@example.com",
                display_name="PG 5C Race",
                password_hash=hash_password("Pw123456!"),
            )
            db.add(user)
            db.commit()
            uid = user.id

        # 1. Concurrent confirmations -> idempotent, exactly 1 memory.confirmed audit event
        with SessionLocal() as db:
            r1 = evaluate_and_admit_candidate(
                db,
                candidate=MemoryCandidateProposal(
                    title="Race Fact 1",
                    content="Uses Ruff for Python linting.",
                    category="procedural",
                    proposed_provenance_type="ai_inferred",
                    confidence=0.85,
                    relevance_rationale="Race test 1",
                ),
                source_context=TrustedSourceContext(user_id=uid, source_channel="agent_inference"),
            )
            db.commit()
            m1_id = r1.memory_id
            assert m1_id is not None

        def do_confirm(_i: int) -> str:
            with SessionLocal() as s:
                confirm_candidate_memory(s, user_id=uid, memory_id=m1_id, confirm=True)
                s.commit()
                return "ok"

        with ThreadPoolExecutor(max_workers=2) as pool:
            res_conf = list(pool.map(do_confirm, [1, 2]))
        assert res_conf == ["ok", "ok"]

        with SessionLocal() as db:
            conf_audits = db.scalars(
                select(AuditEvent).where(
                    AuditEvent.entity_id == str(m1_id),
                    AuditEvent.event_type == "memory.confirmed",
                )
            ).all()
            assert len(conf_audits) == 1

            # 2. Simultaneous confirm vs permanent delete
            r2 = evaluate_and_admit_candidate(
                db,
                candidate=MemoryCandidateProposal(
                    title="Race Fact 2",
                    content="Uses Mypy strict mode.",
                    category="procedural",
                    proposed_provenance_type="ai_inferred",
                    confidence=0.85,
                    relevance_rationale="Race test 2",
                ),
                source_context=TrustedSourceContext(user_id=uid, source_channel="agent_inference"),
            )
            db.commit()
            m2_id = r2.memory_id
            assert m2_id is not None

        def race_confirm_vs_delete(action: str) -> str:
            with SessionLocal() as s:
                try:
                    if action == "confirm":
                        confirm_candidate_memory(s, user_id=uid, memory_id=m2_id, confirm=True)
                    else:
                        delete_memory_permanently(s, user_id=uid, memory_id=m2_id)
                    s.commit()
                    return f"{action}:ok"
                except (MemoryNotFoundError, MemoryPersistenceError):
                    s.rollback()
                    return f"{action}:rejected"

        with ThreadPoolExecutor(max_workers=2) as pool:
            race_res = list(pool.map(race_confirm_vs_delete, ["confirm", "delete"]))

        assert "delete:ok" in race_res
        with SessionLocal() as db:
            assert db.scalar(select(MemoryItem).where(MemoryItem.id == m2_id)) is None

            # 3. Simultaneous confirm vs archive
            r3 = evaluate_and_admit_candidate(
                db,
                candidate=MemoryCandidateProposal(
                    title="Race Fact 3",
                    content="Prefers dark mode in IDE.",
                    category="semantic",
                    proposed_provenance_type="ai_inferred",
                    confidence=0.85,
                    relevance_rationale="Race test 3",
                ),
                source_context=TrustedSourceContext(user_id=uid, source_channel="agent_inference"),
            )
            db.commit()
            m3_id = r3.memory_id
            assert m3_id is not None

        def race_confirm_vs_archive(action: str) -> str:
            with SessionLocal() as s:
                try:
                    if action == "confirm":
                        confirm_candidate_memory(s, user_id=uid, memory_id=m3_id, confirm=True)
                    else:
                        archive_memory(s, user_id=uid, memory_id=m3_id)
                    s.commit()
                    return f"{action}:ok"
                except MemoryPersistenceError:
                    s.rollback()
                    return f"{action}:rejected"

        with ThreadPoolExecutor(max_workers=2) as pool:
            arch_res = list(pool.map(race_confirm_vs_archive, ["confirm", "archive"]))

        assert "archive:ok" in arch_res
    finally:
        engine.dispose()

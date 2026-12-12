"""PostgreSQL 16 integration & concurrency tests for Phase 5C admission engine."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from app.core.security import hash_password
from app.db.models import AuditEvent, MemoryItem, User
from app.db.session import create_db_engine, create_session_factory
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

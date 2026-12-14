"""Phase 5F PostgreSQL 16 Lifecycle, Concurrency, and Immutability Evaluation."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from app.db.models import MemoryItem, MemoryRevision
from app.db.session import create_db_engine, create_session_factory
from app.services.memory import (
    ConcurrentMemoryUpdateError,
    MemoryNotFoundError,
    archive_memory,
    create_memory,
    delete_memory_permanently,
    restore_memory,
    update_memory,
)
from app.services.memory_admission import (
    confirm_candidate_memory,
    evaluate_and_admit_candidate,
)
from app.services.memory_curation import MemoryCandidateProposal, TrustedSourceContext
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from conftest import create_eval_user


@pytest.mark.postgres
def test_pg_concurrent_admission_deduplicates_cleanly(
    eval_pg_url: str, eval_pg_session: Session
) -> None:
    """Concurrent identical candidate admissions on PostgreSQL 16 produce exactly one memory."""
    user = create_eval_user(
        eval_pg_session, email="pg-conc-admit@example.com", display_name="PG Admit"
    )
    eval_pg_session.commit()
    user_id = user.id

    engine = create_db_engine(eval_pg_url)
    factory = create_session_factory(engine)

    def _worker(_idx: int) -> str:
        s = factory()
        try:
            cand = MemoryCandidateProposal(
                title="Concurrent Dedup Fact",
                content="Prefers deterministic PostgreSQL 16 concurrency controls.",
                category="semantic",
                proposed_provenance_type="user_stated",
                confidence=1.0,
                relevance_rationale="Concurrency dedup test.",
                recommend_confirmation=False,
            )
            res = evaluate_and_admit_candidate(
                s,
                candidate=cand,
                source_context=TrustedSourceContext(
                    user_id=user_id,
                    source_channel="user_direct",
                    allow_auto_admit_low_risk=True,
                ),
            )
            s.commit()
            return res.decision
        finally:
            s.close()

    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            decisions = list(pool.map(_worker, range(4)))
        assert decisions.count("ACCEPT") == 1
        assert decisions.count("DUPLICATE") == 3

        verify_s = factory()
        try:
            count = verify_s.scalar(
                select(func.count(MemoryItem.id)).where(MemoryItem.user_id == user_id)
            )
            assert count == 1
        finally:
            verify_s.close()
    finally:
        engine.dispose()


@pytest.mark.postgres
def test_pg_concurrent_updates_and_confirmations_enforce_optimistic_locking(
    eval_pg_url: str, eval_pg_session: Session
) -> None:
    """Concurrent updates allow one winner; concurrent confirmations are idempotent."""
    user = create_eval_user(
        eval_pg_session, email="pg-conc-upd@example.com", display_name="PG Update"
    )
    mem = create_memory(
        eval_pg_session,
        user_id=user.id,
        category="semantic",
        title="Editable Fact",
        content="Initial baseline content for concurrency test.",
        provenance_type="user_stated",
        confirmation_status="confirmed",
        status="active",
    )
    pending = create_memory(
        eval_pg_session,
        user_id=user.id,
        category="semantic",
        title="Pending Fact",
        content="Pending candidate for concurrent confirmation.",
        provenance_type="ai_inferred",
        confirmation_status="unconfirmed",
        status="pending",
    )
    eval_pg_session.commit()
    user_id = user.id
    mem_id = mem.id
    pending_id = pending.id

    engine = create_db_engine(eval_pg_url)
    factory = create_session_factory(engine)

    def _update_worker(idx: int) -> str:
        s = factory()
        try:
            update_memory(
                s,
                user_id=user_id,
                memory_id=mem_id,
                expected_revision=1,
                new_content=f"Concurrent update payload #{idx}",
            )
            s.commit()
            return "ok"
        except ConcurrentMemoryUpdateError:
            s.rollback()
            return "conflict"
        finally:
            s.close()

    def _confirm_worker(_idx: int) -> tuple[str, str]:
        s = factory()
        try:
            item = confirm_candidate_memory(s, user_id=user_id, memory_id=pending_id, confirm=True)
            s.commit()
            return item.status, item.confirmation_status
        finally:
            s.close()

    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            upd_outcomes = list(pool.map(_update_worker, range(4)))
            conf_outcomes = list(pool.map(_confirm_worker, range(4)))

        assert upd_outcomes.count("ok") == 1
        assert upd_outcomes.count("conflict") == 3
        assert all(d == ("active", "confirmed") for d in conf_outcomes)

        verify_s = factory()
        try:
            revs = list(
                verify_s.scalars(
                    select(MemoryRevision)
                    .where(MemoryRevision.memory_id == mem_id)
                    .order_by(MemoryRevision.revision_number.asc())
                )
            )
            assert [r.revision_number for r in revs] == [1, 2]

            # Raw SQL UPDATE against memory_revisions must be blocked by PostgreSQL trigger
            with pytest.raises(DBAPIError):
                verify_s.execute(
                    text(
                        "UPDATE memory_revisions SET content = 'tampered' "
                        "WHERE id = :rid"
                    ),
                    {"rid": revs[0].id},
                )
            verify_s.rollback()

            # Archive -> restore -> permanent delete lifecycle
            archive_memory(verify_s, user_id=user_id, memory_id=mem_id)
            verify_s.commit()
            restored = restore_memory(verify_s, user_id=user_id, memory_id=mem_id)
            assert restored.status == "active"
            verify_s.commit()

            delete_memory_permanently(verify_s, user_id=user_id, memory_id=mem_id)
            verify_s.commit()
            with pytest.raises(MemoryNotFoundError):
                restore_memory(verify_s, user_id=user_id, memory_id=mem_id)
        finally:
            verify_s.close()
    finally:
        engine.dispose()

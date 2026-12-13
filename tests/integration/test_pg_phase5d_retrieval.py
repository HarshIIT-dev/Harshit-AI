"""PostgreSQL 16 integration, FTS, concurrency, and performance tests for Phase 5D."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from app.core.security import hash_password
from app.db.models import MemoryAccessLog, Project, User
from app.db.session import create_db_engine, create_session_factory
from app.services.memory import create_memory, update_memory
from app.services.memory_context import build_workflow_memory_context
from app.services.memory_retrieval import retrieve_relevant_memories
from sqlalchemy import select, text

pytestmark = pytest.mark.postgres


def test_pg_phase5d_fts_index_isolation_expiry_and_perf(pg_clean_db: str) -> None:
    """Verify PG 16 TSVECTOR/GIN index, lexical FTS, owner isolation, expiry, and latency."""
    engine = create_db_engine(pg_clean_db)
    SessionLocal = create_session_factory(engine)
    try:
        # 1. Verify TSVECTOR column and GIN index exist in PostgreSQL 16 catalogs
        with engine.connect() as conn:
            col_type = conn.execute(
                text(
                    "SELECT data_type FROM information_schema.columns "
                    "WHERE table_name = 'memory_items' AND column_name = 'search_vector'"
                )
            ).scalar_one()
            assert col_type == "tsvector"

            gin_idx = conn.execute(
                text(
                    "SELECT indexdef FROM pg_indexes "
                    "WHERE tablename = 'memory_items' "
                    "AND indexname = 'ix_memory_items_search_vector'"
                )
            ).scalar_one()
            assert "USING gin (search_vector)" in gin_idx

        with SessionLocal() as db:
            alice = User(
                email="pg5d_a@example.com",
                display_name="Alice",
                password_hash=hash_password("Pw123456!"),
            )
            bob = User(
                email="pg5d_b@example.com",
                display_name="Bob",
                password_hash=hash_password("Pw123456!"),
            )
            db.add_all([alice, bob])
            db.flush()

            proj = Project(user_id=alice.id, name="PAIOS PG")
            db.add(proj)
            db.flush()

            target = create_memory(
                db,
                user_id=alice.id,
                category="project",
                title="PostgreSQL Full-Text Search Architecture",
                content="Uses generated TSVECTOR with GIN indexing for fast memory retrieval.",
                provenance_type="user_stated",
                project_id=proj.id,
            )
            expired_wm = create_memory(
                db,
                user_id=alice.id,
                category="working",
                title="Expired TSVECTOR note",
                content="Temporary TSVECTOR note that must expire.",
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
            expired_wm.expires_at = datetime.now(UTC) - timedelta(seconds=5)

            create_memory(
                db,
                user_id=bob.id,
                category="semantic",
                title="Bob TSVECTOR secret",
                content="Bob private GIN indexing secret.",
            )

            # Seed 240 synthetic memories to test realistic FTS query latency
            for i in range(240):
                create_memory(
                    db,
                    user_id=alice.id,
                    category="episodic",
                    title=f"Synthetic milestone {i}",
                    content=f"Completed routine review item {i} for workspace planning.",
                    provenance_type="workflow_derived",
                )
            db.commit()

            t0 = time.perf_counter()
            res = retrieve_relevant_memories(
                db,
                user_id=alice.id,
                query="TSVECTOR GIN retrieval",
                project_id=proj.id,
                record_access=True,
            )
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
            db.commit()

            assert len(res.hits) >= 1
            assert res.hits[0].item.id == target.id
            assert all(h.item.user_id == alice.id for h in res.hits)
            assert all(h.item.id != expired_wm.id for h in res.hits)
            # Sanity bound on 240+ row synthetic query latency
            assert elapsed_ms < 2000.0

            logs = db.scalars(
                select(MemoryAccessLog).where(
                    MemoryAccessLog.user_id == alice.id,
                    MemoryAccessLog.operation_type == "retrieval",
                )
            ).all()
            assert len(logs) >= 1
    finally:
        engine.dispose()


def test_pg_phase5d_concurrent_retrieval_and_updates(pg_clean_db: str) -> None:
    """Verify concurrent PostgreSQL FTS retrieval and memory updates remain consistent."""
    engine = create_db_engine(pg_clean_db)
    SessionLocal = create_session_factory(engine)
    try:
        with SessionLocal() as db:
            user = User(
                email="pg5d_conc@example.com",
                display_name="Conc",
                password_hash=hash_password("Pw123456!"),
            )
            db.add(user)
            db.flush()
            mem = create_memory(
                db,
                user_id=user.id,
                category="semantic",
                title="Concurrency Stack",
                content="Uses PostgreSQL 16 for concurrent memory retrieval.",
                provenance_type="user_stated",
            )
            db.commit()
            uid = user.id
            mid = mem.id

        def reader(_i: int) -> int:
            with SessionLocal() as s:
                pkg = build_workflow_memory_context(
                    s, user_id=uid, query="PostgreSQL concurrent memory"
                )
                s.commit()
                return len(pkg.items)

        def writer(_i: int) -> bool:
            with SessionLocal() as s:
                update_memory(
                    s,
                    user_id=uid,
                    memory_id=mid,
                    expected_revision=1,
                    new_content=(
                        "Uses PostgreSQL 16 and GIN indexes for concurrent memory retrieval."
                    ),
                )
                s.commit()
                return True

        with ThreadPoolExecutor(max_workers=3) as pool:
            f_w = pool.submit(writer, 1)
            f_r1 = pool.submit(reader, 1)
            f_r2 = pool.submit(reader, 2)
            assert f_w.result() is True
            assert f_r1.result() >= 1
            assert f_r2.result() >= 1
    finally:
        engine.dispose()

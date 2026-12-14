"""Phase 5F PostgreSQL 16 Scale, Latency, Query Plan, and Reliability Benchmarks."""

from __future__ import annotations

import hashlib
import math
import time
import uuid
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from app.db.models import MemoryItem, MemoryRevision
from app.services.memory import list_memories_paginated
from app.services.memory_context import build_workflow_memory_context
from app.services.memory_retrieval import retrieve_relevant_memories
from metrics import write_json_report
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from conftest import SCRATCH_REPORT_DIR, create_eval_user


def _percentile(samples_ms: list[float], p: float) -> float:
    if not samples_ms:
        return 0.0
    ordered = sorted(samples_ms)
    idx = min(len(ordered) - 1, max(0, math.ceil((p / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 3)


def _seed_bulk_memories(
    db: Session, *, user_id: uuid.UUID, start_idx: int, count: int
) -> None:
    """Insert synthetic active confirmed memories efficiently for scale benchmarking."""
    categories = ("semantic", "episodic", "procedural", "project", "goal")
    topics = (
        "kubernetes cluster prometheus telemetry",
        "fastapi sqlalchemy alembic migrations",
        "react typescript vite frontend",
        "distributed systems raft consensus",
        "docker postgres alpine backup",
    )
    items: list[MemoryItem] = []
    revs: list[MemoryRevision] = []
    now = datetime.now(UTC)

    for i in range(start_idx, start_idx + count):
        mem_id = uuid.uuid4()
        if i == 0:
            title = "Rare Benchmark Needle"
            content = "PAIOS uses postgresql_gin_needle_token for deterministic retrieval."
        else:
            topic = topics[i % len(topics)]
            title = f"Synthetic Memory #{i}"
            content = f"Synthetic benchmark entry {i} covering {topic} and workflow state."
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        items.append(
            MemoryItem(
                id=mem_id,
                user_id=user_id,
                category=categories[i % len(categories)],
                title=title,
                content=content,
                content_hash=content_hash,
                provenance_type="user_stated",
                source_trust="high",
                confidence=1.0,
                confirmation_status="confirmed",
                status="active",
                revision_number=1,
                created_at=now,
                updated_at=now,
            )
        )
        revs.append(
            MemoryRevision(
                id=uuid.uuid4(),
                memory_id=mem_id,
                user_id=user_id,
                revision_number=1,
                previous_content=None,
                updated_content=content,
                change_source="eval_bulk_seed",
                actor_type="user",
                created_at=now,
            )
        )

    db.bulk_save_objects(items)
    db.bulk_save_objects(revs)
    db.commit()


@pytest.mark.postgres
@pytest.mark.perf
def test_pg_retrieval_context_list_scale_benchmark(
    eval_pg_engine: Engine, eval_pg_session: Session
) -> None:
    """Measure retrieval, context build, list latency, and EXPLAIN plan at 1k/5k/10k rows."""
    db = eval_pg_session
    alice = create_eval_user(db, email="perf-alice@example.com", display_name="Perf Alice")
    bob = create_eval_user(db, email="perf-bob@example.com", display_name="Perf Bob")
    db.commit()

    # Seed 500 distraction rows for Bob so multi-tenant distribution exists
    _seed_bulk_memories(db, user_id=bob.id, start_idx=1, count=500)

    scales = (1000, 5000, 10000)
    current_alice_rows = 0
    scale_results: list[dict[str, Any]] = []
    explain_lines: dict[str, list[str]] = {}

    for target in scales:
        to_add = target - current_alice_rows
        _seed_bulk_memories(
            db, user_id=alice.id, start_idx=current_alice_rows, count=to_add
        )
        current_alice_rows = target

        db.execute(text("ANALYZE memory_items"))
        db.commit()

        # 3 unmeasured warm-up iterations per operation
        for _ in range(3):
            retrieve_relevant_memories(
                db,
                user_id=alice.id,
                query="postgresql_gin_needle_token",
                limit=10,
                record_access=False,
            )
            build_workflow_memory_context(
                db,
                user_id=alice.id,
                query="kubernetes prometheus telemetry",
                max_items=10,
                token_budget=1200,
            )
            list_memories_paginated(db, user_id=alice.id, limit=20, offset=0)

        retrieval_ms: list[float] = []
        for _ in range(25):
            t0 = time.perf_counter()
            res = retrieve_relevant_memories(
                db,
                user_id=alice.id,
                query="postgresql_gin_needle_token",
                limit=10,
                record_access=False,
            )
            retrieval_ms.append((time.perf_counter() - t0) * 1000.0)
            assert res.hits
            assert res.hits[0].item.title == "Rare Benchmark Needle"

        context_ms: list[float] = []
        for _ in range(20):
            t0 = time.perf_counter()
            pkg = build_workflow_memory_context(
                db,
                user_id=alice.id,
                query="kubernetes prometheus telemetry",
                max_items=10,
                token_budget=1200,
            )
            context_ms.append((time.perf_counter() - t0) * 1000.0)
            assert len(pkg.items) > 0

        list_ms: list[float] = []
        for _ in range(20):
            t0 = time.perf_counter()
            rows, total = list_memories_paginated(
                db, user_id=alice.id, limit=20, offset=0
            )
            list_ms.append((time.perf_counter() - t0) * 1000.0)
            assert total == target
            assert len(rows) == 20

        scale_results.append(
            {
                "alice_rows": target,
                "bob_rows": 500,
                "retrieval_p50_ms": _percentile(retrieval_ms, 50),
                "retrieval_p95_ms": _percentile(retrieval_ms, 95),
                "retrieval_p99_ms": _percentile(retrieval_ms, 99),
                "context_p50_ms": _percentile(context_ms, 50),
                "context_p95_ms": _percentile(context_ms, 95),
                "list_p50_ms": _percentile(list_ms, 50),
                "list_p95_ms": _percentile(list_ms, 95),
            }
        )

        if target == 10000:
            natural_selective = cast(
                list[str],
                list(
                    db.execute(
                        text(
                            "EXPLAIN (ANALYZE, BUFFERS) "
                            "SELECT id, title FROM memory_items "
                            "WHERE user_id = :uid AND status = 'active' "
                            "AND confirmation_status = 'confirmed' "
                            "AND search_vector @@ "
                            "to_tsquery('english', 'postgresql_gin_needle_token') "
                            "LIMIT 25"
                        ),
                        {"uid": alice.id},
                    )
                    .scalars()
                    .all()
                ),
            )
            natural_broad = cast(
                list[str],
                list(
                    db.execute(
                        text(
                            "EXPLAIN (ANALYZE, BUFFERS) "
                            "SELECT id, title FROM memory_items "
                            "WHERE user_id = :uid AND status = 'active' "
                            "AND confirmation_status = 'confirmed' "
                            "AND search_vector @@ "
                            "to_tsquery('english', 'kubernetes | prometheus | telemetry') "
                            "ORDER BY ts_rank_cd(search_vector, "
                            "to_tsquery('english', 'kubernetes | prometheus | telemetry')) DESC, "
                            "updated_at DESC LIMIT 50"
                        ),
                        {"uid": alice.id},
                    )
                    .scalars()
                    .all()
                ),
            )
            db.rollback()
            explain_lines = {
                "natural_selective": natural_selective,
                "natural_broad": natural_broad,
            }

    selective_uses_gin = any(
        "ix_memory_items_search_vector" in line
        for line in explain_lines["natural_selective"]
    )
    broad_uses_gin = any(
        "ix_memory_items_search_vector" in line
        for line in explain_lines["natural_broad"]
    )
    report = {
        "scales": scale_results,
        "explain_10k": explain_lines,
        "planner_observations": {
            "selective_used_gin_index": selective_uses_gin,
            "broad_used_gin_index": broad_uses_gin,
            "note": (
                "At 10k rows (~700 heap pages) for a single user, PostgreSQL's cost planner "
                "may legitimately pick either Bitmap Index Scan on ix_memory_items_search_vector "
                "or Seq Scan; both are preserved without forcing enable_seqscan=off."
            ),
        },
        "pool_checked_out_after": getattr(eval_pg_engine.pool, "checkedout", lambda: 0)(),
    }
    write_json_report(SCRATCH_REPORT_DIR / "phase5f_performance_metrics.json", report)

    # Sanity SLO assertions on local Docker Postgres 16 (correctness + latency, no forced plans)
    last = scale_results[-1]
    assert last["retrieval_p95_ms"] < 40.0, last
    assert last["context_p95_ms"] < 750.0, last
    assert last["list_p95_ms"] < 60.0, last
    assert any("Execution Time:" in line for line in explain_lines["natural_selective"])
    assert any("Execution Time:" in line for line in explain_lines["natural_broad"])

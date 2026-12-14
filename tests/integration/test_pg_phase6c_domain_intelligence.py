"""PostgreSQL 16 integration & performance tests for Phase 6C Domain Intelligence."""

from __future__ import annotations

import hashlib
import time

import pytest
from app.core.security import hash_password
from app.db.models import (
    Goal,
    GoalMilestone,
    MemoryItem,
    Project,
    ProjectContext,
    ProjectDecision,
    Task,
    User,
)
from app.db.session import create_db_engine, create_session_factory
from app.services.domain_intelligence import get_domain_service, list_domains_overview


@pytest.mark.postgres
def test_pg_phase6c_domain_isolation_and_bounded_performance(pg_clean_db: str) -> None:
    """Verify PG 16 domain isolation, memory filtering, and bounded query latency."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    db = factory()
    try:
        alice = User(
            email="pg6c-alice@example.com",
            display_name="Alice 6C",
            password_hash=hash_password("Pg6cPass!123"),
        )
        bob = User(
            email="pg6c-bob@example.com",
            display_name="Bob 6C",
            password_hash=hash_password("Pg6cPass!123"),
        )
        db.add_all([alice, bob])
        db.flush()

        for i in range(4):
            dom = ("career", "learning", "projects", "personal")[i]
            g = Goal(user_id=alice.id, title=f"Alice {dom} Goal", category=dom)
            db.add(g)
            db.flush()
            p = Project(user_id=alice.id, goal_id=g.id, name=f"Alice {dom} Project")
            db.add(p)
            db.flush()
            db.add(
                ProjectContext(
                    user_id=alice.id,
                    project_id=p.id,
                    technology_stack_json=["Python", "PostgreSQL"],
                )
            )
            db.add(
                ProjectDecision(
                    user_id=alice.id,
                    project_id=p.id,
                    title=f"{dom} Decision",
                    description="Verified decision.",
                    rationale="Auditability.",
                )
            )
            db.add(
                GoalMilestone(
                    user_id=alice.id,
                    goal_id=g.id,
                    title=f"{dom} Milestone",
                    status="pending",
                    position=0,
                )
            )
            db.add(Task(user_id=alice.id, goal_id=g.id, project_id=p.id, title=f"{dom} Task"))

        # Unlinked task must stay unclassified
        db.add(Task(user_id=alice.id, title="PG Unlinked Task", status="pending"))

        # Seed 40 confirmed memories + 10 unconfirmed + Bob's 10 memories
        for idx in range(40):
            db.add(
                MemoryItem(
                    user_id=alice.id,
                    category="semantic",
                    title=f"Alice Memory {idx}",
                    content=f"Project career learning note {idx}",
                    content_hash=hashlib.sha256(f"alice-{idx}".encode()).hexdigest(),
                    provenance_type="user_stated",
                    confirmation_status="confirmed",
                    status="active",
                )
            )
        for idx in range(10):
            db.add(
                MemoryItem(
                    user_id=alice.id,
                    category="semantic",
                    title=f"Alice Pending {idx}",
                    content="Unconfirmed note",
                    content_hash=hashlib.sha256(f"pending-{idx}".encode()).hexdigest(),
                    provenance_type="ai_inferred",
                    confirmation_status="unconfirmed",
                    status="active",
                )
            )
            db.add(
                MemoryItem(
                    user_id=bob.id,
                    category="semantic",
                    title=f"Bob Secret {idx}",
                    content="Bob private memory",
                    content_hash=hashlib.sha256(f"bob-{idx}".encode()).hexdigest(),
                    provenance_type="user_stated",
                    confirmation_status="confirmed",
                    status="active",
                )
            )
        db.commit()

        t0 = time.perf_counter()
        overview = list_domains_overview(db, user=alice, max_items=10)
        overview_ms = (time.perf_counter() - t0) * 1000.0
        assert overview.unclassified_counts.task_count >= 1
        assert len(overview.domains) == 4
        assert overview_ms < 1500.0

        t1 = time.perf_counter()
        proj_ctx = get_domain_service("projects").build_context(
            db, user=alice, max_items=10, max_serialized_bytes=32768
        )
        ctx_ms = (time.perf_counter() - t1) * 1000.0
        assert proj_ctx.domain == "projects"
        assert len(proj_ctx.memories) <= 10
        assert all("Bob Secret" not in m.title for m in proj_ctx.memories)
        assert all("Alice Pending" not in m.title for m in proj_ctx.memories)
        assert ctx_ms < 1000.0
    finally:
        db.close()
        engine.dispose()

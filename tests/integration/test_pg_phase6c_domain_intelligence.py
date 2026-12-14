"""PostgreSQL 16 integration & performance tests for Phase 6C Domain Intelligence."""

from __future__ import annotations

import hashlib
import time
from datetime import UTC, datetime, timedelta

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


@pytest.mark.postgres
def test_pg_phase6c3_domain_scoped_search_prevents_crowding(pg_clean_db: str) -> None:
    """6C.3: 60 newer project memories matching q='database' must not crowd out 3 career ones."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    db = factory()
    try:
        alice = User(
            email="pg6c3-alice@example.com",
            display_name="Alice 6C3",
            password_hash=hash_password("Pg6c3Pass!123"),
        )
        bob = User(
            email="pg6c3-bob@example.com",
            display_name="Bob 6C3",
            password_hash=hash_password("Pg6c3Pass!123"),
        )
        db.add_all([alice, bob])
        db.flush()

        g_car = Goal(user_id=alice.id, title="Career Growth", category="career")
        g_proj = Goal(user_id=alice.id, title="Engineering Infra", category="projects")
        g_bob = Goal(user_id=bob.id, title="Bob Career", category="career")
        db.add_all([g_car, g_proj, g_bob])
        db.flush()

        p_car = Project(user_id=alice.id, goal_id=g_car.id, name="Career Portfolio")
        db.add(p_car)
        db.flush()

        # 3 relevant career memories (2 via goal, 1 via project) older than project memories
        older_ts = datetime.now(UTC) - timedelta(days=5)
        for idx in range(2):
            db.add(
                MemoryItem(
                    user_id=alice.id,
                    goal_id=g_car.id,
                    category="semantic",
                    title=f"Career Goal DB {idx}",
                    content="database internals and SQL tuning for career",
                    content_hash=hashlib.sha256(f"car-g-{idx}".encode()).hexdigest(),
                    provenance_type="user_stated",
                    confirmation_status="confirmed",
                    status="active",
                    updated_at=older_ts,
                )
            )
        db.add(
            MemoryItem(
                user_id=alice.id,
                project_id=p_car.id,
                category="semantic",
                title="Career Project DB",
                content="database migration portfolio project",
                content_hash=hashlib.sha256(b"car-p-0").hexdigest(),
                provenance_type="user_stated",
                confirmation_status="confirmed",
                status="active",
                updated_at=older_ts,
            )
        )

        # 60 newer project memories all matching 'database'
        for idx in range(60):
            db.add(
                MemoryItem(
                    user_id=alice.id,
                    goal_id=g_proj.id,
                    category="semantic",
                    title=f"Project DB {idx}",
                    content="database sharding and replication benchmark",
                    content_hash=hashlib.sha256(f"proj-db-{idx}".encode()).hexdigest(),
                    provenance_type="user_stated",
                    confirmation_status="confirmed",
                    status="active",
                )
            )

        # Unclassified, expired, archived, unconfirmed, and foreign memories matching 'database'
        db.add_all(
            [
                MemoryItem(
                    user_id=alice.id,
                    category="semantic",
                    title="Unlinked DB",
                    content="database unlinked note",
                    content_hash=hashlib.sha256(b"unlinked-db").hexdigest(),
                    provenance_type="user_stated",
                    confirmation_status="confirmed",
                    status="active",
                ),
                MemoryItem(
                    user_id=alice.id,
                    goal_id=g_car.id,
                    category="semantic",
                    title="Expired Career DB",
                    content="database expired note",
                    content_hash=hashlib.sha256(b"exp-db").hexdigest(),
                    provenance_type="user_stated",
                    confirmation_status="confirmed",
                    status="active",
                    expires_at=datetime.now(UTC) - timedelta(days=1),
                ),
                MemoryItem(
                    user_id=alice.id,
                    goal_id=g_car.id,
                    category="semantic",
                    title="Archived Career DB",
                    content="database archived note",
                    content_hash=hashlib.sha256(b"arch-db").hexdigest(),
                    provenance_type="user_stated",
                    confirmation_status="confirmed",
                    status="archived",
                ),
                MemoryItem(
                    user_id=alice.id,
                    goal_id=g_car.id,
                    category="semantic",
                    title="Unconfirmed Career DB",
                    content="database unconfirmed note",
                    content_hash=hashlib.sha256(b"unconf-db").hexdigest(),
                    provenance_type="ai_inferred",
                    confirmation_status="unconfirmed",
                    status="active",
                ),
                MemoryItem(
                    user_id=bob.id,
                    goal_id=g_bob.id,
                    category="semantic",
                    title="Bob Career DB",
                    content="database bob secret",
                    content_hash=hashlib.sha256(b"bob-db").hexdigest(),
                    provenance_type="user_stated",
                    confirmation_status="confirmed",
                    status="active",
                ),
            ]
        )
        db.commit()

        # Query path: all 3 career memories returned despite 60 newer matching project memories
        q_res = get_domain_service("career").build_context(
            db, user=alice, query="database", max_items=10
        )
        q_titles = [m.title for m in q_res.memories]
        assert len(q_titles) == 3
        assert len({m.id for m in q_res.memories}) == 3
        assert set(q_titles) == {"Career Goal DB 0", "Career Goal DB 1", "Career Project DB"}

        # No-query path: same 3 career memories returned
        nq_res = get_domain_service("career").build_context(db, user=alice, max_items=10)
        assert {m.title for m in nq_res.memories} == {
            "Career Goal DB 0",
            "Career Goal DB 1",
            "Career Project DB",
        }

        # Result limit respected deterministically
        lim1 = get_domain_service("career").build_context(
            db, user=alice, query="database", max_items=2
        )
        lim2 = get_domain_service("career").build_context(
            db, user=alice, query="database", max_items=2
        )
        assert len(lim1.memories) == 2
        assert [m.id for m in lim1.memories] == [m.id for m in lim2.memories]
    finally:
        db.close()
        engine.dispose()

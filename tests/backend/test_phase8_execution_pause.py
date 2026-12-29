"""Tests for Phase 8.3 global execution pause operational safety control."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from app.core.security import hash_password
from app.db.base import Base
from app.db.models import (
    AuditEvent,
    Goal,
    GoalMilestone,
    PlanningPlan,
    PlanningPlanItem,
    Task,
    User,
)
from app.services.planning_context import build_planning_context
from app.services.planning_execution_errors import ExecutionConflictError
from app.services.planning_execution_prep import (
    cancel_execution_batch,
    prepare_execution_batch,
)
from app.services.planning_execution_runner import (
    claim_next_ready_item,
    finish_dispatched_item,
    run_execution_chunk,
    start_dispatched_item,
)
from app.services.planning_service import _lock_input_fence
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool


def _make_sqlite_factory() -> sessionmaker[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def test_execution_pause_requires_auth(client: TestClient) -> None:
    assert client.get("/api/v1/system/execution-pause").status_code == 401


def test_execution_pause_api_auth_csrf_and_audit(
    auth_client: tuple[TestClient, str],
) -> None:
    authed, csrf = auth_client

    # Default is unpaused
    init_resp = authed.get("/api/v1/system/execution-pause")
    assert init_resp.status_code == 200
    assert init_resp.json()["paused"] is False

    # Missing CSRF rejected
    no_csrf = authed.post("/api/v1/system/execution-pause", json={"paused": True})
    assert no_csrf.status_code == 403

    # Pause with CSRF
    pause_resp = authed.post(
        "/api/v1/system/execution-pause",
        json={"paused": True, "reason": "Incident drill"},
        headers={"X-CSRF-Token": csrf},
    )
    assert pause_resp.status_code == 200
    assert pause_resp.json()["paused"] is True
    assert pause_resp.json()["reason"] == "Incident drill"

    # Resume
    resume_resp = authed.post(
        "/api/v1/system/execution-pause",
        json={"paused": False},
        headers={"X-CSRF-Token": csrf},
    )
    assert resume_resp.status_code == 200
    assert resume_resp.json()["paused"] is False
    assert resume_resp.json()["reason"] is None

    activity = authed.get("/api/v1/activity").json()
    events = [e["event_type"] for e in activity["items"]]
    assert "system.execution_paused" in events
    assert "system.execution_resumed" in events


def test_execution_pause_blocks_new_prep_claim_and_dispatch_but_allows_finish_and_cancel() -> None:
    factory = _make_sqlite_factory()
    with factory() as db:
        user = User(
            id=uuid.uuid4(),
            email="pause-owner@example.com",
            display_name="Pause Owner",
            password_hash=hash_password("StrongPass123!"),
            preferences_json={},
        )
        db.add(user)
        db.flush()
        goal = Goal(id=uuid.uuid4(), user_id=user.id, title="Goal")
        db.add(goal)
        db.flush()
        ms = GoalMilestone(id=uuid.uuid4(), goal_id=goal.id, user_id=user.id, title="MS")
        task = Task(id=uuid.uuid4(), user_id=user.id, goal_id=goal.id, title="Task")
        db.add_all([ms, task])
        db.flush()

        ctx = build_planning_context(
            db, user=user, horizon="daily", start_date=date.today(), end_date=date.today()
        )
        plan = PlanningPlan(
            id=uuid.uuid4(),
            user_id=user.id,
            horizon="daily",
            start_date=date.today(),
            end_date=date.today(),
            status="APPROVED",
            plan_version=1,
            source_state_hash=ctx.source_state_hash,
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
        db.add(plan)
        db.flush()
        pi = PlanningPlanItem(
            id=uuid.uuid4(),
            plan_id=plan.id,
            user_id=user.id,
            task_id=task.id,
            task_title="Task",
            milestone_id=ms.id,
            goal_id=goal.id,
            domain="personal",
            bucket="must_do",
            rank_position=1,
            priority_score=90.0,
        )
        db.add(pi)
        _lock_input_fence(db, user_id=user.id)

        # Prepare batch and dispatch item 1 while unpaused
        batch = prepare_execution_batch(
            db, user=user, proposal_id=plan.id, idempotency_key="pause-b1"
        )
        db.commit()

    tok = uuid.uuid4()
    item_id = claim_next_ready_item(
        factory, user=user, batch_id=batch.id, chunk_token=tok, runner_id="r1"
    )
    assert item_id is not None
    dispatch = start_dispatched_item(
        factory, user=user, batch_id=batch.id, item_id=item_id, chunk_token=tok, runner_id="r1"
    )

    # Enable global pause
    with factory() as db:
        u_row = db.get(User, user.id)
        assert u_row is not None
        u_row.preferences_json = {"execution_paused": True}
        db.commit()

        # New batch preparation blocked
        with pytest.raises(ExecutionConflictError, match="paused"):
            prepare_execution_batch(
                db, user=u_row, proposal_id=plan.id, idempotency_key="pause-b2"
            )

    # New claim and dispatch blocked
    with pytest.raises(ExecutionConflictError, match="paused"):
        claim_next_ready_item(
            factory, user=user, batch_id=batch.id, chunk_token=tok, runner_id="r1"
        )
    with pytest.raises(ExecutionConflictError, match="paused"):
        start_dispatched_item(
            factory, user=user, batch_id=batch.id, item_id=item_id, chunk_token=tok, runner_id="r1"
        )

    # In-flight finish_dispatched_item STILL succeeds while paused
    fin = finish_dispatched_item(
        factory,
        user=user,
        batch_id=batch.id,
        dispatch=dispatch,
        chunk_token=tok,
        runner_id="r1",
        tool_output={
            "tool": "research.mock_search",
            "mock": True,
            "query": "",
            "results": [{"title": "T", "snippet": "S"}],
        },
        tool_error=None,
    )
    assert fin == "verified"

    # Cancel still works while paused
    with factory() as db:
        cancelled = cancel_execution_batch(db, user=user, batch_id=batch.id)
        db.commit()
        assert cancelled.status == "PARTIAL_SUCCESS"

    # Resume and verify chunk runner works again
    with factory() as db:
        u_row = db.get(User, user.id)
        assert u_row is not None
        u_row.preferences_json = {"execution_paused": False}
        db.commit()
        assert db.scalar(select(AuditEvent.id)) is not None

    # After resuming, pause check no longer blocks (normal terminal batch state check runs)
    with pytest.raises(ExecutionConflictError, match="PARTIAL_SUCCESS"):
        run_execution_chunk(factory, user=user, batch_id=batch.id, runner_id="r1")

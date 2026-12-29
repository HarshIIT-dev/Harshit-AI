"""Tests for Phase 8.5 owner-configurable execution and token budgets."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from app.core.security import hash_password
from app.db.base import Base
from app.db.models import (
    Goal,
    GoalMilestone,
    PlanningPlan,
    PlanningPlanItem,
    Task,
    User,
)
from app.services.planning_context import build_planning_context
from app.services.planning_execution_errors import ExecutionValidationError
from app.services.planning_execution_prep import prepare_execution_batch
from app.services.planning_execution_runner import run_execution_chunk
from app.services.planning_service import _lock_input_fence
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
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


def test_budgets_requires_auth(client: TestClient) -> None:
    assert client.get("/api/v1/system/budgets").status_code == 401


def test_budgets_api_validation_csrf_and_audit(
    auth_client: tuple[TestClient, str],
) -> None:
    authed, csrf = auth_client

    init_resp = authed.get("/api/v1/system/budgets")
    assert init_resp.status_code == 200
    assert init_resp.json() == {
        "max_batch_items": 50,
        "max_chunk_items": 10,
        "daily_token_budget": None,
    }

    assert (
        authed.post(
            "/api/v1/system/budgets",
            json={"max_batch_items": 5, "max_chunk_items": 2, "daily_token_budget": 1000},
        ).status_code
        == 403
    )

    for bad_payload in (
        {"max_batch_items": 0, "max_chunk_items": 2},
        {"max_batch_items": 51, "max_chunk_items": 2},
        {"max_batch_items": 5, "max_chunk_items": 0},
        {"max_batch_items": 5, "max_chunk_items": 11},
        {"max_batch_items": 5, "max_chunk_items": 2, "daily_token_budget": 50},
    ):
        assert (
            authed.post(
                "/api/v1/system/budgets",
                json=bad_payload,
                headers={"X-CSRF-Token": csrf},
            ).status_code
            == 422
        )

    upd = authed.post(
        "/api/v1/system/budgets",
        json={"max_batch_items": 5, "max_chunk_items": 2, "daily_token_budget": 5000},
        headers={"X-CSRF-Token": csrf},
    )
    assert upd.status_code == 200
    assert upd.json() == {
        "max_batch_items": 5,
        "max_chunk_items": 2,
        "daily_token_budget": 5000,
    }

    events = [e["event_type"] for e in authed.get("/api/v1/activity").json()["items"]]
    assert "system.budgets_updated" in events


def test_budgets_enforce_batch_and_chunk_caps() -> None:
    factory = _make_sqlite_factory()
    with factory() as db:
        user = User(
            id=uuid.uuid4(),
            email="budget-owner@example.com",
            display_name="Budget Owner",
            password_hash=hash_password("StrongPass123!"),
            preferences_json={
                "budgets": {"max_batch_items": 1, "max_chunk_items": 1, "daily_token_budget": 1000}
            },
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
        for idx in range(2):
            db.add(
                PlanningPlanItem(
                    id=uuid.uuid4(),
                    plan_id=plan.id,
                    user_id=user.id,
                    task_id=task.id,
                    task_title=f"Task {idx + 1}",
                    milestone_id=ms.id,
                    goal_id=goal.id,
                    domain="personal",
                    bucket="must_do",
                    rank_position=idx + 1,
                    priority_score=90.0 - idx,
                )
            )
        _lock_input_fence(db, user_id=user.id)
        db.commit()

        # 2-item plan exceeds owner max_batch_items=1
        with pytest.raises(ExecutionValidationError, match="exceeding bound 1"):
            prepare_execution_batch(db, user=user, proposal_id=plan.id, idempotency_key="bcap-1")

        # Raise batch cap to 2, keep chunk cap at 1
        u_row = db.get(User, user.id)
        assert u_row is not None
        u_row.preferences_json = {"budgets": {"max_batch_items": 2, "max_chunk_items": 1}}
        db.commit()

        batch = prepare_execution_batch(
            db, user=u_row, proposal_id=plan.id, idempotency_key="bcap-2"
        )
        db.commit()

    # Chunk of 2 exceeds owner max_chunk_items=1
    with pytest.raises(ExecutionValidationError, match="exceeds owner chunk budget"):
        run_execution_chunk(factory, user=user, batch_id=batch.id, runner_id="r-cap", max_items=2)

    # Chunk of 1 succeeds
    res = run_execution_chunk(factory, user=user, batch_id=batch.id, runner_id="r-cap", max_items=1)
    assert res.processed_in_chunk == 1

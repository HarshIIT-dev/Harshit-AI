"""Tests for Phase 8.4 per-tool disable operational safety controls."""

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
from app.services.planning_execution_errors import (
    ExecutionAuthorizationError,
    ExecutionStepSpec,
)
from app.services.planning_execution_prep import prepare_execution_batch
from app.services.planning_execution_runner import (
    claim_next_ready_item,
    start_dispatched_item,
)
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


def test_tool_controls_requires_auth(client: TestClient) -> None:
    assert client.get("/api/v1/system/tool-controls").status_code == 401


def test_tool_controls_api_validation_csrf_and_audit(
    auth_client: tuple[TestClient, str],
) -> None:
    authed, csrf = auth_client

    init_resp = authed.get("/api/v1/system/tool-controls")
    assert init_resp.status_code == 200
    tools = {row["tool_name"]: row["enabled"] for row in init_resp.json()}
    assert tools["research.mock_search"] is True

    # Missing CSRF rejected
    assert (
        authed.post(
            "/api/v1/system/tool-controls",
            json={"tool_name": "research.mock_search", "enabled": False},
        ).status_code
        == 403
    )

    # Unknown tool rejected
    assert (
        authed.post(
            "/api/v1/system/tool-controls",
            json={"tool_name": "shell.exec", "enabled": False},
            headers={"X-CSRF-Token": csrf},
        ).status_code
        == 400
    )

    # Disable & re-enable
    dis_resp = authed.post(
        "/api/v1/system/tool-controls",
        json={"tool_name": "research.mock_search", "enabled": False},
        headers={"X-CSRF-Token": csrf},
    )
    assert dis_resp.status_code == 200
    assert {r["tool_name"]: r["enabled"] for r in dis_resp.json()}["research.mock_search"] is False

    en_resp = authed.post(
        "/api/v1/system/tool-controls",
        json={"tool_name": "research.mock_search", "enabled": True},
        headers={"X-CSRF-Token": csrf},
    )
    assert en_resp.status_code == 200
    assert {r["tool_name"]: r["enabled"] for r in en_resp.json()}["research.mock_search"] is True

    events = [e["event_type"] for e in authed.get("/api/v1/activity").json()["items"]]
    assert "system.tool_disabled" in events
    assert "system.tool_enabled" in events


def test_disabled_tool_blocks_prepare_and_mid_flight_tx4a_dispatch() -> None:
    factory = _make_sqlite_factory()
    with factory() as db:
        user = User(
            id=uuid.uuid4(),
            email="tool-ctl@example.com",
            display_name="Tool Owner",
            password_hash=hash_password("StrongPass123!"),
            preferences_json={"disabled_tools": ["workspace.mock_list"]},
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
        pi_disabled = PlanningPlanItem(
            id=uuid.uuid4(),
            plan_id=plan.id,
            user_id=user.id,
            task_id=task.id,
            task_title="Disabled tool task",
            milestone_id=ms.id,
            goal_id=goal.id,
            domain="personal",
            bucket="must_do",
            rank_position=1,
            priority_score=90.0,
        )
        pi_enabled = PlanningPlanItem(
            id=uuid.uuid4(),
            plan_id=plan.id,
            user_id=user.id,
            task_id=task.id,
            task_title="Enabled tool task",
            milestone_id=ms.id,
            goal_id=goal.id,
            domain="personal",
            bucket="must_do",
            rank_position=2,
            priority_score=80.0,
        )
        db.add_all([pi_disabled, pi_enabled])
        _lock_input_fence(db, user_id=user.id)

        batch = prepare_execution_batch(
            db,
            user=user,
            proposal_id=plan.id,
            idempotency_key="tool-ctl-1",
            item_specs={
                pi_disabled.id: ExecutionStepSpec(
                    tool_name="workspace.mock_list",
                    required_capability="workspace.read",
                    risk_class="A0",
                ),
                pi_enabled.id: ExecutionStepSpec(tool_name="research.mock_search"),
            },
        )
        db.commit()
        assert batch.blocked_items == 1
        assert batch.eligible_items == 1

    # Now disable research.mock_search after batch preparation -> Tx4a_start fails closed
    tok = uuid.uuid4()
    item_id = claim_next_ready_item(
        factory, user=user, batch_id=batch.id, chunk_token=tok, runner_id="r-tc"
    )
    assert item_id is not None

    with factory() as db:
        u_row = db.get(User, user.id)
        assert u_row is not None
        u_row.preferences_json = {"disabled_tools": ["workspace.mock_list", "research.mock_search"]}
        db.commit()

    with pytest.raises(ExecutionAuthorizationError, match="disabled by owner safety control"):
        start_dispatched_item(
            factory, user=user, batch_id=batch.id, item_id=item_id, chunk_token=tok, runner_id="r-tc"
        )

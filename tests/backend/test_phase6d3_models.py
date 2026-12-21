"""Focused ORM model tests for Phase 6D.3 Stage 1 database foundation."""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from app.core.security import hash_password
from app.db.base import Base
from app.db.models import (
    PlanningExecutionBatch,
    PlanningExecutionItem,
    PlanningExecutionResolution,
    PlanningPlan,
    PlanningPlanItem,
    User,
    Workflow,
)
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session


def _make_sqlite_session() -> Session:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    return Session(engine)


def _seed_plan_and_item(db: Session) -> tuple[User, PlanningPlan, PlanningPlanItem, Workflow]:
    user = User(
        id=uuid.uuid4(),
        email=f"owner-{uuid.uuid4().hex[:8]}@example.com",
        display_name="Owner",
        password_hash=hash_password("StrongPass123!"),
    )
    db.add(user)
    db.flush()

    now = datetime.now(UTC)
    plan = PlanningPlan(
        id=uuid.uuid4(),
        user_id=user.id,
        horizon="daily",
        start_date=date.today(),
        end_date=date.today(),
        status="APPROVED",
        plan_version=1,
        source_state_hash="a" * 64,
        expires_at=now + timedelta(days=1),
    )
    db.add(plan)
    db.flush()

    plan_item = PlanningPlanItem(
        id=uuid.uuid4(),
        plan_id=plan.id,
        user_id=user.id,
        domain="personal",
        bucket="must_do",
        rank_position=1,
        priority_score=90.0,
    )
    workflow = Workflow(
        id=uuid.uuid4(),
        user_id=user.id,
        original_request="Run task",
        state="CREATED",
    )
    db.add_all([plan_item, workflow])
    db.flush()
    return user, plan, plan_item, workflow


def test_phase6d3_orm_models_create_valid_records() -> None:
    db = _make_sqlite_session()
    user, plan, plan_item, workflow = _seed_plan_and_item(db)
    now = datetime.now(UTC)

    batch = PlanningExecutionBatch(
        id=uuid.uuid4(),
        user_id=user.id,
        planning_plan_id=plan.id,
        planning_plan_version=1,
        source_state_hash=plan.source_state_hash,
        status="RUNNING",
        active_chunk_token=uuid.uuid4(),
        chunk_owner_id="runner-1:req-1",
        chunk_lease_acquired_at=now,
        chunk_lease_expires_at=now + timedelta(seconds=60),
        idempotency_key=f"batch-{uuid.uuid4().hex}",
        total_items=1,
        eligible_items=1,
        blocked_items=0,
    )
    item = PlanningExecutionItem(
        id=uuid.uuid4(),
        user_id=user.id,
        batch_id=batch.id,
        planning_plan_id=plan.id,
        planning_plan_item_id=plan_item.id,
        workflow_id=workflow.id,
        execution_status="PENDING_ELIGIBILITY",
        execution_outcome="NOT_STARTED",
        verification_outcome="NOT_RUN",
        retry_eligible=False,
        attempt_number=1,
        idempotency_key=f"item-{uuid.uuid4().hex}",
    )
    resolution = PlanningExecutionResolution(
        id=uuid.uuid4(),
        user_id=user.id,
        execution_item_id=item.id,
        sequence_number=1,
        resolution_outcome="STILL_UNKNOWN",
        evidence_type="inspection",
        proof_ref="inspection:1",
        evidence_json={"note": "pending"},
        actor_id=user.id,
    )
    db.add_all([batch, item, resolution])
    db.commit()

    loaded = db.get(PlanningExecutionBatch, batch.id)
    assert loaded is not None
    assert len(loaded.items) == 1
    assert len(loaded.items[0].resolutions) == 1


def test_phase6d3_orm_lease_and_retry_safety_checks() -> None:
    db = _make_sqlite_session()
    user, plan, plan_item, _ = _seed_plan_and_item(db)

    bad_batch = PlanningExecutionBatch(
        id=uuid.uuid4(),
        user_id=user.id,
        planning_plan_id=plan.id,
        planning_plan_version=1,
        source_state_hash=plan.source_state_hash,
        status="PARTIAL_SUCCESS",
        active_chunk_token=uuid.uuid4(),
        chunk_owner_id="runner-1",
        chunk_lease_acquired_at=datetime.now(UTC),
        chunk_lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
        idempotency_key=f"bad-batch-{uuid.uuid4().hex}",
        total_items=1,
        eligible_items=1,
        blocked_items=0,
    )
    db.add(bad_batch)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

    good_batch = PlanningExecutionBatch(
        id=uuid.uuid4(),
        user_id=user.id,
        planning_plan_id=plan.id,
        planning_plan_version=1,
        source_state_hash=plan.source_state_hash,
        status="AUTHORIZED",
        idempotency_key=f"good-batch-{uuid.uuid4().hex}",
        total_items=1,
        eligible_items=1,
        blocked_items=0,
    )
    bad_item = PlanningExecutionItem(
        id=uuid.uuid4(),
        user_id=user.id,
        batch_id=good_batch.id,
        planning_plan_id=plan.id,
        planning_plan_item_id=plan_item.id,
        execution_status="OUTCOME_UNCERTAIN",
        execution_outcome="UNCERTAIN",
        verification_outcome="NOT_RUN",
        retry_eligible=True,
        attempt_number=1,
        idempotency_key=f"bad-item-{uuid.uuid4().hex}",
    )
    db.add_all([good_batch, bad_item])
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

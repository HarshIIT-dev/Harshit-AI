"""PostgreSQL 16 regression tests for Phase 6D.2.3 deterministic supersession ordering."""

from __future__ import annotations

import threading
import uuid
from datetime import date
from typing import Any

import pytest
from app.core.security import hash_password
from app.db.models import Goal, PlanningPlan, Task, User
from app.db.session import create_db_engine, create_session_factory
from app.schemas.planning import CapacitySettingsUpdateRequest, PlanningProposalGenerateRequest
from app.services import planning_service
from app.services.planning_service import (
    approve_planning_proposal,
    generate_planning_proposal,
    upsert_capacity_settings,
)
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError


def _create_seeded_user(db: Any, *, prefix: str) -> User:
    user = User(
        email=f"{prefix}_{uuid.uuid4().hex[:6]}@example.com",
        display_name=prefix,
        password_hash=hash_password("Pg6d23!1234"),
        role="owner",
        status="active",
    )
    db.add(user)
    db.flush()
    upsert_capacity_settings(
        db,
        user_id=user.id,
        payload=CapacitySettingsUpdateRequest(weekday_capacity_hours=8.0, buffer_ratio=0.0),
    )
    goal = Goal(user_id=user.id, title="Goal", category="career", priority="high")
    db.add(goal)
    db.flush()
    db.add(
        Task(
            user_id=user.id,
            goal_id=goal.id,
            title="Task 1",
            priority="high",
            estimated_effort_hours=2.0,
        )
    )
    db.flush()
    return user


def _reassign_proposal_id(db: Any, *, old_id: uuid.UUID, new_id: uuid.UUID) -> None:
    """Reassign a READY_FOR_REVIEW proposal's PK deterministically before approval."""
    plan = db.get(PlanningPlan, old_id)
    assert plan is not None
    assert plan.status == "READY_FOR_REVIEW"
    # Copy-free PK update is allowed while plan is still READY_FOR_REVIEW
    db.execute(
        text("UPDATE planning_plan_items SET plan_id = :new_id WHERE plan_id = :old_id")
        if False
        else text("SELECT 1")
    )
    # Create clone with desired PK? Instead, update items + plan inside deferred/new row:
    clone = PlanningPlan(
        id=new_id,
        user_id=plan.user_id,
        horizon=plan.horizon,
        scope_domain=plan.scope_domain,
        scope_goal_id=plan.scope_goal_id,
        start_date=plan.start_date,
        end_date=plan.end_date,
        status=plan.status,
        plan_version=plan.plan_version,
        supersedes_plan_id=plan.supersedes_plan_id,
        source_state_hash=plan.source_state_hash,
        scoring_model_version=plan.scoring_model_version,
        capacity_snapshot_json=plan.capacity_snapshot_json,
        capacity_summary_json=plan.capacity_summary_json,
        cross_domain_summary_json=plan.cross_domain_summary_json,
        ai_advisory_json=plan.ai_advisory_json,
        missing_information_json=plan.missing_information_json,
        metadata_json=plan.metadata_json,
        expires_at=plan.expires_at,
    )
    db.add(clone)
    db.flush()
    db.execute(
        text("UPDATE planning_plan_items SET plan_id = :new_id WHERE plan_id = :old_id"),
        {"new_id": new_id, "old_id": old_id},
    )
    db.execute(text("DELETE FROM planning_plans WHERE id = :old_id"), {"old_id": old_id})
    db.flush()


@pytest.mark.postgres
@pytest.mark.parametrize("replacement_sorts_before", [True, False])
def test_pg_phase6d23_supersession_succeeds_for_both_pk_orderings(
    pg_clean_db: str,
    replacement_sorts_before: bool,
) -> None:
    """Verify replacement succeeds on PG16 whether replacement.id < prior.id or > prior.id."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    target_date = date(2026, 12, 22)

    low_id = uuid.UUID("00000000-0000-4000-8000-000000000001")
    high_id = uuid.UUID("ffffffff-ffff-4000-8000-ffffffffffff")
    # Use a unique prefix per parametrized run since pg_clean_db shares schema across tests
    if replacement_sorts_before:
        existing_id = uuid.UUID("eeeeeeee-0000-4000-8000-000000000001")
        replacement_id = uuid.UUID("00000001-0000-4000-8000-000000000001")
    else:
        existing_id = low_id
        replacement_id = high_id

    db = factory()
    try:
        user = _create_seeded_user(db, prefix=f"ord_{replacement_sorts_before}")
        p_existing = generate_planning_proposal(
            db,
            user=user,
            payload=PlanningProposalGenerateRequest(horizon="daily", start_date=target_date),
        )
        p_replacement = generate_planning_proposal(
            db,
            user=user,
            payload=PlanningProposalGenerateRequest(horizon="daily", start_date=target_date),
        )
        _reassign_proposal_id(db, old_id=p_existing.id, new_id=existing_id)
        _reassign_proposal_id(db, old_id=p_replacement.id, new_id=replacement_id)
        db.commit()

        user_ref = db.get(User, user.id)
        assert user_ref is not None
        first_res = approve_planning_proposal(
            db, user=user_ref, proposal_id=existing_id, expected_version=1
        )
        db.commit()
        assert first_res.status == "APPROVED"

        # Now supersede existing_id with replacement_id in a fresh session
        db.expire_all()
        second_res = approve_planning_proposal(
            db,
            user=user_ref,
            proposal_id=replacement_id,
            expected_version=1,
            note="Superseding with deterministic PK ordering",
        )
        db.commit()
        assert second_res.status == "APPROVED"
        assert second_res.supersedes_plan_id == existing_id

        # Idempotent re-approval preserves APPROVED state
        idem_res = approve_planning_proposal(
            db, user=user_ref, proposal_id=replacement_id, expected_version=1
        )
        db.commit()
        assert idem_res.status == "APPROVED"

        # Exactly one APPROVED plan in scope; previous plan is SUPERSEDED
        approved_cnt = db.scalar(
            select(func.count())
            .select_from(PlanningPlan)
            .where(PlanningPlan.user_id == user.id, PlanningPlan.status == "APPROVED")
        )
        assert approved_cnt == 1

        db.expire_all()
        old_plan = db.get(PlanningPlan, existing_id)
        new_plan = db.get(PlanningPlan, replacement_id)
        assert old_plan is not None and old_plan.status == "SUPERSEDED"
        assert new_plan is not None and new_plan.status == "APPROVED"

        # Historical immutability still enforced on both SUPERSEDED and APPROVED
        for pid in (existing_id, replacement_id):
            with pytest.raises(IntegrityError) as exc_del:
                db.execute(text("DELETE FROM planning_plans WHERE id = :pid"), {"pid": pid})
                db.commit()
            assert getattr(exc_del.value.orig, "sqlstate", None) == "23514"
            db.rollback()
    finally:
        db.close()


@pytest.mark.postgres
def test_pg_phase6d23_failed_replacement_rolls_back_and_concurrent_replacements(
    pg_clean_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify atomic rollback on replacement failure and safe concurrent replacements."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    target_date = date(2026, 12, 23)

    db = factory()
    try:
        user = _create_seeded_user(db, prefix="rb_conc")
        p_init = generate_planning_proposal(
            db,
            user=user,
            payload=PlanningProposalGenerateRequest(horizon="daily", start_date=target_date),
        )
        p_fail = generate_planning_proposal(
            db,
            user=user,
            payload=PlanningProposalGenerateRequest(horizon="daily", start_date=target_date),
        )
        p_c1 = generate_planning_proposal(
            db,
            user=user,
            payload=PlanningProposalGenerateRequest(horizon="daily", start_date=target_date),
        )
        p_c2 = generate_planning_proposal(
            db,
            user=user,
            payload=PlanningProposalGenerateRequest(horizon="daily", start_date=target_date),
        )
        init_id = uuid.UUID("dddddddd-0000-4000-8000-000000000001")
        fail_id = uuid.UUID("00000002-0000-4000-8000-000000000001")
        c1_id = uuid.UUID("00000003-0000-4000-8000-000000000001")
        c2_id = uuid.UUID("00000004-0000-4000-8000-000000000001")
        _reassign_proposal_id(db, old_id=p_init.id, new_id=init_id)
        _reassign_proposal_id(db, old_id=p_fail.id, new_id=fail_id)
        _reassign_proposal_id(db, old_id=p_c1.id, new_id=c1_id)
        _reassign_proposal_id(db, old_id=p_c2.id, new_id=c2_id)
        db.commit()

        user_id = user.id
        user_ref = db.get(User, user_id)
        assert user_ref is not None
        approve_planning_proposal(db, user=user_ref, proposal_id=init_id, expected_version=1)
        db.commit()

        # Simulate failure after prior supersession flush -> full rollback must preserve init_id
        real_audit = planning_service.record_audit_event

        def _fail_on_approved(*args: Any, **kwargs: Any) -> Any:
            if kwargs.get("event_type") == "planning_plan.approved":
                raise RuntimeError("Simulated failure during replacement approval")
            return real_audit(*args, **kwargs)

        monkeypatch.setattr(planning_service, "record_audit_event", _fail_on_approved)
        with pytest.raises(RuntimeError, match="Simulated failure"):
            approve_planning_proposal(db, user=user_ref, proposal_id=fail_id, expected_version=1)
        db.rollback()
        monkeypatch.undo()

        db.expire_all()
        init_after_fail = db.get(PlanningPlan, init_id)
        fail_after_fail = db.get(PlanningPlan, fail_id)
        assert init_after_fail is not None and init_after_fail.status == "APPROVED"
        assert fail_after_fail is not None and fail_after_fail.status == "READY_FOR_REVIEW"
    finally:
        db.close()

    # Concurrent replacements (both sorting before init_id) -> exactly one APPROVED
    barrier = threading.Barrier(2)

    def _approve_concurrent(pid: uuid.UUID) -> None:
        s = factory()
        try:
            u = s.get(User, user_id)
            assert u is not None
            barrier.wait(timeout=5)
            approve_planning_proposal(s, user=u, proposal_id=pid, expected_version=1)
            s.commit()
        except Exception:
            s.rollback()
        finally:
            s.close()

    t1 = threading.Thread(target=_approve_concurrent, args=(c1_id,))
    t2 = threading.Thread(target=_approve_concurrent, args=(c2_id,))
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    db_check = factory()
    try:
        approved_plans = list(
            db_check.scalars(
                select(PlanningPlan).where(
                    PlanningPlan.user_id == user_id, PlanningPlan.status == "APPROVED"
                )
            ).all()
        )
        assert len(approved_plans) == 1
        assert approved_plans[0].id in {c1_id, c2_id}

        init_final = db_check.get(PlanningPlan, init_id)
        assert init_final is not None and init_final.status == "SUPERSEDED"
    finally:
        db_check.close()

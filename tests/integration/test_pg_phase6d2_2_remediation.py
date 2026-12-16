"""PostgreSQL 16 adversarial regression tests for Phase 6D.2.2 plan ID immutability."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.core.security import hash_password
from app.db.models import Goal, PlanningPlan, Task, User
from app.db.session import create_db_engine, create_session_factory
from app.schemas.planning import CapacitySettingsUpdateRequest, PlanningProposalGenerateRequest
from app.services.planning_service import (
    approve_planning_proposal,
    generate_planning_proposal,
    upsert_capacity_settings,
)
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError


@pytest.mark.postgres
def test_pg_phase6d22_migration_0016_upgrade_downgrade_reupgrade(pg_clean_db: str) -> None:
    """Verify migration 0016 upgrade, downgrade to 0015, and re-upgrade on PG 16."""
    backend_dir = Path(__file__).resolve().parents[2] / "backend"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_clean_db)
    engine = create_db_engine(pg_clean_db)

    def _fn_def() -> str:
        with engine.connect() as conn:
            defn = conn.execute(
                text(
                    "SELECT pg_get_functiondef(oid) FROM pg_proc "
                    "WHERE proname = 'enforce_planning_plan_immutability'"
                )
            ).scalar_one()
            return str(defn)

    assert "NEW.id = OLD.id" in _fn_def()

    command.downgrade(cfg, "0015_phase6d2_1_remediation")
    assert "NEW.id = OLD.id" not in _fn_def()

    command.upgrade(cfg, "head")
    assert "NEW.id = OLD.id" in _fn_def()


@pytest.mark.postgres
def test_pg_phase6d22_approved_plan_id_immutability_zero_and_with_items(
    pg_clean_db: str,
) -> None:
    """Verify planning_plans.id cannot change during APPROVED->SUPERSEDED or direct updates."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)

    db = factory()
    try:
        user = User(
            email=f"id_imm_{uuid.uuid4().hex[:6]}@example.com",
            display_name="Plan ID Immutability",
            password_hash=hash_password("Pg6d22!1234"),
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

        # 1. Zero-item APPROVED plan (direct model insert for deterministic 0-item state)
        zero_plan = PlanningPlan(
            user_id=user.id,
            horizon="daily",
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 20),
            status="APPROVED",
            plan_version=1,
            source_state_hash="zero-item-hash",
            scoring_model_version="6d.1.v1",
            capacity_snapshot_json={},
            capacity_summary_json={},
            cross_domain_summary_json={},
            missing_information_json=[],
            metadata_json={},
            expires_at=datetime.now(UTC) + timedelta(days=1),
            approved_at=datetime.now(UTC),
            decision_by_user_id=user.id,
        )
        db.add(zero_plan)

        # 2. Plan with items via service layer
        goal = Goal(user_id=user.id, title="Goal", category="career")
        db.add(goal)
        db.flush()
        db.add(Task(user_id=user.id, goal_id=goal.id, title="Task 1", estimated_effort_hours=2.0))
        db.flush()

        p1 = generate_planning_proposal(
            db,
            user=user,
            payload=PlanningProposalGenerateRequest(horizon="daily", start_date=date(2026, 12, 21)),
        )
        p2 = generate_planning_proposal(
            db,
            user=user,
            payload=PlanningProposalGenerateRequest(horizon="daily", start_date=date(2026, 12, 21)),
        )
        approve_planning_proposal(db, user=user, proposal_id=p1.id, expected_version=1)
        db.commit()

        user_id = user.id
        zero_id = zero_plan.id
        p1_id = p1.id
        p2_id = p2.id
    finally:
        db.close()

    db2 = factory()
    try:
        # Zero-item plan: direct SQL UPDATE changing id during APPROVED->SUPERSEDED must fail
        with pytest.raises(IntegrityError) as exc_zero_sql:
            db2.execute(
                text(
                    "UPDATE planning_plans SET status = 'SUPERSEDED', id = :new_id "
                    "WHERE id = :old_id"
                ),
                {"new_id": uuid.uuid4(), "old_id": zero_id},
            )
            db2.commit()
        assert getattr(exc_zero_sql.value.orig, "sqlstate", None) == "23514"
        db2.rollback()

        # Zero-item plan: ORM bulk UPDATE changing id during APPROVED->SUPERSEDED must fail
        with pytest.raises(IntegrityError) as exc_zero_orm:
            db2.execute(
                update(PlanningPlan)
                .where(PlanningPlan.id == zero_id)
                .values(status="SUPERSEDED", id=uuid.uuid4())
            )
            db2.commit()
        assert getattr(exc_zero_orm.value.orig, "sqlstate", None) == "23514"
        db2.rollback()

        # Zero-item plan: direct SQL UPDATE changing id without status change must fail
        with pytest.raises(IntegrityError) as exc_zero_id_only:
            db2.execute(
                text("UPDATE planning_plans SET id = :new_id WHERE id = :old_id"),
                {"new_id": uuid.uuid4(), "old_id": zero_id},
            )
            db2.commit()
        assert getattr(exc_zero_id_only.value.orig, "sqlstate", None) == "23514"
        db2.rollback()

        # Original zero-item APPROVED plan remains intact
        zero_intact = db2.scalar(select(PlanningPlan).where(PlanningPlan.id == zero_id))
        assert zero_intact is not None
        assert zero_intact.status == "APPROVED"

        # Legitimate supersession of zero-item plan preserving id succeeds
        db2.execute(
            text(
                "UPDATE planning_plans SET status = 'SUPERSEDED', superseded_at = now() "
                "WHERE id = :old_id"
            ),
            {"old_id": zero_id},
        )
        db2.commit()
        db2.expire_all()
        zero_superseded = db2.scalar(select(PlanningPlan).where(PlanningPlan.id == zero_id))
        assert zero_superseded is not None
        assert zero_superseded.status == "SUPERSEDED"

        # Plan with items: direct SQL UPDATE changing id during APPROVED->SUPERSEDED must fail
        with pytest.raises(IntegrityError) as exc_item_sql:
            db2.execute(
                text(
                    "UPDATE planning_plans SET status = 'SUPERSEDED', id = :new_id "
                    "WHERE id = :old_id"
                ),
                {"new_id": uuid.uuid4(), "old_id": p1_id},
            )
            db2.commit()
        assert getattr(exc_item_sql.value.orig, "sqlstate", None) == "23514"
        db2.rollback()

        p1_intact = db2.scalar(select(PlanningPlan).where(PlanningPlan.id == p1_id))
        assert p1_intact is not None
        assert p1_intact.status == "APPROVED"
        assert len(p1_intact.items) >= 1

        # Legitimate supersession of item-bearing plan preserving id succeeds
        db2.execute(
            text(
                "UPDATE planning_plans SET status = 'SUPERSEDED', superseded_at = now() "
                "WHERE id = :old_id"
            ),
            {"old_id": p1_id},
        )
        db2.commit()
        db2.expire_all()
        p1_after = db2.scalar(select(PlanningPlan).where(PlanningPlan.id == p1_id))
        assert p1_after is not None
        assert p1_after.status == "SUPERSEDED"

        # Subsequent approval of p2 succeeds cleanly
        user_ref = db2.get(User, user_id)
        assert user_ref is not None
        p2_approved = approve_planning_proposal(
            db2, user=user_ref, proposal_id=p2_id, expected_version=1
        )
        db2.commit()
        assert p2_approved.status == "APPROVED"
    finally:
        db2.close()

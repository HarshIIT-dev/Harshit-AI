"""PostgreSQL 16 integration, immutability, and concurrency tests for Phase 6D.2."""

from __future__ import annotations

import threading
import uuid
from datetime import date
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.core.security import hash_password
from app.db.models import Goal, PlanningPlan, Task, User
from app.db.session import create_db_engine, create_session_factory
from app.schemas.planning import (
    CapacitySettingsUpdateRequest,
    PlanningProposalAdjustRequest,
    PlanningProposalGenerateRequest,
)
from app.services.planning_lifecycle import (
    PlanningConflictError,
    PlanningTerminalTransitionError,
)
from app.services.planning_service import (
    adjust_planning_proposal,
    approve_planning_proposal,
    generate_planning_proposal,
    persist_terminal_planning_state,
    reject_planning_proposal,
    upsert_capacity_settings,
)
from sqlalchemy import text, update
from sqlalchemy.exc import IntegrityError


def _seed_user_and_proposal(factory):
    db = factory()
    try:
        u = User(
            email=f"pg6d2_{uuid.uuid4().hex[:6]}@example.com",
            display_name="PG 6D2",
            password_hash=hash_password("Pg6d2!1234"),
            role="owner",
            status="active",
        )
        db.add(u)
        db.flush()
        upsert_capacity_settings(
            db,
            user_id=u.id,
            payload=CapacitySettingsUpdateRequest(weekday_capacity_hours=8.0, buffer_ratio=0.0),
        )
        g = Goal(user_id=u.id, title="Goal", category="career", priority="high")
        db.add(g)
        db.flush()
        t = Task(
            user_id=u.id,
            goal_id=g.id,
            title="Task 1",
            priority="high",
            estimated_effort_hours=2.0,
        )
        db.add(t)
        db.flush()
        prop = generate_planning_proposal(
            db,
            user=u,
            payload=PlanningProposalGenerateRequest(
                horizon="daily", start_date=date(2026, 12, 15)
            ),
        )
        db.commit()
        return u.id, t.id, prop.id, prop.items[0].id
    finally:
        db.close()


@pytest.mark.postgres
def test_pg_phase6d2_migration_0014_upgrade_downgrade_reupgrade(pg_clean_db: str) -> None:
    """Verify migration 0014 upgrade, downgrade to 0013, and re-upgrade on PG 16."""
    backend_dir = Path(__file__).resolve().parents[2] / "backend"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_clean_db)
    engine = create_db_engine(pg_clean_db)

    def _triggers() -> set[str]:
        with engine.connect() as c:
            return set(
                c.execute(
                    text(
                        "SELECT tgname FROM pg_trigger "
                        "WHERE NOT tgisinternal AND tgname LIKE 'trg_planning_%'"
                    )
                ).scalars()
            )

    assert "trg_planning_plans_immutable" in _triggers()
    assert "trg_planning_plan_items_immutable" in _triggers()

    command.downgrade(cfg, "0013_phase6d1_2_cascade")
    assert "trg_planning_plans_immutable" not in _triggers()

    command.upgrade(cfg, "head")
    assert "trg_planning_plans_immutable" in _triggers()
    assert "trg_planning_plan_items_immutable" in _triggers()


@pytest.mark.postgres
def test_pg_phase6d2_approved_immutability_orm_bulk_and_raw_sql(pg_clean_db: str) -> None:
    """Verify APPROVED plans/items cannot be mutated via ORM, bulk update, or raw SQL."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)
    u_id, _, prop_id, item_id = _seed_user_and_proposal(factory)

    db = factory()
    try:
        u = db.get(User, u_id)
        assert u is not None
        approve_planning_proposal(db, user=u, proposal_id=prop_id, expected_version=1)
        db.commit()

        # 1. ORM mutation blocked
        plan = db.get(PlanningPlan, prop_id)
        assert plan is not None
        plan.approval_note = "Tampered"
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

        # 2. Bulk SQLAlchemy update blocked
        with pytest.raises(IntegrityError):
            db.execute(
                update(PlanningPlan)
                .where(PlanningPlan.id == prop_id)
                .values(status="READY_FOR_REVIEW")
            )
            db.flush()
        db.rollback()

        # 3. Raw SQL item mutation & direct item delete blocked
        with pytest.raises(IntegrityError):
            db.execute(
                text("UPDATE planning_plan_items SET priority_score = 0 WHERE id = :iid"),
                {"iid": item_id},
            )
            db.flush()
        db.rollback()

        with pytest.raises(IntegrityError):
            db.execute(text("DELETE FROM planning_plan_items WHERE id = :iid"), {"iid": item_id})
            db.flush()
        db.rollback()
    finally:
        db.close()


@pytest.mark.postgres
def test_pg_phase6d2_concurrent_approvals_rejects_and_stale_race(pg_clean_db: str) -> None:
    """Verify barrier-synchronized concurrent approval, reject, and stale-source races."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)

    # 1. Simultaneous approvals on same proposal -> both see APPROVED, only 1 transition
    u_id, _, prop_id, _ = _seed_user_and_proposal(factory)
    barrier = threading.Barrier(2)
    results: list[str] = []
    lock = threading.Lock()

    def _approve_worker() -> None:
        s = factory()
        try:
            u = s.get(User, u_id)
            assert u is not None
            barrier.wait(timeout=5)
            res = approve_planning_proposal(s, user=u, proposal_id=prop_id, expected_version=1)
            s.commit()
            with lock:
                results.append(res.status)
        except Exception as exc:
            s.rollback()
            with lock:
                results.append(type(exc).__name__)
        finally:
            s.close()

    t1 = threading.Thread(target=_approve_worker)
    t2 = threading.Thread(target=_approve_worker)
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)
    assert results == ["APPROVED", "APPROVED"]

    # 2. Approval vs Rejection race -> strictly one wins, other gets PlanningConflictError
    u2_id, _, prop2_id, _ = _seed_user_and_proposal(factory)
    b2 = threading.Barrier(2)
    res2: list[str] = []

    def _app2() -> None:
        s = factory()
        try:
            u = s.get(User, u2_id)
            assert u is not None
            b2.wait(timeout=5)
            approve_planning_proposal(s, user=u, proposal_id=prop2_id, expected_version=1)
            s.commit()
            with lock:
                res2.append("APPROVED")
        except PlanningConflictError:
            s.rollback()
            with lock:
                res2.append("CONFLICT")
        finally:
            s.close()

    def _rej2() -> None:
        s = factory()
        try:
            u = s.get(User, u2_id)
            assert u is not None
            b2.wait(timeout=5)
            reject_planning_proposal(s, user=u, proposal_id=prop2_id, expected_version=1)
            s.commit()
            with lock:
                res2.append("REJECTED")
        except PlanningConflictError:
            s.rollback()
            with lock:
                res2.append("CONFLICT")
        finally:
            s.close()

    ta = threading.Thread(target=_app2)
    tb = threading.Thread(target=_rej2)
    ta.start()
    tb.start()
    ta.join(timeout=15)
    tb.join(timeout=15)
    assert sorted(res2) in (["APPROVED", "CONFLICT"], ["CONFLICT", "REJECTED"])

    # 3. Source-data mutation before approval -> STALE persisted and approval rejected
    u3_id, t3_id, prop3_id, _ = _seed_user_and_proposal(factory)
    s_mut = factory()
    try:
        t3 = s_mut.get(Task, t3_id)
        assert t3 is not None
        t3.estimated_effort_hours = 4.0
        s_mut.commit()
    finally:
        s_mut.close()

    s_app = factory()
    try:
        u3 = s_app.get(User, u3_id)
        assert u3 is not None
        with pytest.raises(PlanningTerminalTransitionError) as exc_info:
            approve_planning_proposal(s_app, user=u3, proposal_id=prop3_id, expected_version=1)
        s_app.rollback()
        persist_terminal_planning_state(
            session_factory=factory,
            user_id=u3_id,
            proposal_id=prop3_id,
            target_status=exc_info.value.target_status,
            reason=exc_info.value.reason,
        )
        p3_final = s_app.get(PlanningPlan, prop3_id)
        assert p3_final is not None and p3_final.status == "STALE"
    finally:
        s_app.close()

    # 4. Concurrent review edits -> strictly one succeeds (version 1 -> 2), other gets conflict
    u4_id, _, prop4_id, item4_id = _seed_user_and_proposal(factory)
    b4 = threading.Barrier(2)
    res4: list[str] = []

    def _edit4() -> None:
        s = factory()
        try:
            u = s.get(User, u4_id)
            assert u is not None
            b4.wait(timeout=5)
            adjust_planning_proposal(
                s,
                user=u,
                proposal_id=prop4_id,
                payload=PlanningProposalAdjustRequest(
                    expected_version=1,
                    item_id=item4_id,
                    action="exclude",
                ),
            )
            s.commit()
            with lock:
                res4.append("ADJUSTED")
        except PlanningConflictError:
            s.rollback()
            with lock:
                res4.append("CONFLICT")
        finally:
            s.close()

    te1 = threading.Thread(target=_edit4)
    te2 = threading.Thread(target=_edit4)
    te1.start()
    te2.start()
    te1.join(timeout=15)
    te2.join(timeout=15)
    assert sorted(res4) == ["ADJUSTED", "CONFLICT"]

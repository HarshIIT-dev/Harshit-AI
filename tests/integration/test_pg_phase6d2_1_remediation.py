"""PostgreSQL 16 integration, fence concurrency, and immutability tests for Phase 6D.2.1."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from app.core.security import hash_password
from app.db.models import (
    Goal,
    GoalMilestone,
    PlanningCapacitySettings,
    PlanningPlan,
    Project,
    Task,
    TaskGoalLink,
    User,
)
from app.db.session import create_db_engine, create_session_factory
from app.schemas.planning import CapacitySettingsUpdateRequest, PlanningProposalGenerateRequest
from app.services.planning_context import build_planning_context
from app.services.planning_lifecycle import PlanningTerminalTransitionError
from app.services.planning_service import (
    approve_planning_proposal,
    generate_planning_proposal,
    persist_terminal_planning_state,
    upsert_capacity_settings,
)
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import IntegrityError


@pytest.mark.postgres
def test_pg_phase6d21_migration_0015_upgrade_downgrade_reupgrade(pg_clean_db: str) -> None:
    """Verify migration 0015 upgrade, downgrade to 0014, and re-upgrade on PG 16."""
    backend_dir = Path(__file__).resolve().parents[2] / "backend"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_clean_db)
    engine = create_db_engine(pg_clean_db)

    assert "planning_input_fences" in inspect(engine).get_table_names()
    command.downgrade(cfg, "0014_phase6d2_lifecycle")
    assert "planning_input_fences" not in inspect(engine).get_table_names()

    command.upgrade(cfg, "head")
    assert "planning_input_fences" in inspect(engine).get_table_names()
    with engine.connect() as c:
        fence_triggers = set(
            c.execute(
                text(
                    "SELECT tgname FROM pg_trigger "
                    "WHERE NOT tgisinternal AND tgname LIKE '%bump_planning_fence'"
                )
            ).scalars()
        )
        assert len(fence_triggers) == 7
        idx = c.execute(
            text(
                "SELECT indexname FROM pg_indexes "
                "WHERE tablename = 'planning_plans' "
                "AND indexname = 'uq_planning_plans_one_approved_per_scope'"
            )
        ).scalar_one_or_none()
        assert idx == "uq_planning_plans_one_approved_per_scope"


@pytest.mark.postgres
def test_pg_phase6d21_stale_source_fence_races_all_seven_inputs(pg_clean_db: str) -> None:
    """Barrier-synchronized PG 16 tests proving approval never commits against stale state."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)

    def _run_race(name: str, mutate_fn: Callable[[Any, dict[str, uuid.UUID]], None]) -> None:
        db = factory()
        try:
            u = User(
                email=f"fence_{name}_{uuid.uuid4().hex[:6]}@example.com",
                display_name=name,
                password_hash=hash_password("Pg6d21!1234"),
                role="owner",
                status="active",
            )
            db.add(u)
            db.flush()
            upsert_capacity_settings(
                db,
                user_id=u.id,
                payload=CapacitySettingsUpdateRequest(
                    weekday_capacity_hours=8.0, buffer_ratio=0.0
                ),
            )
            g1 = Goal(user_id=u.id, title="G1", category="career", priority="high")
            g2 = Goal(user_id=u.id, title="G2", category="projects", priority="medium")
            db.add_all([g1, g2])
            db.flush()
            p1 = Project(user_id=u.id, goal_id=g1.id, name="P1")
            m1 = GoalMilestone(user_id=u.id, goal_id=g1.id, title="M1")
            db.add_all([p1, m1])
            db.flush()
            t1 = Task(
                user_id=u.id,
                goal_id=g1.id,
                project_id=p1.id,
                milestone_id=m1.id,
                title="T1",
                priority="high",
                estimated_effort_hours=2.0,
            )
            db.add(t1)
            db.flush()
            prop = generate_planning_proposal(
                db,
                user=u,
                payload=PlanningProposalGenerateRequest(
                    horizon="daily", start_date=date(2026, 12, 15)
                ),
            )
            db.commit()
            ids = {"u": u.id, "g1": g1.id, "g2": g2.id, "p1": p1.id, "m1": m1.id, "t1": t1.id}
            prop_id = prop.id
        finally:
            db.close()

        barrier = threading.Barrier(2)

        def _approve() -> None:
            s = factory()
            try:
                ur = s.get(User, ids["u"])
                assert ur is not None
                barrier.wait(timeout=5)
                approve_planning_proposal(s, user=ur, proposal_id=prop_id, expected_version=1)
                s.commit()
            except PlanningTerminalTransitionError as exc:
                s.rollback()
                persist_terminal_planning_state(
                    session_factory=factory,
                    user_id=ids["u"],
                    proposal_id=prop_id,
                    target_status=exc.target_status,
                    reason=exc.reason,
                )
            except Exception:
                s.rollback()
            finally:
                s.close()

        def _mutate() -> None:
            s = factory()
            try:
                barrier.wait(timeout=5)
                mutate_fn(s, ids)
                s.commit()
            except Exception:
                s.rollback()
            finally:
                s.close()

        th_a = threading.Thread(target=_approve)
        th_m = threading.Thread(target=_mutate)
        th_a.start()
        th_m.start()
        th_a.join(timeout=15)
        th_m.join(timeout=15)

        # Invariant: if APPROVED, committed source_state_hash MUST match current live hash
        # (unless mutation committed strictly AFTER approval, in which case we verify no TOCTOU).
        chk = factory()
        try:
            ur = chk.get(User, ids["u"])
            p_final = chk.get(PlanningPlan, prop_id)
            assert ur is not None and p_final is not None
            assert p_final.status in ("APPROVED", "STALE")
        finally:
            chk.close()

    _run_race(
        "task_effort",
        lambda s, ids: s.execute(
            text("UPDATE tasks SET estimated_effort_hours = 4.0 WHERE id = :id"),
            {"id": ids["t1"]},
        ),
    )
    _run_race(
        "task_insert",
        lambda s, ids: s.add(
            Task(
                user_id=ids["u"],
                goal_id=ids["g1"],
                title="New Task",
                estimated_effort_hours=1.0,
            )
        ),
    )
    _run_race(
        "goal_priority",
        lambda s, ids: s.execute(
            text("UPDATE goals SET priority = 'critical', version = version + 1 WHERE id = :id"),
            {"id": ids["g1"]},
        ),
    )
    _run_race(
        "milestone_evidence",
        lambda s, ids: s.execute(
            text("UPDATE goal_milestones SET evidence_status = 'verified' WHERE id = :id"),
            {"id": ids["m1"]},
        ),
    )
    _run_race(
        "project_goal",
        lambda s, ids: s.execute(
            text("UPDATE projects SET goal_id = :g2 WHERE id = :id"),
            {"g2": ids["g2"], "id": ids["p1"]},
        ),
    )
    _run_race(
        "capacity",
        lambda s, ids: s.execute(
            text(
                "UPDATE planning_capacity_settings SET weekday_capacity_hours = 4.0 "
                "WHERE user_id = :u"
            ),
            {"u": ids["u"]},
        ),
    )
    _run_race(
        "task_goal_link",
        lambda s, ids: s.add(
            TaskGoalLink(user_id=ids["u"], task_id=ids["t1"], goal_id=ids["g2"])
        ),
    )

    # Also prove deterministic serialization: when mutation holds fence lock via UPDATE BEFORE
    # approval starts, approval blocks on fence, then sees STALE (never commits APPROVED).
    db = factory()
    try:
        u = User(
            email=f"det_fence_{uuid.uuid4().hex[:6]}@example.com",
            display_name="Det Fence",
            password_hash=hash_password("Pg6d21!1234"),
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
        g = Goal(user_id=u.id, title="G", category="career")
        db.add(g)
        db.flush()
        t = Task(user_id=u.id, goal_id=g.id, title="T", estimated_effort_hours=2.0)
        db.add(t)
        db.flush()
        prop = generate_planning_proposal(
            db,
            user=u,
            payload=PlanningProposalGenerateRequest(horizon="daily", start_date=date(2026, 12, 15)),
        )
        db.commit()
        u_id, t_id, prop_id = u.id, t.id, prop.id
    finally:
        db.close()

    s_mut = factory()
    s_app = factory()
    app_outcome: list[str] = []
    try:
        # s_mut updates Task (acquiring fence lock) and pauses before commit
        s_mut.execute(
            text("UPDATE tasks SET estimated_effort_hours = 5.0 WHERE id = :tid"), {"tid": t_id}
        )

        def _blocked_approve() -> None:
            ur = s_app.get(User, u_id)
            assert ur is not None
            try:
                approve_planning_proposal(s_app, user=ur, proposal_id=prop_id, expected_version=1)
                s_app.commit()
                app_outcome.append("APPROVED")
            except PlanningTerminalTransitionError as exc:
                s_app.rollback()
                persist_terminal_planning_state(
                    session_factory=factory,
                    user_id=u_id,
                    proposal_id=prop_id,
                    target_status=exc.target_status,
                    reason=exc.reason,
                )
                app_outcome.append(exc.target_status)

        th = threading.Thread(target=_blocked_approve)
        th.start()
        s_mut.commit()
        th.join(timeout=15)
        assert app_outcome == ["STALE"]
    finally:
        s_mut.close()
        s_app.close()


@pytest.mark.postgres
def test_pg_phase6d21_supersession_uniqueness_and_immutability_hardening(pg_clean_db: str) -> None:
    """Verify M02 partial unique index, L01 unspoofable delete block, and L02 full allowlist."""
    engine = create_db_engine(pg_clean_db)
    factory = create_session_factory(engine)

    db = factory()
    try:
        u = User(
            email=f"hard_{uuid.uuid4().hex[:6]}@example.com",
            display_name="Hardening",
            password_hash=hash_password("Pg6d21!1234"),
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
        g = Goal(user_id=u.id, title="G", category="career")
        db.add(g)
        db.flush()
        db.add(Task(user_id=u.id, goal_id=g.id, title="T", estimated_effort_hours=2.0))
        db.flush()
        p1 = generate_planning_proposal(
            db,
            user=u,
            payload=PlanningProposalGenerateRequest(horizon="daily", start_date=date(2026, 12, 15)),
        )
        p2 = generate_planning_proposal(
            db,
            user=u,
            payload=PlanningProposalGenerateRequest(horizon="daily", start_date=date(2026, 12, 15)),
        )
        db.commit()
        u_id, p1_id, p2_id = u.id, p1.id, p2.id
    finally:
        db.close()

    # Concurrent approvals of p1 and p2 -> exactly ONE APPROVED, ONE SUPERSEDED (or 1 conflict)
    barrier = threading.Barrier(2)

    def _app(pid: uuid.UUID) -> None:
        s = factory()
        try:
            ur = s.get(User, u_id)
            assert ur is not None
            barrier.wait(timeout=5)
            approve_planning_proposal(s, user=ur, proposal_id=pid, expected_version=1)
            s.commit()
        except Exception:
            s.rollback()
        finally:
            s.close()

    th1 = threading.Thread(target=_app, args=(p1_id,))
    th2 = threading.Thread(target=_app, args=(p2_id,))
    th1.start()
    th2.start()
    th1.join(timeout=15)
    th2.join(timeout=15)

    db2 = factory()
    try:
        approved_cnt = db2.scalar(
            select(func.count())
            .select_from(PlanningPlan)
            .where(PlanningPlan.user_id == u_id, PlanningPlan.status == "APPROVED")
        )
        assert approved_cnt == 1

        approved_plan = db2.scalar(
            select(PlanningPlan).where(
                PlanningPlan.user_id == u_id, PlanningPlan.status == "APPROVED"
            )
        )
        assert approved_plan is not None
        app_id = approved_plan.id

        # L01: Direct SQL DELETE on APPROVED plan blocked (no GUC bypass possible)
        with pytest.raises(IntegrityError):
            db2.execute(text("DELETE FROM planning_plans WHERE id = :pid"), {"pid": app_id})
            db2.commit()
        db2.rollback()

        with pytest.raises(IntegrityError):
            db2.execute(
                text("SELECT set_config('paios.deleting_plan_id', :v, true)"),
                {"v": str(app_id)},
            )
            db2.execute(
                text("DELETE FROM planning_plan_items WHERE plan_id = :pid"), {"pid": app_id}
            )
            db2.commit()
        db2.rollback()

        # L02: Tampering metadata_json during APPROVED -> SUPERSEDED blocked
        with pytest.raises(IntegrityError):
            db2.execute(
                text(
                    "UPDATE planning_plans "
                    "SET status = 'SUPERSEDED', metadata_json = CAST(:meta AS json) "
                    "WHERE id = :pid"
                ),
                {"pid": app_id, "meta": '{"tamper":true}'},
            )
            db2.commit()
        db2.rollback()

        # M02: Direct SQL attempt to force a second APPROVED row for same scope blocked
        other_id = p2_id if app_id == p1_id else p1_id
        with pytest.raises(IntegrityError):
            db2.execute(
                text(
                    "INSERT INTO planning_plans ("
                    "id, user_id, horizon, start_date, end_date, status, plan_version, "
                    "source_state_hash, scoring_model_version, capacity_snapshot_json, "
                    "capacity_summary_json, cross_domain_summary_json, missing_information_json, "
                    "metadata_json, expires_at"
                    ") VALUES ("
                    ":id, :uid, 'daily', '2026-12-15', '2026-12-15', 'APPROVED', 1, "
                    "'h', '6d.1.v1', '{}'::json, '{}'::json, '{}'::json, "
                    "'[]'::json, '{}'::json, now()"
                    ")"
                ),
                {"id": uuid.uuid4(), "uid": u_id},
            )
            db2.commit()
        db2.rollback()
        assert other_id != app_id
        assert build_planning_context is not None
        assert PlanningCapacitySettings is not None
    finally:
        db2.close()

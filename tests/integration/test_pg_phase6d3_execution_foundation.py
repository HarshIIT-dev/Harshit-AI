"""PostgreSQL 16 integration & concurrency tests for Phase 6D.3 Stage 1 data foundation."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta

import psycopg
import pytest
from app.core.security import hash_password
from app.db.models import (
    Goal,
    GoalMilestone,
    Plan,
    PlanningPlan,
    PlanningPlanItem,
    PlanStep,
    Task,
    User,
    Workflow,
)
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.integration.conftest import run_pg_alembic


@pytest.fixture()
def pg6d3_db(pg_test_url: str) -> Generator[str, None, None]:
    """Ensure clean paios_test state for Phase 6D.3 tables."""
    engine = create_engine(pg_test_url, pool_pre_ping=True)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "TRUNCATE TABLE "
                    "planning_execution_resolutions, planning_execution_items, "
                    "planning_execution_batches, planning_plan_items, planning_plans, "
                    "approval_requests, verification_records, execution_records, "
                    "plan_steps, plans, agent_runs, workflow_events, workflows, "
                    "goal_milestones, tasks, projects, goals, audit_events, "
                    "user_sessions, users "
                    "RESTART IDENTITY CASCADE"
                )
            )
    finally:
        engine.dispose()
    yield pg_test_url


def _pg_dsn(pg_url: str) -> str:
    return pg_url.replace("+psycopg", "")


def _seed_base(pg_url: str, *, suffix: str = "a") -> dict[str, uuid.UUID]:
    engine = create_engine(pg_url)
    try:
        with Session(engine) as db:
            user = User(
                id=uuid.uuid4(),
                email=f"u-{suffix}-{uuid.uuid4().hex[:6]}@example.com",
                display_name="User",
                password_hash=hash_password("Secret123!"),
            )
            db.add(user)
            db.flush()

            goal = Goal(id=uuid.uuid4(), user_id=user.id, title="Goal")
            db.add(goal)
            db.flush()

            ms = GoalMilestone(id=uuid.uuid4(), goal_id=goal.id, user_id=user.id, title="MS")
            task = Task(id=uuid.uuid4(), user_id=user.id, goal_id=goal.id, title="Task")
            plan = PlanningPlan(
                id=uuid.uuid4(),
                user_id=user.id,
                horizon="daily",
                start_date=date.today(),
                end_date=date.today(),
                status="DRAFT",
                plan_version=1,
                source_state_hash="a" * 64,
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
            db.add_all([ms, task, plan])
            db.flush()

            plan_item = PlanningPlanItem(
                id=uuid.uuid4(),
                plan_id=plan.id,
                user_id=user.id,
                task_id=task.id,
                milestone_id=ms.id,
                goal_id=goal.id,
                domain="personal",
                bucket="must_do",
                rank_position=1,
                priority_score=90.0,
            )
            wf = Workflow(
                id=uuid.uuid4(),
                user_id=user.id,
                goal_id=goal.id,
                original_request="Execute task",
                state="READY",
            )
            db.add_all([plan_item, wf])
            db.flush()
            plan.status = "APPROVED"
            plan.approved_at = datetime.now(UTC)
            db.flush()

            plan_exec = Plan(
                id=uuid.uuid4(),
                workflow_id=wf.id,
                goal="Summary",
            )
            db.add(plan_exec)
            db.flush()

            plan_step = PlanStep(
                id=uuid.uuid4(),
                plan_id=plan_exec.id,
                step_key="s1",
                step_order=1,
                title="Step 1",
                description="Desc",
                required_capability="research.read",
                risk_class="A0",
                expected_output="ok",
                verification_criteria="ok",
                tool_name="research.mock_search",
            )
            db.add(plan_step)
            db.commit()
            return {
                "user_id": user.id,
                "goal_id": goal.id,
                "milestone_id": ms.id,
                "task_id": task.id,
                "plan_id": plan.id,
                "plan_item_id": plan_item.id,
                "wf_id": wf.id,
                "plan_exec_id": plan_exec.id,
                "plan_step_id": plan_step.id,
            }
    finally:
        engine.dispose()


def _insert_batch(
    conn: psycopg.Connection,
    *,
    user_id: uuid.UUID,
    plan_id: uuid.UUID,
    status: str = "AUTHORIZED",
    retry_of_batch_id: uuid.UUID | None = None,
    lease: tuple[uuid.UUID, str, datetime, datetime] | None = None,
) -> uuid.UUID:
    batch_id = uuid.uuid4()
    tok, owner, acq, exp = lease if lease else (None, None, None, None)
    conn.execute(
        "INSERT INTO planning_execution_batches "
        "(id, user_id, planning_plan_id, planning_plan_version, source_state_hash, "
        "retry_of_batch_id, status, active_chunk_token, chunk_owner_id, "
        "chunk_lease_acquired_at, chunk_lease_expires_at, idempotency_key, "
        "total_items, eligible_items, blocked_items) "
        "VALUES (%s, %s, %s, 1, %s, %s, %s, %s, %s, %s, %s, %s, 1, 1, 0)",
        (
            batch_id,
            user_id,
            plan_id,
            "a" * 64,
            retry_of_batch_id,
            status,
            tok,
            owner,
            acq,
            exp,
            f"batch-{batch_id.hex}",
        ),
    )
    return batch_id


def _insert_item(
    conn: psycopg.Connection,
    *,
    ids: dict[str, uuid.UUID],
    batch_id: uuid.UUID,
    status: str = "PENDING_ELIGIBILITY",
    retried_from_item_id: uuid.UUID | None = None,
    attempt_number: int = 1,
    wf_id: uuid.UUID | None = None,
) -> uuid.UUID:
    item_id = uuid.uuid4()
    conn.execute(
        "INSERT INTO planning_execution_items "
        "(id, user_id, batch_id, planning_plan_id, planning_plan_item_id, "
        "retried_from_item_id, task_id, goal_id, milestone_id, workflow_id, "
        "execution_status, attempt_number, idempotency_key) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            item_id,
            ids["user_id"],
            batch_id,
            ids["plan_id"],
            ids["plan_item_id"],
            retried_from_item_id,
            ids["task_id"],
            ids["goal_id"],
            ids["milestone_id"],
            wf_id if wf_id is not None else ids["wf_id"],
            status,
            attempt_number,
            f"item-{item_id.hex}",
        ),
    )
    return item_id


def test_pg_initial_state_guard_and_legal_illegal_transitions(pg6d3_db: str) -> None:
    ids = _seed_base(pg6d3_db)
    dsn = _pg_dsn(pg6d3_db)
    with psycopg.connect(dsn) as conn:
        batch_id = _insert_batch(conn, user_id=ids["user_id"], plan_id=ids["plan_id"])
        conn.commit()

        # Invalid initial statuses rejected on INSERT
        for bad_status in ("READY", "CLAIMED", "RUNNING", "OUTCOME_UNCERTAIN", "VERIFIED", "FAILED"):
            with pytest.raises(psycopg.errors.CheckViolation):
                _insert_item(conn, ids=ids, batch_id=batch_id, status=bad_status)
            conn.rollback()

        # Valid initial states allowed: PENDING_ELIGIBILITY, BLOCKED, SKIPPED
        item_id = _insert_item(conn, ids=ids, batch_id=batch_id, status="PENDING_ELIGIBILITY")
        conn.commit()

        # Legal path: PENDING_ELIGIBILITY -> WORKFLOW_CREATED -> READY -> CLAIMED -> RUNNING/DISPATCHED -> VERIFIED -> RECONCILED
        conn.execute("UPDATE planning_execution_items SET execution_status = 'WORKFLOW_CREATED' WHERE id = %s", (item_id,))
        conn.execute("UPDATE planning_execution_items SET execution_status = 'READY' WHERE id = %s", (item_id,))
        conn.execute("UPDATE planning_execution_items SET execution_status = 'CLAIMED' WHERE id = %s", (item_id,))
        conn.commit()

        # Illegal: CLAIMED -> OUTCOME_UNCERTAIN is forbidden
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "UPDATE planning_execution_items "
                "SET execution_status = 'OUTCOME_UNCERTAIN', execution_outcome = 'UNCERTAIN' "
                "WHERE id = %s",
                (item_id,),
            )
        conn.rollback()

        # Legal: CLAIMED -> RUNNING / DISPATCHED -> VERIFIED -> RECONCILED
        conn.execute(
            "UPDATE planning_execution_items "
            "SET execution_status = 'RUNNING', execution_outcome = 'DISPATCHED' WHERE id = %s",
            (item_id,),
        )
        conn.commit()
        # Illegal: DISPATCHED cannot be retry_eligible=true
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "UPDATE planning_execution_items SET retry_eligible = true WHERE id = %s",
                (item_id,),
            )
        conn.rollback()

        conn.execute(
            "UPDATE planning_execution_items "
            "SET execution_status = 'VERIFIED', execution_outcome = 'EXECUTED', verification_outcome = 'PASSED' "
            "WHERE id = %s",
            (item_id,),
        )
        now = datetime.now(UTC)
        conn.execute(
            "UPDATE planning_execution_items "
            "SET execution_status = 'RECONCILED', evidence_submitted = true, "
            "evidence_reference = 'wf:1', progress_reconciled_at = %s WHERE id = %s",
            (now, item_id),
        )
        # Immutable evidence_submitted cannot be reverted
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "UPDATE planning_execution_items SET evidence_submitted = false WHERE id = %s",
                (item_id,),
            )
        conn.rollback()


def test_pg_cross_user_cross_plan_fks_and_deletions(pg6d3_db: str) -> None:
    ids_a = _seed_base(pg6d3_db, suffix="a")
    ids_b = _seed_base(pg6d3_db, suffix="b")
    dsn = _pg_dsn(pg6d3_db)
    with psycopg.connect(dsn) as conn:
        batch_a = _insert_batch(conn, user_id=ids_a["user_id"], plan_id=ids_a["plan_id"])
        conn.commit()

        # Cross-user batch FK rejected
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            _insert_batch(conn, user_id=ids_b["user_id"], plan_id=ids_a["plan_id"])
        conn.rollback()

        # Cross-plan item FK rejected (plan_item from plan_b into batch_a for plan_a)
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute(
                "INSERT INTO planning_execution_items "
                "(id, user_id, batch_id, planning_plan_id, planning_plan_item_id, "
                "execution_status, attempt_number, idempotency_key) "
                "VALUES (%s, %s, %s, %s, %s, 'PENDING_ELIGIBILITY', 1, %s)",
                (uuid.uuid4(), ids_a["user_id"], batch_a, ids_a["plan_id"], ids_b["plan_item_id"], f"k-{uuid.uuid4().hex}"),
            )
        conn.rollback()

        item_a = _insert_item(conn, ids=ids_a, batch_id=batch_a, status="PENDING_ELIGIBILITY")
        conn.commit()

        # DELETE FROM users blocked (by APPROVED planning_plans immutability and/or ON DELETE RESTRICT)
        with pytest.raises(psycopg.errors.IntegrityError):
            conn.execute("DELETE FROM users WHERE id = %s", (ids_a["user_id"],))
        conn.rollback()

        # DELETE FROM goals atomically clears both goal_id and milestone_id (using a goal not pinned on APPROVED planning_plan_items)
        goal2 = uuid.uuid4()
        ms2 = uuid.uuid4()
        eng2 = create_engine(pg6d3_db)
        try:
            with Session(eng2) as s2:
                s2.add(Goal(id=goal2, user_id=ids_a["user_id"], title="Goal 2"))
                s2.flush()
                s2.add(GoalMilestone(id=ms2, goal_id=goal2, user_id=ids_a["user_id"], title="MS 2"))
                s2.commit()
        finally:
            eng2.dispose()
        conn.execute(
            "UPDATE planning_execution_items SET goal_id = %s, milestone_id = %s WHERE id = %s",
            (goal2, ms2, item_a),
        )
        conn.commit()
        conn.execute("DELETE FROM goals WHERE id = %s", (goal2,))
        conn.commit()
        row = conn.execute(
            "SELECT goal_id, milestone_id, user_id FROM planning_execution_items WHERE id = %s",
            (item_a,),
        ).fetchone()
        assert row == (None, None, ids_a["user_id"])

        # DELETE FROM tasks clears task_id (using a task not pinned on APPROVED planning_plan_items)
        task2 = uuid.uuid4()
        eng3 = create_engine(pg6d3_db)
        try:
            with Session(eng3) as s3:
                s3.add(Task(id=task2, user_id=ids_a["user_id"], title="Task 2"))
                s3.commit()
        finally:
            eng3.dispose()
        conn.execute("UPDATE planning_execution_items SET task_id = %s WHERE id = %s", (task2, item_a))
        conn.commit()
        conn.execute("DELETE FROM tasks WHERE id = %s", (task2,))
        conn.commit()
        task_row = conn.execute(
            "SELECT task_id FROM planning_execution_items WHERE id = %s", (item_a,)
        ).fetchone()
        assert task_row == (None,)


def test_pg_resolution_chain_sync_deferred_rollback_and_immutability(pg6d3_db: str) -> None:
    ids = _seed_base(pg6d3_db)
    dsn = _pg_dsn(pg6d3_db)
    with psycopg.connect(dsn) as conn:
        batch_id = _insert_batch(conn, user_id=ids["user_id"], plan_id=ids["plan_id"], status="RUNNING")
        item_id = _insert_item(conn, ids=ids, batch_id=batch_id, status="PENDING_ELIGIBILITY")
        conn.execute("UPDATE planning_execution_items SET execution_status = 'WORKFLOW_CREATED' WHERE id = %s", (item_id,))
        conn.execute("UPDATE planning_execution_items SET execution_status = 'READY' WHERE id = %s", (item_id,))
        conn.execute("UPDATE planning_execution_items SET execution_status = 'CLAIMED' WHERE id = %s", (item_id,))
        conn.commit()
        conn.execute(
            "UPDATE planning_execution_items SET execution_status = 'RUNNING', execution_outcome = 'DISPATCHED' WHERE id = %s",
            (item_id,),
        )
        conn.execute(
            "UPDATE planning_execution_items SET execution_status = 'OUTCOME_UNCERTAIN', execution_outcome = 'UNCERTAIN' WHERE id = %s",
            (item_id,),
        )
        conn.commit()

        # 1. Deferred failure: updating item without resolution history fails at COMMIT
        t1 = datetime.now(UTC)
        ev1 = {"evidence_type": "inspection", "proof_ref": "insp:1"}
        conn.execute(
            "UPDATE planning_execution_items SET resolution_outcome = 'STILL_UNKNOWN', "
            "resolution_evidence_json = %s::jsonb, resolved_at = %s WHERE id = %s",
            (psycopg.types.json.Jsonb(ev1), t1, item_id),
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.commit()
        conn.rollback()

        # 2. Valid atomic STILL_UNKNOWN (seq=1) -> CONFIRMED_EXECUTED (seq=2)
        res1 = uuid.uuid4()
        conn.execute(
            "INSERT INTO planning_execution_resolutions "
            "(id, user_id, execution_item_id, sequence_number, resolution_outcome, "
            "evidence_type, proof_ref, evidence_json, actor_id, created_at) "
            "VALUES (%s, %s, %s, 1, 'STILL_UNKNOWN', 'inspection', 'insp:1', %s::jsonb, %s, %s)",
            (res1, ids["user_id"], item_id, psycopg.types.json.Jsonb(ev1), ids["user_id"], t1),
        )
        conn.execute(
            "UPDATE planning_execution_items SET resolution_outcome = 'STILL_UNKNOWN', "
            "resolution_evidence_json = %s::jsonb, resolved_at = %s WHERE id = %s",
            (psycopg.types.json.Jsonb(ev1), t1, item_id),
        )
        conn.commit()

        # Append-only: UPDATE/DELETE on planning_execution_resolutions rejected
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("DELETE FROM planning_execution_resolutions WHERE id = %s", (res1,))
        conn.rollback()

        # Supersede STILL_UNKNOWN -> CONFIRMED_EXECUTED (seq=2)
        t2 = t1 + timedelta(seconds=5)
        ev2 = {"evidence_type": "mock_tool_execution_receipt", "proof_ref": "wf:1;er:1;vr:1"}
        res2 = uuid.uuid4()
        conn.execute(
            "INSERT INTO planning_execution_resolutions "
            "(id, user_id, execution_item_id, sequence_number, resolution_outcome, "
            "evidence_type, proof_ref, evidence_json, actor_id, supersedes_resolution_id, "
            "supersession_reason, created_at) "
            "VALUES (%s, %s, %s, 2, 'CONFIRMED_EXECUTED', 'mock_tool_execution_receipt', "
            "'wf:1;er:1;vr:1', %s::jsonb, %s, %s, 'Verified', %s)",
            (res2, ids["user_id"], item_id, psycopg.types.json.Jsonb(ev2), ids["user_id"], res1, t2),
        )
        conn.execute(
            "UPDATE planning_execution_items SET execution_status = 'VERIFIED', "
            "execution_outcome = 'EXECUTED', verification_outcome = 'PASSED', "
            "resolution_outcome = 'CONFIRMED_EXECUTED', resolution_evidence_json = %s::jsonb, "
            "resolved_at = %s WHERE id = %s",
            (psycopg.types.json.Jsonb(ev2), t2, item_id),
        )
        conn.commit()

        # Cannot supersede finalized CONFIRMED_EXECUTED
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO planning_execution_resolutions "
                "(id, user_id, execution_item_id, sequence_number, resolution_outcome, "
                "evidence_type, proof_ref, evidence_json, actor_id, supersedes_resolution_id, "
                "supersession_reason, created_at) "
                "VALUES (%s, %s, %s, 3, 'STILL_UNKNOWN', 'x', 'y', %s::jsonb, %s, %s, 'bad', %s)",
                (uuid.uuid4(), ids["user_id"], item_id, psycopg.types.json.Jsonb(ev1), ids["user_id"], res2, t2),
            )
        conn.rollback()


def test_pg_retry_lineage_lease_terminal_guard_and_phase2_compat(pg6d3_db: str) -> None:
    ids = _seed_base(pg6d3_db)
    dsn = _pg_dsn(pg6d3_db)
    with psycopg.connect(dsn) as conn:
        now = datetime.now(UTC)
        # Lease consistency: partial lease rejected, terminal with lease rejected
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO planning_execution_batches "
                "(id, user_id, planning_plan_id, planning_plan_version, source_state_hash, "
                "status, active_chunk_token, idempotency_key, total_items, eligible_items, blocked_items) "
                "VALUES (%s, %s, %s, 1, %s, 'RUNNING', %s, %s, 1, 1, 0)",
                (uuid.uuid4(), ids["user_id"], ids["plan_id"], "a" * 64, uuid.uuid4(), f"b-{uuid.uuid4().hex}"),
            )
        conn.rollback()

        with pytest.raises(psycopg.errors.CheckViolation):
            _insert_batch(
                conn,
                user_id=ids["user_id"],
                plan_id=ids["plan_id"],
                status="PARTIAL_SUCCESS",
                lease=(uuid.uuid4(), "runner-1", now, now + timedelta(seconds=60)),
            )
        conn.rollback()

        b1 = _insert_batch(conn, user_id=ids["user_id"], plan_id=ids["plan_id"], status="RUNNING")
        i1 = _insert_item(conn, ids=ids, batch_id=b1, status="PENDING_ELIGIBILITY")
        conn.execute("UPDATE planning_execution_items SET execution_status = 'WORKFLOW_CREATED' WHERE id = %s", (i1,))
        conn.execute("UPDATE planning_execution_items SET execution_status = 'READY' WHERE id = %s", (i1,))
        conn.execute("UPDATE planning_execution_items SET execution_status = 'CLAIMED' WHERE id = %s", (i1,))
        conn.commit()

        # Terminal batch blocked while item is CLAIMED (deferred constraint fires at COMMIT)
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE planning_execution_batches SET status = 'CANCELLED' WHERE id = %s", (b1,))
            conn.commit()
        conn.rollback()

        # Pre-Tx4a_start failure: CLAIMED -> FAILED / NOT_EXECUTED / retry_eligible=true
        conn.execute(
            "UPDATE planning_execution_items SET execution_status = 'FAILED', "
            "execution_outcome = 'NOT_EXECUTED', retry_eligible = true WHERE id = %s",
            (i1,),
        )
        conn.commit()

        # Linear retry chain: attempt 1 -> attempt 2
        b2 = _insert_batch(
            conn, user_id=ids["user_id"], plan_id=ids["plan_id"], status="AUTHORIZED", retry_of_batch_id=b1
        )
        wf2 = uuid.uuid4()
        conn.execute(
            "INSERT INTO workflows (id, user_id, goal_id, original_request, state, state_version, retry_count, metadata_json) "
            "VALUES (%s, %s, %s, 'Retry', 'READY', 1, 0, '{}'::jsonb)",
            (wf2, ids["user_id"], ids["goal_id"]),
        )
        i2 = _insert_item(
            conn, ids=ids, batch_id=b2, status="PENDING_ELIGIBILITY", retried_from_item_id=i1, attempt_number=2, wf_id=wf2
        )
        conn.commit()
        assert i2 is not None

        # Phase 2/3A compatibility: standalone ExecutionRecord insert + update works; identity fields immutable
        standalone_wf = uuid.uuid4()
        standalone_plan = uuid.uuid4()
        standalone_step = uuid.uuid4()
        er_id = uuid.uuid4()
        conn.execute(
            "INSERT INTO workflows (id, user_id, original_request, state, state_version, retry_count, metadata_json) "
            "VALUES (%s, %s, 'Standalone', 'RUNNING', 1, 0, '{}'::jsonb)",
            (standalone_wf, ids["user_id"]),
        )
        conn.execute(
            "INSERT INTO plans (id, workflow_id, goal, validation_status, validation_errors_json) "
            "VALUES (%s, %s, 'S', 'valid', '[]'::jsonb)",
            (standalone_plan, standalone_wf),
        )
        conn.execute(
            "INSERT INTO plan_steps (id, plan_id, step_key, step_order, title, description, "
            "dependencies_json, required_capability, risk_class, expected_output, verification_criteria, "
            "tool_name, tool_args_json, status) "
            "VALUES (%s, %s, 's1', 1, 'S1', 'D', '[]'::jsonb, 'research.read', 'A0', 'ok', 'ok', "
            "'research.mock_search', '{}'::jsonb, 'planned')",
            (standalone_step, standalone_plan),
        )
        conn.execute(
            "INSERT INTO execution_records (id, workflow_id, plan_id, plan_step_id, attempt_number, "
            "idempotency_key, tool_name, input_payload_hash, status) "
            "VALUES (%s, %s, %s, %s, 1, %s, 'research.mock_search', 'abc', 'started')",
            (er_id, standalone_wf, standalone_plan, standalone_step, f"er-{er_id.hex}"),
        )
        conn.execute(
            "UPDATE execution_records SET status = 'succeeded', finished_at = %s WHERE id = %s",
            (datetime.now(UTC), er_id),
        )
        conn.commit()

        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE execution_records SET tool_name = 'other' WHERE id = %s", (er_id,))
        conn.rollback()


def test_pg_concurrent_retry_and_er_serialization(pg6d3_db: str) -> None:
    ids = _seed_base(pg6d3_db)
    dsn = _pg_dsn(pg6d3_db)
    with psycopg.connect(dsn) as conn:
        b1 = _insert_batch(conn, user_id=ids["user_id"], plan_id=ids["plan_id"], status="RUNNING")
        i1 = _insert_item(conn, ids=ids, batch_id=b1, status="PENDING_ELIGIBILITY")
        conn.execute("UPDATE planning_execution_items SET execution_status = 'WORKFLOW_CREATED' WHERE id = %s", (i1,))
        conn.execute("UPDATE planning_execution_items SET execution_status = 'READY' WHERE id = %s", (i1,))
        conn.execute("UPDATE planning_execution_items SET execution_status = 'CLAIMED' WHERE id = %s", (i1,))
        conn.execute(
            "UPDATE planning_execution_items SET execution_status = 'FAILED', "
            "execution_outcome = 'NOT_EXECUTED', retry_eligible = true WHERE id = %s",
            (i1,),
        )
        b2a = _insert_batch(conn, user_id=ids["user_id"], plan_id=ids["plan_id"], retry_of_batch_id=b1)
        b2b = _insert_batch(conn, user_id=ids["user_id"], plan_id=ids["plan_id"], retry_of_batch_id=b1)
        conn.commit()

    barrier = threading.Barrier(2)
    results: list[str] = []
    lock = threading.Lock()

    def _attempt_retry(batch_id: uuid.UUID) -> None:
        with psycopg.connect(dsn) as c:
            barrier.wait(timeout=5)
            try:
                c.execute(
                    "INSERT INTO planning_execution_items "
                    "(id, user_id, batch_id, planning_plan_id, planning_plan_item_id, "
                    "retried_from_item_id, execution_status, attempt_number, idempotency_key) "
                    "VALUES (%s, %s, %s, %s, %s, %s, 'PENDING_ELIGIBILITY', 2, %s)",
                    (
                        uuid.uuid4(),
                        ids["user_id"],
                        batch_id,
                        ids["plan_id"],
                        ids["plan_item_id"],
                        i1,
                        f"retry-{batch_id.hex}",
                    ),
                )
                c.commit()
                outcome = "ok"
            except psycopg.errors.UniqueViolation:
                c.rollback()
                outcome = "unique_violation"
            with lock:
                results.append(outcome)

    t1 = threading.Thread(target=_attempt_retry, args=(b2a,))
    t2 = threading.Thread(target=_attempt_retry, args=(b2b,))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert sorted(results) == ["ok", "unique_violation"]


def test_pg_migration_0017_reversibility(pg_test_url: str) -> None:
    run_pg_alembic(pg_test_url, "0016_phase6d2_2_id_immutability", downgrade=True)
    run_pg_alembic(pg_test_url, "head")

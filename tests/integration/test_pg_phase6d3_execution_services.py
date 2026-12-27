"""PostgreSQL 16 integration & concurrency tests for Phase 6D.3 Stage 2 execution services."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta

import pytest
from app.core.security import hash_password
from app.db.models import (
    Goal,
    GoalMilestone,
    PlanningExecutionBatch,
    PlanningExecutionItem,
    PlanningExecutionResolution,
    PlanningPlan,
    PlanningPlanItem,
    Task,
    User,
    VerificationRecord,
)
from app.services.planning_context import build_planning_context
from app.services.planning_execution_errors import (
    ExecutionConflictError,
    ExecutionLeaseError,
    ExecutionNotFoundError,
    ExecutionStepSpec,
)
from app.services.planning_execution_prep import (
    cancel_execution_batch,
    prepare_execution_batch,
)
from app.services.planning_execution_runner import (
    claim_next_ready_item,
    finish_dispatched_item,
    recover_expired_lease,
    resolve_uncertain_item,
    run_execution_chunk,
    start_dispatched_item,
)
from app.services.planning_service import _lock_input_fence
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker


@pytest.fixture()
def pg_exec_factory(pg_test_url: str) -> Generator[sessionmaker[Session], None, None]:
    """Provide a clean paios_test sessionmaker for Stage 2 integration tests."""
    engine = create_engine(pg_test_url, pool_pre_ping=True)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "TRUNCATE TABLE "
                    "planning_execution_resolutions, planning_execution_items, "
                    "planning_execution_batches, planning_plan_items, planning_plans, "
                    "planning_input_fences, approval_requests, verification_records, "
                    "execution_records, plan_steps, plans, agent_runs, workflow_events, "
                    "workflows, goal_milestones, tasks, projects, goals, audit_events, "
                    "user_sessions, users "
                    "RESTART IDENTITY CASCADE"
                )
            )
        yield sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    finally:
        engine.dispose()


def _seed_pg_plan(
    factory: sessionmaker[Session],
    *,
    num_items: int = 1,
    suffix: str = "a",
) -> tuple[User, PlanningPlan, list[PlanningPlanItem]]:
    with factory() as db:
        user = User(
            id=uuid.uuid4(),
            email=f"pg-{suffix}-{uuid.uuid4().hex[:6]}@example.com",
            display_name="PG Owner",
            password_hash=hash_password("StrongPass123!"),
        )
        db.add(user)
        db.flush()

        goal = Goal(id=uuid.uuid4(), user_id=user.id, title="PG Goal")
        db.add(goal)
        db.flush()
        ms = GoalMilestone(id=uuid.uuid4(), goal_id=goal.id, user_id=user.id, title="PG MS")
        task = Task(id=uuid.uuid4(), user_id=user.id, goal_id=goal.id, title="PG Task")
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
            status="DRAFT",
            plan_version=1,
            source_state_hash=ctx.source_state_hash,
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
        db.add(plan)
        db.flush()

        plan_items: list[PlanningPlanItem] = []
        for idx in range(num_items):
            pi = PlanningPlanItem(
                id=uuid.uuid4(),
                plan_id=plan.id,
                user_id=user.id,
                task_id=task.id,
                task_title=f"PG Task {idx + 1}",
                milestone_id=ms.id,
                goal_id=goal.id,
                domain="personal",
                bucket="must_do",
                rank_position=idx + 1,
                priority_score=90.0 - idx,
            )
            plan_items.append(pi)
            db.add(pi)
        db.flush()
        plan.status = "APPROVED"
        plan.approved_at = datetime.now(UTC)
        _lock_input_fence(db, user_id=user.id)
        db.commit()
        db.expunge(user)
        db.expunge(plan)
        for pi in plan_items:
            db.expunge(pi)
        return user, plan, plan_items


def test_pg_concurrent_batch_preparation_and_idempotency(
    pg_exec_factory: sessionmaker[Session],
) -> None:
    user, plan, _ = _seed_pg_plan(pg_exec_factory, num_items=1)
    barrier = threading.Barrier(2)
    batch_ids: list[uuid.UUID] = []
    errors: list[str] = []
    lock = threading.Lock()

    def _prep(idem_key: str) -> None:
        with pg_exec_factory() as db:
            db.execute(text("SET lock_timeout = '5000ms'"))
            barrier.wait(timeout=5)
            try:
                b = prepare_execution_batch(
                    db, user=user, proposal_id=plan.id, idempotency_key=idem_key
                )
                db.commit()
                with lock:
                    batch_ids.append(b.id)
            except (ExecutionConflictError, IntegrityError) as exc:
                db.rollback()
                with lock:
                    errors.append(type(exc).__name__)

    # Same idempotency_key -> both return the same batch
    t1 = threading.Thread(target=_prep, args=("same-key",))
    t2 = threading.Thread(target=_prep, args=("same-key",))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert len(batch_ids) == 2
    assert batch_ids[0] == batch_ids[1]
    assert errors == []

    # Different idempotency_key on already-active item -> rejected
    batch_ids.clear()
    t3 = threading.Thread(target=_prep, args=("diff-key-1",))
    t4 = threading.Thread(target=_prep, args=("diff-key-2",))
    t3.start()
    t4.start()
    t3.join(timeout=10)
    t4.join(timeout=10)
    assert len(errors) == 2


def test_pg_competing_claims_and_tx4a_vs_recovery_race(
    pg_exec_factory: sessionmaker[Session],
) -> None:
    user, plan, _ = _seed_pg_plan(pg_exec_factory, num_items=1)
    with pg_exec_factory() as db:
        batch = prepare_execution_batch(
            db, user=user, proposal_id=plan.id, idempotency_key="race-claim"
        )
        db.commit()

    # Competing claims: only one runner acquires the lease and claims the item
    tok1 = uuid.uuid4()
    tok2 = uuid.uuid4()
    barrier = threading.Barrier(2)
    claimed: list[uuid.UUID | None] = []
    lease_errors: list[str] = []
    lock = threading.Lock()

    def _claim(tok: uuid.UUID, runner: str) -> None:
        barrier.wait(timeout=5)
        try:
            iid = claim_next_ready_item(
                pg_exec_factory, user=user, batch_id=batch.id, chunk_token=tok, runner_id=runner
            )
            with lock:
                claimed.append(iid)
        except (ExecutionLeaseError, ExecutionConflictError) as exc:
            with lock:
                lease_errors.append(type(exc).__name__)

    t1 = threading.Thread(target=_claim, args=(tok1, "runner-1"))
    t2 = threading.Thread(target=_claim, args=(tok2, "runner-2"))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert len(claimed) == 1 and claimed[0] is not None
    assert len(lease_errors) == 1

    winning_tok = tok1
    winning_runner = "runner-1"
    with pg_exec_factory() as db:
        b = db.get(PlanningExecutionBatch, batch.id)
        assert b is not None
        if b.active_chunk_token == tok2:
            winning_tok = tok2
            winning_runner = "runner-2"
        # Expire lease
        b.chunk_lease_acquired_at = datetime.now(UTC) - timedelta(seconds=65)
        b.chunk_lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
        db.commit()

    # Race Tx4a_start vs recover_expired_lease on expired lease:
    # Both serialize on Batch FOR UPDATE; Tx4a_start MUST abort with ExecutionLeaseError/ConflictError.
    race_barrier = threading.Barrier(2)
    tx4a_out: list[str] = []
    rec_out: list[str] = []

    def _try_tx4a() -> None:
        race_barrier.wait(timeout=5)
        try:
            start_dispatched_item(
                pg_exec_factory,
                user=user,
                batch_id=batch.id,
                item_id=claimed[0],  # type: ignore[arg-type]
                chunk_token=winning_tok,
                runner_id=winning_runner,
            )
            tx4a_out.append("started")
        except (ExecutionLeaseError, ExecutionConflictError) as exc:
            tx4a_out.append(type(exc).__name__)

    def _try_recover() -> None:
        race_barrier.wait(timeout=5)
        recover_expired_lease(pg_exec_factory, user=user, batch_id=batch.id)
        rec_out.append("recovered")

    ta = threading.Thread(target=_try_tx4a)
    tb = threading.Thread(target=_try_recover)
    ta.start()
    tb.start()
    ta.join(timeout=10)
    tb.join(timeout=10)
    assert rec_out == ["recovered"]
    assert len(tx4a_out) == 1 and tx4a_out[0] != "started"

    # Duplicate recovery is idempotent; item is FAILED / NOT_EXECUTED / retry_eligible=True
    recover_expired_lease(pg_exec_factory, user=user, batch_id=batch.id)
    with pg_exec_factory() as db:
        item = db.get(PlanningExecutionItem, claimed[0])
        assert item is not None
        assert item.execution_status == "FAILED"
        assert item.execution_outcome == "NOT_EXECUTED"
        assert item.retry_eligible is True


def test_pg_tx4b_vs_recovery_and_concurrent_resolution(
    pg_exec_factory: sessionmaker[Session],
) -> None:
    user, plan, _ = _seed_pg_plan(pg_exec_factory, num_items=1)
    with pg_exec_factory() as db:
        batch = prepare_execution_batch(
            db, user=user, proposal_id=plan.id, idempotency_key="tx4b-race"
        )
        db.commit()

    tok = uuid.uuid4()
    item_id = claim_next_ready_item(
        pg_exec_factory, user=user, batch_id=batch.id, chunk_token=tok, runner_id="r1"
    )
    assert item_id is not None
    dispatch = start_dispatched_item(
        pg_exec_factory,
        user=user,
        batch_id=batch.id,
        item_id=item_id,
        chunk_token=tok,
        runner_id="r1",
    )

    # Lease expires; recovery moves RUNNING -> OUTCOME_UNCERTAIN; Tx4b_finish returns fenced_expired
    with pg_exec_factory() as db:
        b = db.get(PlanningExecutionBatch, batch.id)
        assert b is not None
        b.chunk_lease_acquired_at = datetime.now(UTC) - timedelta(seconds=65)
        b.chunk_lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
        db.commit()

    recover_expired_lease(pg_exec_factory, user=user, batch_id=batch.id)
    fin = finish_dispatched_item(
        pg_exec_factory,
        user=user,
        batch_id=batch.id,
        dispatch=dispatch,
        chunk_token=tok,
        runner_id="r1",
        tool_output={"tool": "research.mock_search", "mock": True},
        tool_error=None,
    )
    assert fin == "fenced_expired"

    # Seed passed VerificationRecord so CONFIRMED_EXECUTED is valid, then race two concurrent resolutions
    with pg_exec_factory() as db:
        db.add(
            VerificationRecord(
                workflow_id=dispatch.workflow_id,
                plan_step_id=dispatch.plan_step_id,
                expected_result="ok",
                actual_result="ok",
                status="passed",
                evidence_json={"mock": True},
            )
        )
        db.commit()

    res_barrier = threading.Barrier(2)
    res_outcomes: list[str] = []
    lock = threading.Lock()

    def _resolve() -> None:
        with pg_exec_factory() as db:
            db.execute(text("SET lock_timeout = '5000ms'"))
            res_barrier.wait(timeout=5)
            try:
                resolve_uncertain_item(
                    db,
                    user=user,
                    batch_id=batch.id,
                    item_id=item_id,
                    resolution_outcome="CONFIRMED_EXECUTED",
                    evidence_type="mock_tool_execution_receipt",
                    proof_ref=f"wf:{dispatch.workflow_id};er:{dispatch.execution_record_id}",
                    evidence_json={"er": str(dispatch.execution_record_id)},
                    verification_passed=True,
                )
                db.commit()
                out = "ok"
            except (ExecutionConflictError, IntegrityError):
                db.rollback()
                out = "rejected"
            with lock:
                res_outcomes.append(out)

    r1 = threading.Thread(target=_resolve)
    r2 = threading.Thread(target=_resolve)
    r1.start()
    r2.start()
    r1.join(timeout=10)
    r2.join(timeout=10)
    assert sorted(res_outcomes) == ["ok", "rejected"]

    with pg_exec_factory() as db:
        rows = list(
            db.scalars(
                select(PlanningExecutionResolution).where(
                    PlanningExecutionResolution.execution_item_id == item_id
                )
            ).all()
        )
        assert len(rows) == 1
        assert rows[0].resolution_outcome == "CONFIRMED_EXECUTED"


def test_pg_chunking_cancel_terminal_partial_success_and_owner_isolation(
    pg_exec_factory: sessionmaker[Session],
) -> None:
    user_a, plan_a, items_a = _seed_pg_plan(pg_exec_factory, num_items=2, suffix="owner")
    user_b, _, _ = _seed_pg_plan(pg_exec_factory, num_items=1, suffix="other")

    with pg_exec_factory() as db:
        with pytest.raises(ExecutionNotFoundError):
            prepare_execution_batch(
                db, user=user_b, proposal_id=plan_a.id, idempotency_key="cross-user"
            )
        batch = prepare_execution_batch(
            db,
            user=user_a,
            proposal_id=plan_a.id,
            idempotency_key="chunk-2",
            item_specs={
                items_a[0].id: ExecutionStepSpec(tool_name="research.mock_search"),
                items_a[1].id: ExecutionStepSpec(
                    tool_name="workspace.mock_list", required_capability="workspace.read"
                ),
            },
        )
        db.commit()

    # Run bounded chunk of 1 item -> stays RUNNING with has_more_items=True
    chunk1 = run_execution_chunk(
        pg_exec_factory, user=user_a, batch_id=batch.id, runner_id="r1", max_items=1
    )
    assert chunk1.processed_in_chunk == 1
    assert chunk1.remaining_ready_items == 1
    assert chunk1.has_more_items is True
    assert chunk1.batch_status == "RUNNING"

    # Cancel remaining READY item -> PARTIAL_SUCCESS (terminal, cannot resume)
    with pg_exec_factory() as db:
        with pytest.raises(ExecutionNotFoundError):
            cancel_execution_batch(db, user=user_b, batch_id=batch.id)
        cancelled = cancel_execution_batch(db, user=user_a, batch_id=batch.id)
        db.commit()
        assert cancelled.status == "PARTIAL_SUCCESS"

    with pytest.raises(ExecutionConflictError):
        run_execution_chunk(
            pg_exec_factory, user=user_a, batch_id=batch.id, runner_id="r1", max_items=1
        )

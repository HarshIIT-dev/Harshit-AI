"""PostgreSQL 16 integration & concurrency tests for Phase 6D.3 Stage 2 execution services."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta

import pytest
from app.core.security import hash_password
from app.db.models import (
    ExecutionRecord,
    Goal,
    GoalMilestone,
    PlanningExecutionBatch,
    PlanningExecutionItem,
    PlanningExecutionResolution,
    PlanningPlan,
    PlanningPlanItem,
    PlanStep,
    Task,
    User,
    VerificationRecord,
    Workflow,
)
from app.orchestration.policy import compute_step_payload_hash
from app.services.planning_context import build_planning_context
from app.services.planning_execution_errors import (
    ExecutionConflictError,
    ExecutionLeaseError,
    ExecutionNotFoundError,
    ExecutionStepSpec,
)
from app.services.planning_execution_prep import (
    cancel_execution_batch,
    create_retry_batch,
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


def test_pg_verified_evidence_reconciliation(pg_exec_factory: sessionmaker[Session]) -> None:
    from app.services.planning_execution_reconciliation import reconcile_execution

    factory = pg_exec_factory
    user, plan, items = _seed_pg_plan(factory)
    with factory() as db:
        batch = prepare_execution_batch(db, user=user, proposal_id=plan.id, idempotency_key="pg-rec")
        db.commit()
        batch_id = batch.id
    run_execution_chunk(factory, user=user, batch_id=batch_id, runner_id="pg-rec-run")
    for _ in range(2):
        with factory() as db:
            reconcile_execution(db, user_id=user.id, batch_id=batch_id)
            db.commit()
            item = db.scalar(select(PlanningExecutionItem).where(
                PlanningExecutionItem.batch_id == batch_id
            ))
            assert item is not None and item.execution_status == "RECONCILED"
            milestone = db.get(GoalMilestone, items[0].milestone_id)
            assert milestone is not None
            assert milestone.evidence_status == "ready_for_review"
            assert len(milestone.evidence_json) == 1


def test_pg_report_job_worker_persists_result(
    pg_exec_factory: sessionmaker[Session], pg_test_url: str
) -> None:
    import os
    import subprocess
    import sys
    from pathlib import Path

    from app.api.v1.report_jobs import create_report_job, read_report_job
    from app.schemas.report_jobs import ReportJobRequest

    factory = pg_exec_factory
    user, plan, _ = _seed_pg_plan(factory)
    with factory.begin() as db:
        job = create_report_job(ReportJobRequest(kind="planning", source_id=plan.id), user, db)
    subprocess.run(
        [sys.executable, "-m", "app.workers.report_worker", "--once"],
        cwd=Path(__file__).resolve().parents[2] / "backend",
        env={**os.environ, "DATABASE_URL": pg_test_url},
        check=True,
        timeout=30,
    )
    with factory() as db:
        result = read_report_job(job.id, user, db)
        assert result.status == "COMPLETED"
        assert result.markdown and "# Planning report" in result.markdown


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
        er_row = db.get(ExecutionRecord, dispatch.execution_record_id)
        assert er_row is not None
        er_row.status = "succeeded"
        er_row.output_json = {
            "tool": "research.mock_search",
            "mock": True,
            "query": "",
            "results": [{"title": "PG", "snippet": "Evidence"}],
        }
        er_row.verification_status = "passed"
        er_row.finished_at = datetime.now(UTC)
        ver_rec = VerificationRecord(
            workflow_id=dispatch.workflow_id,
            plan_step_id=dispatch.plan_step_id,
            expected_result="ok",
            actual_result="ok",
            status="passed",
            evidence_json={
                "execution_record_id": str(dispatch.execution_record_id),
                "workflow_id": str(dispatch.workflow_id),
                "plan_id": str(dispatch.plan_id),
                "plan_step_id": str(dispatch.plan_step_id),
                "tool_name": dispatch.tool_name,
                "attempt_number": dispatch.attempt_number,
                "idempotency_key": dispatch.idempotency_key,
                "input_payload_hash": dispatch.input_payload_hash,
            },
        )
        db.add(ver_rec)
        db.commit()
        ver_id = ver_rec.id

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
                    proof_ref=f"wf:{dispatch.workflow_id};er:{dispatch.execution_record_id};vr:{ver_id}",
                    evidence_json={
                        "execution_record_id": str(dispatch.execution_record_id),
                        "verification_record_id": str(ver_id),
                        "workflow_id": str(dispatch.workflow_id),
                        "plan_id": str(dispatch.plan_id),
                        "plan_step_id": str(dispatch.plan_step_id),
                        "tool_name": dispatch.tool_name,
                        "attempt_number": dispatch.attempt_number,
                        "idempotency_key": dispatch.idempotency_key,
                        "input_payload_hash": dispatch.input_payload_hash,
                    },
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
        wf_settled = db.get(Workflow, dispatch.workflow_id)
        step_settled = db.get(PlanStep, dispatch.plan_step_id)
        item_settled = db.get(PlanningExecutionItem, item_id)
        batch_settled = db.get(PlanningExecutionBatch, batch.id)
        assert wf_settled is not None and wf_settled.state == "SUCCEEDED"
        assert step_settled is not None and step_settled.status == "verified"
        assert item_settled is not None and item_settled.execution_status == "VERIFIED"
        assert batch_settled is not None and batch_settled.status == "SUCCEEDED"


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


def test_pg_retry_attempt_identity_and_lock_order_no_deadlock(
    pg_exec_factory: sessionmaker[Session],
) -> None:
    # S2.1-H02: Full end-to-end PG retry attempt identity
    user, plan, items = _seed_pg_plan(pg_exec_factory, num_items=1, suffix="retry-id")
    with pg_exec_factory() as db:
        b1 = prepare_execution_batch(
            db,
            user=user,
            proposal_id=plan.id,
            idempotency_key="retry-id-b1",
            item_specs={items[0].id: ExecutionStepSpec(tool_args={"query": "retry-check"})},
        )
        db.commit()

    tok1 = uuid.uuid4()
    i1 = claim_next_ready_item(
        pg_exec_factory, user=user, batch_id=b1.id, chunk_token=tok1, runner_id="r1"
    )
    assert i1 is not None

    with pg_exec_factory() as db:
        b = db.get(PlanningExecutionBatch, b1.id)
        assert b is not None
        b.chunk_lease_acquired_at = datetime.now(UTC) - timedelta(seconds=65)
        b.chunk_lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
        db.commit()

    recover_expired_lease(pg_exec_factory, user=user, batch_id=b1.id)

    with pg_exec_factory() as db:
        b2, i2 = create_retry_batch(
            db,
            user=user,
            batch_id=b1.id,
            item_id=i1,
            idempotency_key="retry-id-b2",
            item_spec=ExecutionStepSpec(tool_args={"query": "retry-check"}),
        )
        db.commit()
        assert i2.attempt_number == 2

    tok2 = uuid.uuid4()
    claimed_i2 = claim_next_ready_item(
        pg_exec_factory, user=user, batch_id=b2.id, chunk_token=tok2, runner_id="r2"
    )
    assert claimed_i2 == i2.id

    disp2 = start_dispatched_item(
        pg_exec_factory, user=user, batch_id=b2.id, item_id=i2.id, chunk_token=tok2, runner_id="r2"
    )
    assert disp2.attempt_number == 2

    with pg_exec_factory() as db:
        er2 = db.get(ExecutionRecord, disp2.execution_record_id)
        step2 = db.get(PlanStep, disp2.plan_step_id)
        src_item = db.get(PlanningExecutionItem, i1)
        assert er2 is not None and step2 is not None and src_item is not None
        assert er2.attempt_number == 2
        assert er2.idempotency_key == f"{disp2.workflow_id}:{step2.id}:attempt:2"
        assert er2.input_payload_hash == compute_step_payload_hash(step2)
        assert src_item.attempt_number == 1 and src_item.execution_status == "FAILED"

    # Duplicate dispatch for same attempt rejected
    with pytest.raises(ExecutionConflictError):
        start_dispatched_item(
            pg_exec_factory,
            user=user,
            batch_id=b2.id,
            item_id=i2.id,
            chunk_token=tok2,
            runner_id="r2",
        )

    # S2.1-M01: Interleaving claim/Tx4a vs planning source update under lock_timeout (zero deadlocks)
    user_m, plan_m, _ = _seed_pg_plan(pg_exec_factory, num_items=1, suffix="lock-ord")
    with pg_exec_factory() as db:
        bm = prepare_execution_batch(
            db, user=user_m, proposal_id=plan_m.id, idempotency_key="lock-ord-b"
        )
        db.commit()

    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def _claim_and_dispatch() -> None:
        barrier.wait(timeout=5)
        try:
            tok = uuid.uuid4()
            cid = claim_next_ready_item(
                pg_exec_factory, user=user_m, batch_id=bm.id, chunk_token=tok, runner_id="rm"
            )
            if cid is not None:
                start_dispatched_item(
                    pg_exec_factory,
                    user=user_m,
                    batch_id=bm.id,
                    item_id=cid,
                    chunk_token=tok,
                    runner_id="rm",
                )
            with lock:
                outcomes.append("claimed_or_stale")
        except ExecutionConflictError:
            with lock:
                outcomes.append("conflict")

    def _lock_fence_and_plan() -> None:
        with pg_exec_factory() as db:
            db.execute(text("SET lock_timeout = '5000ms'"))
            barrier.wait(timeout=5)
            _lock_input_fence(db, user_id=user_m.id)
            p_row = db.scalar(
                select(PlanningPlan).where(PlanningPlan.id == plan_m.id).with_for_update()
            )
            assert p_row is not None
            db.commit()
            with lock:
                outcomes.append("plan_locked")

    ta = threading.Thread(target=_claim_and_dispatch)
    tb = threading.Thread(target=_lock_fence_and_plan)
    ta.start()
    tb.start()
    ta.join(timeout=10)
    tb.join(timeout=10)
    assert not ta.is_alive() and not tb.is_alive()
    assert len(outcomes) == 2 and "plan_locked" in outcomes


def test_pg_stage22_atomic_settlement_and_rollback_on_failure(
    pg_exec_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove CONFIRMED_EXECUTED atomically settles all tables and rolls back all on failure."""
    import app.services.planning_execution_runner as runner_mod

    user, plan, _ = _seed_pg_plan(pg_exec_factory, num_items=1, suffix="settle")
    with pg_exec_factory() as db:
        batch = prepare_execution_batch(
            db, user=user, proposal_id=plan.id, idempotency_key="pg-s22-settle"
        )
        db.commit()

    tok = uuid.uuid4()
    item_id = claim_next_ready_item(
        pg_exec_factory, user=user, batch_id=batch.id, chunk_token=tok, runner_id="r-s22"
    )
    assert item_id is not None
    dispatch = start_dispatched_item(
        pg_exec_factory,
        user=user,
        batch_id=batch.id,
        item_id=item_id,
        chunk_token=tok,
        runner_id="r-s22",
    )

    # Timeout via finish_dispatched_item -> OUTCOME_UNCERTAIN, no VerificationRecord
    fin = finish_dispatched_item(
        pg_exec_factory,
        user=user,
        batch_id=batch.id,
        dispatch=dispatch,
        chunk_token=tok,
        runner_id="r-s22",
        tool_output=None,
        tool_error="Tool 'research.mock_search' exceeded 0.1s timeout.",
        timed_out=True,
    )
    assert fin == "uncertain"

    # Seed authoritative completed ExecutionRecord (without VerificationRecord yet)
    with pg_exec_factory() as db:
        er = db.get(ExecutionRecord, dispatch.execution_record_id)
        assert er is not None
        er.status = "succeeded"
        er.output_json = {"tool": "research.mock_search", "mock": True, "query": "", "results": []}
        db.commit()

    ev = {
        "execution_record_id": str(dispatch.execution_record_id),
        "workflow_id": str(dispatch.workflow_id),
        "plan_id": str(dispatch.plan_id),
        "plan_step_id": str(dispatch.plan_step_id),
        "tool_name": dispatch.tool_name,
        "attempt_number": dispatch.attempt_number,
        "idempotency_key": dispatch.idempotency_key,
        "input_payload_hash": dispatch.input_payload_hash,
    }

    # Forced failure mid-settlement MUST roll back EVERY mutation
    def _boom(*_args: object, **_kwargs: object) -> str:
        raise RuntimeError("Simulated settlement failure")

    with monkeypatch.context() as mp:
        mp.setattr(runner_mod, "aggregate_batch_status", _boom)
        with pg_exec_factory() as db:
            with pytest.raises(RuntimeError, match="Simulated settlement failure"):
                resolve_uncertain_item(
                    db,
                    user=user,
                    batch_id=batch.id,
                    item_id=item_id,
                    resolution_outcome="CONFIRMED_EXECUTED",
                    evidence_type="mock_tool_execution_receipt",
                    proof_ref=f"wf:{dispatch.workflow_id};er:{dispatch.execution_record_id}",
                    evidence_json=ev,
                    verification_passed=False,
                )
            db.rollback()

    with pg_exec_factory() as db:
        it_pre = db.get(PlanningExecutionItem, item_id)
        wf_pre = db.get(Workflow, dispatch.workflow_id)
        step_pre = db.get(PlanStep, dispatch.plan_step_id)
        er_pre = db.get(ExecutionRecord, dispatch.execution_record_id)
        b_pre = db.get(PlanningExecutionBatch, batch.id)
        vr_pre = db.scalar(
            select(VerificationRecord).where(VerificationRecord.workflow_id == dispatch.workflow_id)
        )
        res_pre = list(
            db.scalars(
                select(PlanningExecutionResolution).where(
                    PlanningExecutionResolution.execution_item_id == item_id
                )
            ).all()
        )
        assert it_pre is not None and it_pre.execution_status == "OUTCOME_UNCERTAIN"
        assert wf_pre is not None and wf_pre.state == "RUNNING"
        assert step_pre is not None and step_pre.status == "running"
        assert er_pre is not None and er_pre.verification_status is None
        assert b_pre is not None and b_pre.status == "RUNNING"
        assert vr_pre is None
        assert res_pre == []

    # Clean settlement commits all 7 entities atomically
    with pg_exec_factory() as db:
        resolve_uncertain_item(
            db,
            user=user,
            batch_id=batch.id,
            item_id=item_id,
            resolution_outcome="CONFIRMED_EXECUTED",
            evidence_type="mock_tool_execution_receipt",
            proof_ref=f"wf:{dispatch.workflow_id};er:{dispatch.execution_record_id}",
            evidence_json=ev,
            verification_passed=False,
        )
        db.commit()

    with pg_exec_factory() as db:
        it_ok = db.get(PlanningExecutionItem, item_id)
        wf_ok = db.get(Workflow, dispatch.workflow_id)
        step_ok = db.get(PlanStep, dispatch.plan_step_id)
        er_ok = db.get(ExecutionRecord, dispatch.execution_record_id)
        b_ok = db.get(PlanningExecutionBatch, batch.id)
        vr_ok = db.scalar(
            select(VerificationRecord).where(VerificationRecord.workflow_id == dispatch.workflow_id)
        )
        res_ok = list(
            db.scalars(
                select(PlanningExecutionResolution).where(
                    PlanningExecutionResolution.execution_item_id == item_id
                )
            ).all()
        )
        assert it_ok is not None and it_ok.execution_status == "FAILED"
        assert it_ok.execution_outcome == "EXECUTED"
        assert it_ok.verification_outcome == "FAILED"
        assert it_ok.retry_eligible is False
        assert wf_ok is not None and wf_ok.state == "FAILED"
        assert step_ok is not None and step_ok.status == "failed"
        assert er_ok is not None and er_ok.verification_status == "failed"
        assert er_ok.finished_at is not None
        assert b_ok is not None and b_ok.status == "FAILED"
        assert vr_ok is not None and vr_ok.status == "failed"
        assert vr_ok.evidence_json.get("execution_record_id") == str(dispatch.execution_record_id)
        assert len(res_ok) == 1 and res_ok[0].resolution_outcome == "CONFIRMED_EXECUTED"


def test_pg_stage23_genuine_late_result_capture_and_reconciliation(
    pg_exec_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Section 4A: Real tool exceeds timeout, finishes later, captured & reconciled on PG16."""
    import time

    from app.db.models import AuditEvent
    from app.orchestration.executor import _MOCK_TOOL_REGISTRY

    orig_search = _MOCK_TOOL_REGISTRY["research.mock_search"]
    gate = threading.Event()

    def _delayed_real_search(args: dict[str, object]) -> dict[str, object]:
        gate.wait(timeout=3.0)
        return orig_search(args)

    monkeypatch.setitem(_MOCK_TOOL_REGISTRY, "research.mock_search", _delayed_real_search)

    user, plan, items = _seed_pg_plan(pg_exec_factory, num_items=1, suffix="s23-late")
    with pg_exec_factory() as db:
        batch = prepare_execution_batch(
            db,
            user=user,
            proposal_id=plan.id,
            idempotency_key="pg-s23-late",
            item_specs={items[0].id: ExecutionStepSpec(tool_args={"query": "genuine-late"})},
        )
        db.commit()

    # Chunk times out on tool -> OUTCOME_UNCERTAIN, ExecutionRecord(status='timed_out')
    res = run_execution_chunk(
        pg_exec_factory,
        user=user,
        batch_id=batch.id,
        runner_id="r-late",
        timeout_seconds=0.1,
    )
    assert len(res.item_outcomes) == 1
    item_id, outcome = res.item_outcomes[0]
    assert outcome == "uncertain"
    assert res.batch_status == "RUNNING"

    # Unblock the real worker thread so it completes and triggers late_result_callback
    gate.set()

    er_id: uuid.UUID | None = None
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        with pg_exec_factory() as db:
            it = db.get(PlanningExecutionItem, item_id)
            assert it is not None and it.workflow_id is not None
            er = db.scalar(
                select(ExecutionRecord).where(ExecutionRecord.workflow_id == it.workflow_id)
            )
            if er is not None and er.status == "succeeded":
                er_id = er.id
                break
        time.sleep(0.05)

    assert er_id is not None, "Late worker result was not captured on ExecutionRecord."

    # Before reconciliation, item MUST still be OUTCOME_UNCERTAIN and workflow RUNNING
    with pg_exec_factory() as db:
        it = db.get(PlanningExecutionItem, item_id)
        assert it is not None and it.execution_status == "OUTCOME_UNCERTAIN"
        assert it.workflow_id is not None
        wf = db.get(Workflow, it.workflow_id)
        assert wf is not None and wf.state == "RUNNING"
        step = db.scalar(
            select(PlanStep).join(
                ExecutionRecord, ExecutionRecord.plan_step_id == PlanStep.id
            ).where(ExecutionRecord.id == er_id)
        )
        er = db.get(ExecutionRecord, er_id)
        assert step is not None and er is not None and er.plan_id is not None
        assert er.verification_status is None
        assert (
            db.scalar(
                select(AuditEvent).where(
                    AuditEvent.event_type == "planning_execution.late_result_captured",
                    AuditEvent.entity_id == str(er.id),
                )
            )
            is not None
        )

        # Reconcile via real service path WITHOUT caller verification_passed
        resolve_uncertain_item(
            db,
            user=user,
            batch_id=batch.id,
            item_id=item_id,
            resolution_outcome="CONFIRMED_EXECUTED",
            evidence_type="late_worker_capture",
            proof_ref=f"wf:{wf.id};er:{er.id}",
            evidence_json={
                "execution_record_id": str(er.id),
                "workflow_id": str(wf.id),
                "plan_id": str(er.plan_id),
                "plan_step_id": str(step.id),
                "tool_name": er.tool_name,
                "attempt_number": er.attempt_number,
                "idempotency_key": er.idempotency_key,
                "input_payload_hash": er.input_payload_hash,
            },
        )
        db.commit()

    # Verify all 7 tables settled consistently
    with pg_exec_factory() as db:
        it_f = db.get(PlanningExecutionItem, item_id)
        assert it_f is not None and it_f.workflow_id is not None
        wf_f = db.get(Workflow, it_f.workflow_id)
        er_f = db.get(ExecutionRecord, er_id)
        step_f = db.get(PlanStep, er_f.plan_step_id) if er_f else None
        vr_f = db.scalar(
            select(VerificationRecord).where(VerificationRecord.workflow_id == it_f.workflow_id)
        )
        res_f = db.scalar(
            select(PlanningExecutionResolution).where(
                PlanningExecutionResolution.execution_item_id == item_id
            )
        )
        b_f = db.get(PlanningExecutionBatch, batch.id)

        assert it_f.execution_status == "VERIFIED"
        assert it_f.execution_outcome == "EXECUTED"
        assert it_f.verification_outcome == "PASSED"
        assert it_f.retry_eligible is False
        assert wf_f is not None and wf_f.state == "SUCCEEDED"
        assert step_f is not None and step_f.status == "verified"
        assert er_f is not None and er_f.status == "succeeded" and er_f.verification_status == "passed"
        assert vr_f is not None and vr_f.status == "passed"
        assert vr_f.evidence_json.get("execution_record_id") == str(er_id)
        assert vr_f.evidence_json.get("criteria_evaluated_scope") == "fixed_tool_contract_only"
        assert res_f is not None and res_f.resolution_outcome == "CONFIRMED_EXECUTED"
        assert b_f is not None and b_f.status == "SUCCEEDED"


def test_pg_stage23_worker_completion_after_lease_expiry_captures_without_overwriting(
    pg_exec_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Worker finishes normally after lease expired & recovery ran: captured, not overwritten."""
    from app.orchestration.executor import _MOCK_TOOL_REGISTRY

    orig_search = _MOCK_TOOL_REGISTRY["research.mock_search"]

    user, plan, items = _seed_pg_plan(pg_exec_factory, num_items=1, suffix="s23-fenced")
    with pg_exec_factory() as db:
        batch = prepare_execution_batch(
            db,
            user=user,
            proposal_id=plan.id,
            idempotency_key="pg-s23-fenced",
            item_specs={items[0].id: ExecutionStepSpec(tool_args={"query": "fenced-late"})},
        )
        db.commit()

    def _expire_and_recover_during_tool(args: dict[str, object]) -> dict[str, object]:
        with pg_exec_factory() as db:
            b = db.get(PlanningExecutionBatch, batch.id)
            assert b is not None
            b.chunk_lease_acquired_at = datetime.now(UTC) - timedelta(seconds=65)
            b.chunk_lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
            db.commit()
        recover_expired_lease(pg_exec_factory, user=user, batch_id=batch.id)
        return orig_search(args)

    monkeypatch.setitem(_MOCK_TOOL_REGISTRY, "research.mock_search", _expire_and_recover_during_tool)

    res = run_execution_chunk(
        pg_exec_factory, user=user, batch_id=batch.id, runner_id="r-fenced", timeout_seconds=5.0
    )
    assert res.fenced_out is True
    assert res.item_outcomes[0][1] == "fenced_expired"
    item_id = res.item_outcomes[0][0]

    with pg_exec_factory() as db:
        it = db.get(PlanningExecutionItem, item_id)
        assert it is not None
        assert it.execution_status == "OUTCOME_UNCERTAIN"
        assert it.retry_eligible is False
        er = db.scalar(select(ExecutionRecord).where(ExecutionRecord.workflow_id == it.workflow_id))
        assert er is not None and er.status == "succeeded" and er.verification_status is None
        assert isinstance(er.output_json, dict) and er.output_json.get("query") == "fenced-late"

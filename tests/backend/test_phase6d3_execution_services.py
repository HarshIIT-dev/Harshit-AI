"""Focused unit tests for Phase 6D.3 Stage 2 execution foundation services."""

from __future__ import annotations

import dataclasses
import threading
import time
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from app.core.security import hash_password
from app.db.base import Base
from app.db.models import (
    ApprovalRequest,
    AuditEvent,
    ExecutionRecord,
    Goal,
    GoalMilestone,
    PlanningExecutionBatch,
    PlanningExecutionItem,
    PlanningPlan,
    PlanningPlanItem,
    PlanStep,
    Task,
    User,
    VerificationRecord,
    Workflow,
)
from app.orchestration.executor import _MOCK_TOOL_REGISTRY
from app.orchestration.policy import compute_step_payload_hash
from app.services.planning_execution_errors import (
    MAX_OUTSTANDING_TOOL_INVOCATIONS,
    MAX_TOOL_WORKERS,
    ExecutionAuthorizationError,
    ExecutionConflictError,
    ExecutionLeaseError,
    ExecutionStepSpec,
    ExecutionValidationError,
)
from app.services.planning_execution_prep import (
    cancel_execution_batch,
    create_retry_batch,
    prepare_execution_batch,
    resolve_execution_approval,
)
from app.services.planning_execution_runner import (
    BoundedToolExecutor,
    aggregate_batch_status,
    capture_late_tool_result,
    claim_next_ready_item,
    finish_dispatched_item,
    get_tool_worker_stats,
    invoke_registered_mock_tool,
    recover_expired_lease,
    resolve_uncertain_item,
    run_execution_chunk,
    start_dispatched_item,
)
from app.services.planning_service import _lock_input_fence
from sqlalchemy import Engine, create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool


def _make_sqlite_factory() -> tuple[Engine, sessionmaker[Session]]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def test_execution_history_views() -> None:
    from app.api.v1.planning_execution import get_execution, list_executions

    engine, factory = _make_sqlite_factory()
    try:
        with factory() as db:
            user, plan, items, _ = _seed_approved_plan(db)
            assert list_executions(plan.id, user, db) == []
            batch = prepare_execution_batch(
                db,
                user=user,
                proposal_id=plan.id,
                idempotency_key="history-1",
                item_specs={items[0].id: ExecutionStepSpec(tool_name="research.mock_search")},
            )
            db.commit()
            history = list_executions(plan.id, user, db)
            assert len(history) == 1
            assert history[0].id == batch.id
            assert history[0].items[0].planning_plan_item_id == items[0].id
            assert get_execution(batch.id, user, db) == history[0]
            assert list_executions(plan.id, user, db, limit=1, offset=1) == []
    finally:
        engine.dispose()


def test_execution_application_commands() -> None:
    from types import SimpleNamespace

    from app.api.v1.planning_execution import (
        cancel_execution,
        prepare_execution,
        run_execution,
    )
    from app.schemas.planning_execution import (
        PrepareExecutionRequest,
        RunExecutionRequest,
    )

    engine, factory = _make_sqlite_factory()
    try:
        with factory() as db:
            user, plan, _, _ = _seed_approved_plan(db)
            batch = prepare_execution(plan.id, PrepareExecutionRequest(idempotency_key="api-1"), user, db)
            db.commit()
            assert batch.status == "AUTHORIZED"
            request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(session_factory=factory)))
            result = run_execution(batch.id, RunExecutionRequest(max_items=1), request, user)
            assert result.batch_id == batch.id
            assert result.processed_in_chunk == 1
            assert result.batch_status == "SUCCEEDED"

        with factory() as db:
            user, plan, _, _ = _seed_approved_plan(db)
            batch = prepare_execution(plan.id, PrepareExecutionRequest(idempotency_key="api-2"), user, db)
            cancelled = cancel_execution(batch.id, user, db)
            assert cancelled.status == "CANCELLED"
    finally:
        engine.dispose()


def test_execution_approval_application_view() -> None:
    from app.api.v1.planning_execution import decide_execution_approval, get_execution
    from app.schemas.planning_execution import ExecutionApprovalDecision

    engine, factory = _make_sqlite_factory()
    try:
        with factory() as db:
            user, plan, items, _ = _seed_approved_plan(db)
            batch = prepare_execution_batch(
                db, user=user, proposal_id=plan.id, idempotency_key="approval-view",
                item_specs={items[0].id: ExecutionStepSpec(
                    tool_name="research.mock_search", required_capability="external.draft",
                    risk_class="A2",
                )},
            )
            view = get_execution(batch.id, user, db)
            approval = view.items[0].pending_approval
            assert approval is not None
            assert approval.capability == "external.draft"
            updated = decide_execution_approval(
                batch.id, approval.id, ExecutionApprovalDecision(decision="approve"), user, db
            )
            assert updated.status == "AUTHORIZED"
            assert updated.items[0].pending_approval is None
    finally:
        engine.dispose()


def test_verified_execution_reconciles_milestone_once() -> None:
    from app.api.v1.planning_execution import reconcile_execution_batch

    engine, factory = _make_sqlite_factory()
    try:
        with factory() as db:
            user, plan, items, _ = _seed_approved_plan(db)
            batch = prepare_execution_batch(db, user=user, proposal_id=plan.id, idempotency_key="rec")
            db.commit()
            user_id, batch_id, milestone_id = user.id, batch.id, items[0].milestone_id
        run_execution_chunk(factory, user=user, batch_id=batch_id, runner_id="test")
        with factory() as db:
            user = db.get(User, user_id)
            assert user is not None
            first = reconcile_execution_batch(batch_id, user, db)
            db.commit()
            assert first.items[0].execution_status == "RECONCILED"
            milestone = db.get(GoalMilestone, milestone_id)
            assert milestone is not None
            assert milestone.evidence_status == "ready_for_review"
            assert milestone.status != "completed"
            assert len(milestone.evidence_json) == 1
            reconcile_execution_batch(batch_id, user, db)
            db.commit()
            assert len(milestone.evidence_json) == 1
    finally:
        engine.dispose()


def test_planning_report_endpoint_returns_snapshot() -> None:
    from app.api.v1.planning import get_proposal_report

    engine, factory = _make_sqlite_factory()
    try:
        with factory() as db:
            user, plan, _, _ = _seed_approved_plan(db)
            report = get_proposal_report(plan.id, user, db)
            assert report.proposal_id == plan.id
            assert "# Planning report" in report.markdown
            assert "Task 1" in report.markdown
    finally:
        engine.dispose()


def test_execution_report_endpoint_returns_batch_snapshot() -> None:
    from app.api.v1.planning_execution import get_execution_report

    engine, factory = _make_sqlite_factory()
    try:
        with factory() as db:
            user, plan, _, _ = _seed_approved_plan(db)
            batch = prepare_execution_batch(db, user=user, proposal_id=plan.id, idempotency_key="report")
            report = get_execution_report(batch.id, user, db)
            assert report.batch_id == batch.id
            assert "# Execution report" in report.markdown
            assert "Status: AUTHORIZED" in report.markdown
    finally:
        engine.dispose()


def test_report_job_endpoints_capture_planning_and_execution() -> None:
    from app.api.v1.report_jobs import create_report_job, read_report_job
    from app.schemas.report_jobs import ReportJobRequest
    from app.services.report_jobs import process_next_report_job

    engine, factory = _make_sqlite_factory()
    try:
        with factory() as db:
            user, plan, _, _ = _seed_approved_plan(db)
            batch = prepare_execution_batch(db, user=user, proposal_id=plan.id, idempotency_key="jobs")
            db.flush()
            planning = create_report_job(ReportJobRequest(kind="planning", source_id=plan.id), user, db)
            execution = create_report_job(
                ReportJobRequest(kind="execution", source_id=batch.id), user, db
            )
            assert planning.status == execution.status == "QUEUED"
            user_id = user.id
            db.commit()
        for _ in range(2):
            with factory.begin() as db:
                assert process_next_report_job(db)
        with factory() as db:
            user = db.get(User, user_id)
            assert user is not None
            assert "# Planning report" in (read_report_job(planning.id, user, db).markdown or "")
            assert "# Execution report" in (read_report_job(execution.id, user, db).markdown or "")
    finally:
        engine.dispose()


def _seed_approved_plan(
    db: Session,
    *,
    num_items: int = 1,
    include_blocked: bool = False,
    stale: bool = False,
    expired: bool = False,
    status: str = "APPROVED",
) -> tuple[User, PlanningPlan, list[PlanningPlanItem], Task]:
    user = User(
        id=uuid.uuid4(),
        email=f"u-{uuid.uuid4().hex[:8]}@example.com",
        display_name="Owner",
        password_hash=hash_password("StrongPass123!"),
    )
    db.add(user)
    db.flush()

    goal = Goal(id=uuid.uuid4(), user_id=user.id, title="Goal")
    db.add(goal)
    db.flush()

    ms = GoalMilestone(id=uuid.uuid4(), goal_id=goal.id, user_id=user.id, title="MS")
    task = Task(id=uuid.uuid4(), user_id=user.id, goal_id=goal.id, title="Task 1", status="pending")
    db.add_all([ms, task])
    db.flush()

    from app.services.planning_context import build_planning_context

    ctx = build_planning_context(
        db,
        user=user,
        horizon="daily",
        start_date=date.today(),
        end_date=date.today(),
    )
    now = datetime.now(UTC)
    plan = PlanningPlan(
        id=uuid.uuid4(),
        user_id=user.id,
        horizon="daily",
        start_date=date.today(),
        end_date=date.today(),
        status=status,
        plan_version=1,
        source_state_hash=("b" * 64) if stale else ctx.source_state_hash,
        expires_at=(now - timedelta(minutes=5)) if expired else (now + timedelta(days=1)),
    )
    db.add(plan)
    db.flush()

    plan_items: list[PlanningPlanItem] = []
    for idx in range(num_items):
        pi = PlanningPlanItem(
            id=uuid.uuid4(),
            plan_id=plan.id,
            user_id=user.id,
            task_id=None if (include_blocked and idx == num_items - 1) else task.id,
            task_title=f"Task {idx + 1}",
            milestone_id=ms.id,
            goal_id=goal.id,
            domain="personal",
            bucket="blocked" if (include_blocked and idx == num_items - 1) else "must_do",
            rank_position=idx + 1,
            priority_score=90.0 - idx,
        )
        plan_items.append(pi)
        db.add(pi)
    _lock_input_fence(db, user_id=user.id)
    db.commit()
    return user, plan, plan_items, task


def test_prepare_batch_eligibility_idempotency_and_freshness() -> None:
    _, factory = _make_sqlite_factory()
    with factory() as db:
        user, plan, items, _ = _seed_approved_plan(db, num_items=2, include_blocked=True)
        batch = prepare_execution_batch(
            db,
            user=user,
            proposal_id=plan.id,
            idempotency_key="prep-1",
            item_specs={items[0].id: ExecutionStepSpec(tool_name="research.mock_search")},
        )
        db.commit()
        assert batch.status == "AUTHORIZED"
        assert batch.total_items == 2
        assert batch.eligible_items == 1
        assert batch.blocked_items == 1

        # Idempotent replay returns same batch
        same = prepare_execution_batch(
            db, user=user, proposal_id=plan.id, idempotency_key="prep-1"
        )
        assert same.id == batch.id

        # Same idempotency_key for different proposal fails
        with pytest.raises(ExecutionConflictError):
            prepare_execution_batch(
                db, user=user, proposal_id=uuid.uuid4(), idempotency_key="prep-1"
            )

    # Stale, expired, and unapproved plans rejected
    with factory() as db:
        u2, p_stale, _, _ = _seed_approved_plan(db, stale=True)
        with pytest.raises(ExecutionConflictError):
            prepare_execution_batch(db, user=u2, proposal_id=p_stale.id, idempotency_key="s1")

        u3, p_exp, _, _ = _seed_approved_plan(db, expired=True)
        with pytest.raises(ExecutionConflictError):
            prepare_execution_batch(db, user=u3, proposal_id=p_exp.id, idempotency_key="e1")

        u4, p_draft, _, _ = _seed_approved_plan(db, status="DRAFT")
        with pytest.raises(ExecutionConflictError):
            prepare_execution_batch(db, user=u4, proposal_id=p_draft.id, idempotency_key="d1")


def test_policy_a0_a1_a2_a3_and_unregistered_tool_denial() -> None:
    _, factory = _make_sqlite_factory()
    with factory() as db:
        user, plan, items, _ = _seed_approved_plan(db, num_items=3)
        batch = prepare_execution_batch(
            db,
            user=user,
            proposal_id=plan.id,
            idempotency_key="policy-1",
            item_specs={
                items[0].id: ExecutionStepSpec(
                    tool_name="research.mock_search",
                    required_capability="external.draft",
                    risk_class="A2",
                ),
                items[1].id: ExecutionStepSpec(
                    tool_name="research.mock_search",
                    required_capability="restricted.high_impact",
                    risk_class="A3",
                ),
                items[2].id: ExecutionStepSpec(
                    tool_name="shell.exec",
                    required_capability="research.read",
                    risk_class="A0",
                ),
            },
        )
        db.commit()
        assert batch.status == "AWAITING_AUTHORIZATION"
        assert batch.eligible_items == 1
        assert batch.blocked_items == 2

        approval = db.scalar(select(ApprovalRequest).where(ApprovalRequest.user_id == user.id))
        assert approval is not None
        resolve_execution_approval(
            db, user=user, batch_id=batch.id, approval_id=approval.id, decision="approve"
        )
        db.commit()
        db.refresh(batch)
        assert batch.status == "AUTHORIZED"

    with pytest.raises(ExecutionAuthorizationError):
        invoke_registered_mock_tool("shell.exec", {})


def test_lease_fencing_tx4a_tx4b_recovery_and_no_auto_task_completion() -> None:
    _, factory = _make_sqlite_factory()
    with factory() as db:
        user, plan, _, task = _seed_approved_plan(db, num_items=1)
        batch = prepare_execution_batch(
            db, user=user, proposal_id=plan.id, idempotency_key="run-1"
        )
        db.commit()

    # Run full chunk cleanly
    res = run_execution_chunk(factory, user=user, batch_id=batch.id, runner_id="runner-1")
    assert res.batch_status == "SUCCEEDED"
    assert res.item_outcomes[0][1] == "verified"

    with factory() as db:
        db_task = db.get(Task, task.id)
        assert db_task is not None
        assert db_task.status == "pending"  # Never auto-completed
        audit_events = list(
            db.scalars(select(AuditEvent.event_type).where(AuditEvent.actor_id == user.id)).all()
        )
        assert "planning_execution.prepared" in audit_events
        assert "planning_execution.item_claimed" in audit_events
        assert "planning_execution.item_dispatched" in audit_events
        assert "planning_execution.item_verified" in audit_events


def test_expired_lease_tx4b_fencing_recovery_and_resolution_rules() -> None:
    _, factory = _make_sqlite_factory()
    with factory() as db:
        user, plan, _, _ = _seed_approved_plan(db, num_items=1)
        batch = prepare_execution_batch(
            db, user=user, proposal_id=plan.id, idempotency_key="lease-1"
        )
        db.commit()

    tok = uuid.uuid4()
    item_id = claim_next_ready_item(
        factory, user=user, batch_id=batch.id, chunk_token=tok, runner_id="r1"
    )
    assert item_id is not None

    # Wrong token / owner rejected at claim and Tx4a_start
    with pytest.raises(ExecutionLeaseError):
        claim_next_ready_item(
            factory, user=user, batch_id=batch.id, chunk_token=uuid.uuid4(), runner_id="r2"
        )
    with pytest.raises(ExecutionLeaseError):
        start_dispatched_item(
            factory,
            user=user,
            batch_id=batch.id,
            item_id=item_id,
            chunk_token=uuid.uuid4(),
            runner_id="r1",
        )

    dispatch = start_dispatched_item(
        factory, user=user, batch_id=batch.id, item_id=item_id, chunk_token=tok, runner_id="r1"
    )

    # Expire lease manually while RUNNING/DISPATCHED
    with factory() as db:
        b = db.get(PlanningExecutionBatch, batch.id)
        assert b is not None
        b.chunk_lease_acquired_at = datetime.now(UTC) - timedelta(seconds=65)
        b.chunk_lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
        db.commit()

    # Tx4b_finish MUST refuse ordinary completion even with matching token/owner
    finish_state = finish_dispatched_item(
        factory,
        user=user,
        batch_id=batch.id,
        dispatch=dispatch,
        chunk_token=tok,
        runner_id="r1",
        tool_output={"tool": "research.mock_search", "mock": True},
        tool_error=None,
    )
    assert finish_state == "fenced_expired"

    # Recovery transitions RUNNING -> OUTCOME_UNCERTAIN (never retryable)
    recovered = recover_expired_lease(factory, user=user, batch_id=batch.id)
    assert recovered.active_chunk_token is None

    with factory() as db:
        item = db.get(PlanningExecutionItem, item_id)
        assert item is not None
        assert item.execution_status == "OUTCOME_UNCERTAIN"
        assert item.retry_eligible is False

        # CONFIRMED_NOT_EXECUTED rejected because ExecutionRecord exists
        with pytest.raises(ExecutionValidationError):
            resolve_uncertain_item(
                db,
                user=user,
                batch_id=batch.id,
                item_id=item.id,
                resolution_outcome="CONFIRMED_NOT_EXECUTED",
                evidence_type="user_ack",
                proof_ref="ack:1",
                evidence_json={"note": "trust me"},
            )

        # STILL_UNKNOWN remains non-retryable, then superseded by CONFIRMED_EXECUTED (failed verif)
        resolve_uncertain_item(
            db,
            user=user,
            batch_id=batch.id,
            item_id=item.id,
            resolution_outcome="STILL_UNKNOWN",
            evidence_type="inspection",
            proof_ref="insp:1",
            evidence_json={"note": "investigating"},
        )
        assert item.retry_eligible is False

        step = db.get(PlanStep, dispatch.plan_step_id)
        assert step is not None
        expected_hash = compute_step_payload_hash(step)
        auth_ev = {
            "execution_record_id": str(dispatch.execution_record_id),
            "workflow_id": str(dispatch.workflow_id),
            "plan_id": str(dispatch.plan_id),
            "plan_step_id": str(dispatch.plan_step_id),
            "tool_name": dispatch.tool_name,
            "attempt_number": dispatch.attempt_number,
            "idempotency_key": dispatch.idempotency_key,
            "input_payload_hash": expected_hash,
        }

        # Stage 2.2: ExecutionRecord(status='started') proves dispatch only, NOT execution
        with pytest.raises(ExecutionValidationError):
            resolve_uncertain_item(
                db,
                user=user,
                batch_id=batch.id,
                item_id=item.id,
                resolution_outcome="CONFIRMED_EXECUTED",
                evidence_type="mock_tool_execution_receipt",
                proof_ref=f"wf:{dispatch.workflow_id};er:{dispatch.execution_record_id}",
                evidence_json=auth_ev,
                verification_passed=False,
                supersession_reason="Started record is not execution proof",
            )

        # Persist authoritative completed ExecutionRecord output
        er_row = db.get(ExecutionRecord, dispatch.execution_record_id)
        assert er_row is not None
        er_row.status = "succeeded"
        er_row.output_json = {"tool": "research.mock_search", "mock": True, "query": "", "results": []}
        er_row.finished_at = datetime.now(UTC)
        db.flush()

        # S2.1-H01 / Stage 2.2 negative tests: tampered evidence fields must fail closed
        for bad_field, bad_val in (
            ("workflow_id", str(uuid.uuid4())),
            ("plan_id", str(uuid.uuid4())),
            ("execution_record_id", str(uuid.uuid4())),
            ("plan_step_id", str(uuid.uuid4())),
            ("tool_name", "workspace.mock_list"),
            ("attempt_number", 99),
            ("idempotency_key", "wrong-key"),
            ("input_payload_hash", "0" * 64),
        ):
            tampered = {**auth_ev, bad_field: bad_val}
            with pytest.raises(ExecutionValidationError):
                resolve_uncertain_item(
                    db,
                    user=user,
                    batch_id=batch.id,
                    item_id=item.id,
                    resolution_outcome="CONFIRMED_EXECUTED",
                    evidence_type="mock_tool_execution_receipt",
                    proof_ref=f"wf:{dispatch.workflow_id};er:{dispatch.execution_record_id}",
                    evidence_json=tampered,
                    verification_passed=False,
                    supersession_reason="Tampered test",
                )

        # Missing/mismatched verification_record_id rejected when verification_passed=True
        with pytest.raises(ExecutionValidationError):
            resolve_uncertain_item(
                db,
                user=user,
                batch_id=batch.id,
                item_id=item.id,
                resolution_outcome="CONFIRMED_EXECUTED",
                evidence_type="mock_tool_execution_receipt",
                proof_ref=f"wf:{dispatch.workflow_id};er:{dispatch.execution_record_id}",
                evidence_json={**auth_ev, "verification_record_id": str(uuid.uuid4())},
                verification_passed=True,
                supersession_reason="Missing verification record",
            )

        resolve_uncertain_item(
            db,
            user=user,
            batch_id=batch.id,
            item_id=item.id,
            resolution_outcome="CONFIRMED_EXECUTED",
            evidence_type="mock_tool_execution_receipt",
            proof_ref=f"wf:{dispatch.workflow_id};er:{dispatch.execution_record_id}",
            evidence_json=auth_ev,
            verification_passed=False,
            supersession_reason="Confirmed mock tool ran without verification pass.",
        )
        db.commit()
        assert item.execution_status == "FAILED"
        assert item.execution_outcome == "EXECUTED"
        assert item.retry_eligible is False
        wf_row = db.get(Workflow, dispatch.workflow_id)
        assert wf_row is not None and wf_row.state == "FAILED"
        assert step.status == "failed"

        # Confirmed resolution is immutable and retry is blocked
        with pytest.raises(ExecutionConflictError):
            create_retry_batch(
                db, user=user, batch_id=batch.id, item_id=item.id, idempotency_key="retry-nope"
            )


def test_claimed_recovery_retry_and_batch_aggregation() -> None:
    _, factory = _make_sqlite_factory()
    with factory() as db:
        user, plan, _, _ = _seed_approved_plan(db, num_items=1)
        batch = prepare_execution_batch(
            db, user=user, proposal_id=plan.id, idempotency_key="claim-rec-1"
        )
        db.commit()

    tok = uuid.uuid4()
    item_id = claim_next_ready_item(
        factory, user=user, batch_id=batch.id, chunk_token=tok, runner_id="r1"
    )
    assert item_id is not None

    with factory() as db:
        b = db.get(PlanningExecutionBatch, batch.id)
        assert b is not None
        b.chunk_lease_acquired_at = datetime.now(UTC) - timedelta(seconds=65)
        b.chunk_lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()

    # CLAIMED with 0 ExecutionRecords -> FAILED / NOT_EXECUTED / retry_eligible=True
    recovered = recover_expired_lease(factory, user=user, batch_id=batch.id)
    assert recovered.status == "FAILED"

    with factory() as db:
        item = db.get(PlanningExecutionItem, item_id)
        assert item is not None
        assert item.execution_status == "FAILED"
        assert item.execution_outcome == "NOT_EXECUTED"
        assert item.retry_eligible is True

        retry_batch, retry_item = create_retry_batch(
            db, user=user, batch_id=batch.id, item_id=item.id, idempotency_key="retry-ok-1"
        )
        db.commit()
        assert retry_batch.retry_of_batch_id == batch.id
        assert retry_item.retried_from_item_id == item.id
        assert retry_item.attempt_number == 2

        # Cancel unstarted retry batch cleanly
        cancelled = cancel_execution_batch(db, user=user, batch_id=retry_batch.id)
        db.commit()
        assert cancelled.status == "CANCELLED"
        assert aggregate_batch_status(db, batch=cancelled) == "CANCELLED"


def test_bounded_tool_timeout_returns_without_waiting_for_blocked_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = threading.Event()

    def _blocking_tool(_args: dict[str, object]) -> dict[str, object]:
        gate.wait(timeout=3.0)
        return {"tool": "research.mock_search", "mock": True}

    monkeypatch.setitem(_MOCK_TOOL_REGISTRY, "research.mock_search", _blocking_tool)
    started = time.monotonic()
    out, err, timed_out = invoke_registered_mock_tool(
        "research.mock_search", {"query": "block"}, timeout_seconds=0.15
    )
    elapsed = time.monotonic() - started
    gate.set()
    assert timed_out is True
    assert out is None
    assert err is not None and "timeout" in err.lower()
    assert elapsed < 0.75


def test_per_tool_verification_contracts_and_tx4b_identity_tampering() -> None:
    _, factory = _make_sqlite_factory()
    # 1. Valid output for all 4 registered mock tools
    with factory() as db:
        user, plan, items, _ = _seed_approved_plan(db, num_items=4)
        batch = prepare_execution_batch(
            db,
            user=user,
            proposal_id=plan.id,
            idempotency_key="all-4-tools",
            item_specs={
                items[0].id: ExecutionStepSpec(
                    tool_name="research.mock_search",
                    required_capability="research.read",
                    risk_class="A0",
                    tool_args={"query": "ai"},
                ),
                items[1].id: ExecutionStepSpec(
                    tool_name="workspace.mock_list",
                    required_capability="workspace.read",
                    risk_class="A0",
                ),
                items[2].id: ExecutionStepSpec(
                    tool_name="task.mock_create_or_update",
                    required_capability="task.write_internal",
                    risk_class="A1",
                    tool_args={"title": "Write tests"},
                ),
                items[3].id: ExecutionStepSpec(
                    tool_name="artifact.mock_create",
                    required_capability="artifact.write_internal",
                    risk_class="A1",
                    tool_args={"title": "Spec", "kind": "markdown"},
                ),
            },
        )
        db.commit()

    res = run_execution_chunk(factory, user=user, batch_id=batch.id, runner_id="r-all", max_items=4)
    assert res.batch_status == "SUCCEEDED"
    assert all(outcome == "verified" for _, outcome in res.item_outcomes)

    # 2. Malformed / contract-violating outputs fail verification even when mock=True
    bad_outputs: list[dict[str, object]] = [
        {"tool": "workspace.mock_list", "mock": True, "results": [{"title": "x", "snippet": "y"}]},
        {"tool": "research.mock_search", "mock": True},
        {"tool": "research.mock_search", "mock": True, "query": "q", "results": "not-a-list"},
        {"tool": "research.mock_search", "mock": True, "query": "q", "results": []},
    ]
    for idx, bad_out in enumerate(bad_outputs):
        with factory() as db:
            u, p, _, _ = _seed_approved_plan(db, num_items=1)
            b = prepare_execution_batch(db, user=u, proposal_id=p.id, idempotency_key=f"bad-{idx}")
            db.commit()
        tok = uuid.uuid4()
        iid = claim_next_ready_item(factory, user=u, batch_id=b.id, chunk_token=tok, runner_id="r1")
        assert iid is not None
        disp = start_dispatched_item(
            factory, user=u, batch_id=b.id, item_id=iid, chunk_token=tok, runner_id="r1"
        )
        fin = finish_dispatched_item(
            factory,
            user=u,
            batch_id=b.id,
            dispatch=disp,
            chunk_token=tok,
            runner_id="r1",
            tool_output=bad_out,
            tool_error=None,
        )
        assert fin == "failed"
        with factory() as db:
            it = db.get(PlanningExecutionItem, iid)
            assert it is not None
            assert it.execution_status == "FAILED"
            assert it.verification_outcome == "FAILED"
            assert it.retry_eligible is False
            vr = db.scalar(select(VerificationRecord).where(VerificationRecord.workflow_id == disp.workflow_id))
            assert vr is not None and vr.status == "failed"

    # 3. S2.1-M02: Tx4b_finish fails closed on any tampered identity field
    with factory() as db:
        u2, p2, _, _ = _seed_approved_plan(db, num_items=1)
        b2 = prepare_execution_batch(db, user=u2, proposal_id=p2.id, idempotency_key="m02")
        db.commit()
    tok2 = uuid.uuid4()
    iid2 = claim_next_ready_item(factory, user=u2, batch_id=b2.id, chunk_token=tok2, runner_id="r2")
    assert iid2 is not None
    disp2 = start_dispatched_item(
        factory, user=u2, batch_id=b2.id, item_id=iid2, chunk_token=tok2, runner_id="r2"
    )
    for field, bad_val in (
        ("execution_record_id", uuid.uuid4()),
        ("plan_id", uuid.uuid4()),
        ("plan_step_id", uuid.uuid4()),
        ("tool_name", "workspace.mock_list"),
        ("attempt_number", 99),
        ("idempotency_key", "tampered-key"),
        ("input_payload_hash", "f" * 64),
    ):
        tampered_disp = dataclasses.replace(disp2, **{field: bad_val})
        with pytest.raises(ExecutionConflictError):
            finish_dispatched_item(
                factory,
                user=u2,
                batch_id=b2.id,
                dispatch=tampered_disp,
                chunk_token=tok2,
                runner_id="r2",
                tool_output={"tool": "research.mock_search", "mock": True, "query": "", "results": [{"title": "a", "snippet": "b"}]},
                tool_error=None,
            )
    with factory() as db:
        it2 = db.get(PlanningExecutionItem, iid2)
        assert it2 is not None and it2.execution_status == "RUNNING"
        er2 = db.get(ExecutionRecord, disp2.execution_record_id)
        assert er2 is not None and er2.status == "started"


def test_stage22_timeout_and_exception_produce_outcome_uncertain_without_verification_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, factory = _make_sqlite_factory()

    # 1. Timeout after Tx4a_start -> OUTCOME_UNCERTAIN / UNCERTAIN / NOT_RUN, no VerificationRecord
    with factory() as db:
        u1, p1, items1, _ = _seed_approved_plan(db, num_items=1)
        b1 = prepare_execution_batch(
            db,
            user=u1,
            proposal_id=p1.id,
            idempotency_key="s22-timeout",
            item_specs={items1[0].id: ExecutionStepSpec(tool_args={"simulate_timeout": True})},
        )
        db.commit()

    res1 = run_execution_chunk(
        factory, user=u1, batch_id=b1.id, runner_id="r-to", timeout_seconds=0.1
    )
    assert res1.item_outcomes[0][1] == "uncertain"
    assert res1.batch_status == "RUNNING"

    with factory() as db:
        it1 = db.get(PlanningExecutionItem, res1.item_outcomes[0][0])
        assert it1 is not None
        assert it1.execution_status == "OUTCOME_UNCERTAIN"
        assert it1.execution_outcome == "UNCERTAIN"
        assert it1.verification_outcome == "NOT_RUN"
        assert it1.retry_eligible is False
        er1 = db.scalar(select(ExecutionRecord).where(ExecutionRecord.workflow_id == it1.workflow_id))
        assert er1 is not None
        assert er1.status == "timed_out"
        assert er1.verification_status is None
        vr1 = db.scalar(
            select(VerificationRecord).where(VerificationRecord.workflow_id == it1.workflow_id)
        )
        assert vr1 is None
        wf1 = db.get(Workflow, it1.workflow_id)
        assert wf1 is not None and wf1.state == "RUNNING"

    # 2. Exception during tool invocation after Tx4a_start -> OUTCOME_UNCERTAIN, no VerificationRecord
    def _exploding_tool(_args: dict[str, object]) -> dict[str, object]:
        raise RuntimeError("Transient remote side-effect error")

    monkeypatch.setitem(_MOCK_TOOL_REGISTRY, "research.mock_search", _exploding_tool)
    with factory() as db:
        u2, p2, _, _ = _seed_approved_plan(db, num_items=1)
        b2 = prepare_execution_batch(db, user=u2, proposal_id=p2.id, idempotency_key="s22-err")
        db.commit()

    res2 = run_execution_chunk(factory, user=u2, batch_id=b2.id, runner_id="r-err")
    assert res2.item_outcomes[0][1] == "uncertain"

    with factory() as db:
        it2 = db.get(PlanningExecutionItem, res2.item_outcomes[0][0])
        assert it2 is not None
        assert it2.execution_status == "OUTCOME_UNCERTAIN"
        assert it2.execution_outcome == "UNCERTAIN"
        assert it2.verification_outcome == "NOT_RUN"
        assert it2.retry_eligible is False
        er2 = db.scalar(select(ExecutionRecord).where(ExecutionRecord.workflow_id == it2.workflow_id))
        assert er2 is not None
        assert er2.status == "failed"
        assert er2.verification_status is None
        assert (
            db.scalar(
                select(VerificationRecord).where(VerificationRecord.workflow_id == it2.workflow_id)
            )
            is None
        )
        wf2 = db.get(Workflow, it2.workflow_id)
        assert wf2 is not None and wf2.state == "RUNNING"


def test_stage22_evidence_authenticity_and_verification_record_attempt_binding() -> None:
    _, factory = _make_sqlite_factory()
    with factory() as db:
        user, plan, _, _ = _seed_approved_plan(db, num_items=1)
        batch = prepare_execution_batch(
            db, user=user, proposal_id=plan.id, idempotency_key="s22-ev-auth"
        )
        db.commit()

    tok = uuid.uuid4()
    item_id = claim_next_ready_item(
        factory, user=user, batch_id=batch.id, chunk_token=tok, runner_id="r1"
    )
    assert item_id is not None
    dispatch = start_dispatched_item(
        factory, user=user, batch_id=batch.id, item_id=item_id, chunk_token=tok, runner_id="r1"
    )

    with factory() as db:
        b = db.get(PlanningExecutionBatch, batch.id)
        assert b is not None
        b.chunk_lease_acquired_at = datetime.now(UTC) - timedelta(seconds=65)
        b.chunk_lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
        db.commit()
    recover_expired_lease(factory, user=user, batch_id=batch.id)

    with factory() as db:
        item = db.get(PlanningExecutionItem, item_id)
        step = db.get(PlanStep, dispatch.plan_step_id)
        er = db.get(ExecutionRecord, dispatch.execution_record_id)
        assert item is not None and step is not None and er is not None
        payload_hash = compute_step_payload_hash(step)
        base_ev = {
            "execution_record_id": str(er.id),
            "workflow_id": str(dispatch.workflow_id),
            "plan_id": str(dispatch.plan_id),
            "plan_step_id": str(dispatch.plan_step_id),
            "tool_name": dispatch.tool_name,
            "attempt_number": dispatch.attempt_number,
            "idempotency_key": dispatch.idempotency_key,
            "input_payload_hash": payload_hash,
        }

        # CONFIRMED_NOT_EXECUTED after Tx4a_start fails closed (no provider adapter in Stage 2)
        with pytest.raises(ExecutionValidationError):
            resolve_uncertain_item(
                db,
                user=user,
                batch_id=batch.id,
                item_id=item.id,
                resolution_outcome="CONFIRMED_NOT_EXECUTED",
                evidence_type="provider_non_execution_receipt",
                proof_ref=f"idem:{dispatch.idempotency_key}",
                evidence_json=base_ev,
            )

        # Unbound VerificationRecord (missing execution_record_id / wrong attempt) rejected
        er.status = "succeeded"
        er.output_json = {
            "tool": "research.mock_search",
            "mock": True,
            "query": "",
            "results": [{"title": "A", "snippet": "B"}],
        }
        er.verification_status = "passed"
        er.finished_at = datetime.now(UTC)

        vr_unbound = VerificationRecord(
            workflow_id=dispatch.workflow_id,
            plan_step_id=dispatch.plan_step_id,
            expected_result="ok",
            actual_result="ok",
            status="passed",
            evidence_json={"mock": True},
        )
        vr_other_attempt = VerificationRecord(
            workflow_id=dispatch.workflow_id,
            plan_step_id=dispatch.plan_step_id,
            expected_result="ok",
            actual_result="ok",
            status="passed",
            evidence_json={**base_ev, "attempt_number": 99},
        )
        vr_bound = VerificationRecord(
            workflow_id=dispatch.workflow_id,
            plan_step_id=dispatch.plan_step_id,
            expected_result="ok",
            actual_result="ok",
            status="passed",
            evidence_json=base_ev,
        )
        db.add_all([vr_unbound, vr_other_attempt, vr_bound])
        db.flush()

        for bad_vr in (vr_unbound, vr_other_attempt):
            with pytest.raises(ExecutionValidationError):
                resolve_uncertain_item(
                    db,
                    user=user,
                    batch_id=batch.id,
                    item_id=item.id,
                    resolution_outcome="CONFIRMED_EXECUTED",
                    evidence_type="mock_tool_execution_receipt",
                    proof_ref=f"wf:{dispatch.workflow_id};er:{er.id};vr:{bad_vr.id}",
                    evidence_json={**base_ev, "verification_record_id": str(bad_vr.id)},
                    verification_passed=True,
                )

        # Authoritative bound VerificationRecord succeeds and settles workflow + step + batch
        resolve_uncertain_item(
            db,
            user=user,
            batch_id=batch.id,
            item_id=item.id,
            resolution_outcome="CONFIRMED_EXECUTED",
            evidence_type="mock_tool_execution_receipt",
            proof_ref=f"wf:{dispatch.workflow_id};er:{er.id};vr:{vr_bound.id}",
            evidence_json={**base_ev, "verification_record_id": str(vr_bound.id)},
            verification_passed=True,
        )
        db.commit()
        wf = db.get(Workflow, dispatch.workflow_id)
        b_row = db.get(PlanningExecutionBatch, batch.id)
        assert wf is not None and wf.state == "SUCCEEDED"
        assert step.status == "verified"
        assert b_row is not None and b_row.status == "SUCCEEDED"


def test_stage22_tool_verifier_contracts_reject_mismatched_and_malformed_outputs() -> None:
    _, factory = _make_sqlite_factory()
    invalid_cases: list[tuple[ExecutionStepSpec, dict[str, object]]] = [
        # research.mock_search: mismatched query
        (
            ExecutionStepSpec(
                tool_name="research.mock_search",
                required_capability="research.read",
                risk_class="A0",
                tool_args={"query": "expected-query"},
            ),
            {
                "tool": "research.mock_search",
                "mock": True,
                "query": "different-query",
                "results": [{"title": "T", "snippet": "S"}],
            },
        ),
        # workspace.mock_list: empty entries rejected
        (
            ExecutionStepSpec(
                tool_name="workspace.mock_list",
                required_capability="workspace.read",
                risk_class="A0",
            ),
            {"tool": "workspace.mock_list", "mock": True, "entries": []},
        ),
        # workspace.mock_list: malformed entry rejected
        (
            ExecutionStepSpec(
                tool_name="workspace.mock_list",
                required_capability="workspace.read",
                risk_class="A0",
            ),
            {"tool": "workspace.mock_list", "mock": True, "entries": ["README.md", "   "]},
        ),
        # task.mock_create_or_update: mismatched title
        (
            ExecutionStepSpec(
                tool_name="task.mock_create_or_update",
                required_capability="task.write_internal",
                risk_class="A1",
                tool_args={"title": "Target Task"},
            ),
            {
                "tool": "task.mock_create_or_update",
                "mock": True,
                "title": "Other Task",
                "applied": True,
            },
        ),
        # task.mock_create_or_update: applied=False
        (
            ExecutionStepSpec(
                tool_name="task.mock_create_or_update",
                required_capability="task.write_internal",
                risk_class="A1",
                tool_args={"title": "Target Task"},
            ),
            {
                "tool": "task.mock_create_or_update",
                "mock": True,
                "title": "Target Task",
                "applied": False,
            },
        ),
        # artifact.mock_create: mismatched kind
        (
            ExecutionStepSpec(
                tool_name="artifact.mock_create",
                required_capability="artifact.write_internal",
                risk_class="A1",
                tool_args={"title": "Spec", "kind": "markdown"},
            ),
            {
                "tool": "artifact.mock_create",
                "mock": True,
                "title": "Spec",
                "kind": "json",
                "created": True,
            },
        ),
        # artifact.mock_create: created=False
        (
            ExecutionStepSpec(
                tool_name="artifact.mock_create",
                required_capability="artifact.write_internal",
                risk_class="A1",
                tool_args={"title": "Spec", "kind": "markdown"},
            ),
            {
                "tool": "artifact.mock_create",
                "mock": True,
                "title": "Spec",
                "kind": "markdown",
                "created": False,
            },
        ),
    ]

    for idx, (spec, bad_output) in enumerate(invalid_cases):
        with factory() as db:
            u, p, _, _ = _seed_approved_plan(db, num_items=1)
            b = prepare_execution_batch(
                db, user=u, proposal_id=p.id, idempotency_key=f"s22-bad-{idx}", item_specs={p.items[0].id: spec}
            )
            db.commit()
            ap = db.scalar(select(ApprovalRequest).where(ApprovalRequest.user_id == u.id))
            if ap is not None:
                resolve_execution_approval(
                    db, user=u, batch_id=b.id, approval_id=ap.id, decision="approve"
                )
                db.commit()

        tok = uuid.uuid4()
        iid = claim_next_ready_item(factory, user=u, batch_id=b.id, chunk_token=tok, runner_id="r-v")
        assert iid is not None
        disp = start_dispatched_item(
            factory, user=u, batch_id=b.id, item_id=iid, chunk_token=tok, runner_id="r-v"
        )
        res = finish_dispatched_item(
            factory,
            user=u,
            batch_id=b.id,
            dispatch=disp,
            chunk_token=tok,
            runner_id="r-v",
            tool_output=bad_output,
            tool_error=None,
        )
        assert res == "failed"
        with factory() as db:
            vr = db.scalar(
                select(VerificationRecord).where(VerificationRecord.workflow_id == disp.workflow_id)
            )
            assert vr is not None and vr.status == "failed"
            assert vr.evidence_json.get("execution_record_id") == str(disp.execution_record_id)
            assert vr.evidence_json.get("criteria_evaluated_scope") == "fixed_tool_contract_only"


def test_stage22_bounded_worker_capacity_rejects_excess_blocked_invocations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = threading.Event()
    bounded = BoundedToolExecutor(
        max_workers=MAX_TOOL_WORKERS, max_outstanding=MAX_OUTSTANDING_TOOL_INVOCATIONS
    )

    def _blocked(_args: dict[str, object]) -> dict[str, object]:
        gate.wait(timeout=3.0)
        return {
            "tool": "research.mock_search",
            "mock": True,
            "query": "",
            "results": [{"title": "T", "snippet": "S"}],
        }

    monkeypatch.setitem(_MOCK_TOOL_REGISTRY, "research.mock_search", _blocked)

    # Saturate bounded capacity with timed-out blocked invocations
    for _ in range(MAX_OUTSTANDING_TOOL_INVOCATIONS):
        out, err, timed_out = invoke_registered_mock_tool(
            "research.mock_search", {}, timeout_seconds=0.05, executor=bounded
        )
        assert timed_out is True
        assert out is None
        assert err is not None

    assert bounded.active_invocations == MAX_OUTSTANDING_TOOL_INVOCATIONS

    # Excess invocation is rejected immediately without blocking or spawning more workers
    t0 = time.monotonic()
    out_ex, err_ex, timed_out_ex = invoke_registered_mock_tool(
        "research.mock_search", {}, timeout_seconds=0.5, executor=bounded
    )
    elapsed = time.monotonic() - t0
    assert out_ex is None
    assert timed_out_ex is False
    assert err_ex is not None and "capacity exhausted" in err_ex.lower()
    assert elapsed < 0.25
    assert bounded.active_invocations == MAX_OUTSTANDING_TOOL_INVOCATIONS

    # Release blocked workers and confirm capacity recovers
    gate.set()
    deadline = time.monotonic() + 2.0
    while bounded.active_invocations > 0 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert bounded.active_invocations == 0
    assert get_tool_worker_stats()["max_workers"] == MAX_TOOL_WORKERS


def test_stage23_late_result_negative_adversarial_and_verification_integrity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, factory = _make_sqlite_factory()
    with factory() as db:
        user, plan, items, _ = _seed_approved_plan(db, num_items=1)
        batch = prepare_execution_batch(
            db,
            user=user,
            proposal_id=plan.id,
            idempotency_key="s23-neg",
            item_specs={items[0].id: ExecutionStepSpec(tool_args={"query": "s23"})},
        )
        db.commit()

    tok = uuid.uuid4()
    item_id = claim_next_ready_item(
        factory, user=user, batch_id=batch.id, chunk_token=tok, runner_id="r-neg"
    )
    assert item_id is not None
    dispatch = start_dispatched_item(
        factory, user=user, batch_id=batch.id, item_id=item_id, chunk_token=tok, runner_id="r-neg"
    )
    # Simulate timeout via normal finish_dispatched_item path -> OUTCOME_UNCERTAIN
    fin = finish_dispatched_item(
        factory,
        user=user,
        batch_id=batch.id,
        dispatch=dispatch,
        chunk_token=tok,
        runner_id="r-neg",
        tool_output=None,
        tool_error="Tool 'research.mock_search' exceeded 0.1s timeout.",
        timed_out=True,
    )
    assert fin == "uncertain"

    bad_output = {
        "tool": "research.mock_search",
        "mock": True,
        "query": "wrong-query",
        "results": [{"title": "T", "snippet": "S"}],
    }

    # 1. Wrong 8-field identity rejected by capture_late_tool_result
    for field, bad_val in (
        ("execution_record_id", uuid.uuid4()),
        ("workflow_id", uuid.uuid4()),
        ("plan_id", uuid.uuid4()),
        ("plan_step_id", uuid.uuid4()),
        ("tool_name", "workspace.mock_list"),
        ("attempt_number", 99),
        ("idempotency_key", "wrong-key"),
        ("input_payload_hash", "0" * 64),
    ):
        tampered = dataclasses.replace(dispatch, **{field: bad_val})
        with pytest.raises(ExecutionConflictError):
            capture_late_tool_result(
                factory,
                user_id=user.id,
                batch_id=batch.id,
                dispatch=tampered,
                tool_output=bad_output,
                tool_error=None,
            )

    # 2. Genuine capture succeeds without overwriting OUTCOME_UNCERTAIN item
    cap1 = capture_late_tool_result(
        factory,
        user_id=user.id,
        batch_id=batch.id,
        dispatch=dispatch,
        tool_output=bad_output,
        tool_error=None,
    )
    assert cap1 == "captured"
    with factory() as db:
        it = db.get(PlanningExecutionItem, item_id)
        assert it is not None and it.execution_status == "OUTCOME_UNCERTAIN"

    # 3. Duplicate identical delivery is idempotent; conflicting delivery fails closed
    cap_dup = capture_late_tool_result(
        factory,
        user_id=user.id,
        batch_id=batch.id,
        dispatch=dispatch,
        tool_output=bad_output,
        tool_error=None,
    )
    assert cap_dup == "duplicate_idempotent"

    with pytest.raises(ExecutionConflictError):
        capture_late_tool_result(
            factory,
            user_id=user.id,
            batch_id=batch.id,
            dispatch=dispatch,
            tool_output={**bad_output, "query": "different"},
            tool_error=None,
        )

    # 4. S2.2-H02: Caller-supplied verification_passed=True CANNOT override failed verifier
    with factory() as db:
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
        with pytest.raises(ExecutionValidationError):
            resolve_uncertain_item(
                db,
                user=user,
                batch_id=batch.id,
                item_id=item_id,
                resolution_outcome="CONFIRMED_EXECUTED",
                evidence_type="late_worker_capture",
                proof_ref=f"wf:{dispatch.workflow_id};er:{dispatch.execution_record_id}",
                evidence_json=ev,
                verification_passed=True,
            )

        # Reconciling without verification_passed evaluates deterministic verifier -> FAILED
        resolved = resolve_uncertain_item(
            db,
            user=user,
            batch_id=batch.id,
            item_id=item_id,
            resolution_outcome="CONFIRMED_EXECUTED",
            evidence_type="late_worker_capture",
            proof_ref=f"wf:{dispatch.workflow_id};er:{dispatch.execution_record_id}",
            evidence_json=ev,
        )
        db.commit()
        assert resolved.execution_status == "FAILED"
        assert resolved.execution_outcome == "EXECUTED"
        assert resolved.verification_outcome == "FAILED"
        vr = db.scalar(
            select(VerificationRecord).where(VerificationRecord.workflow_id == dispatch.workflow_id)
        )
        assert vr is not None and vr.status == "failed"
        assert vr.evidence_json.get("criteria_evaluated_scope") == "fixed_tool_contract_only"
        wf = db.get(Workflow, dispatch.workflow_id)
        assert wf is not None and wf.state == "FAILED"


def test_stage23_late_result_rejected_when_newer_retry_batch_exists() -> None:
    _, factory = _make_sqlite_factory()
    with factory() as db:
        user, plan, _, _ = _seed_approved_plan(db, num_items=1)
        b1 = prepare_execution_batch(
            db, user=user, proposal_id=plan.id, idempotency_key="s23-retry-b1"
        )
        db.commit()

    tok1 = uuid.uuid4()
    i1 = claim_next_ready_item(
        factory, user=user, batch_id=b1.id, chunk_token=tok1, runner_id="r1"
    )
    assert i1 is not None
    # Expire lease before Tx4a_start -> FAILED / NOT_EXECUTED / retry_eligible=True
    with factory() as db:
        b = db.get(PlanningExecutionBatch, b1.id)
        assert b is not None
        b.chunk_lease_acquired_at = datetime.now(UTC) - timedelta(seconds=65)
        b.chunk_lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
        db.commit()
    recover_expired_lease(factory, user=user, batch_id=b1.id)

    with factory() as db:
        _, i2 = create_retry_batch(
            db, user=user, batch_id=b1.id, item_id=i1, idempotency_key="s23-retry-b2"
        )
        db.commit()
        assert i2.attempt_number == 2

    # Synthetic dispatch for old item i1 must be rejected because newer retry item i2 exists
    stale_dispatch = dataclasses.replace(
        start_dispatched_item(
            factory,
            user=user,
            batch_id=i2.batch_id,
            item_id=i2.id,
            chunk_token=uuid.uuid4(),
            runner_id="r2",
        )
        if False
        else __import__(
            "app.services.planning_execution_errors", fromlist=["DispatchedStepContext"]
        ).DispatchedStepContext(
            item_id=i1,
            workflow_id=uuid.uuid4(),
            plan_id=uuid.uuid4(),
            plan_step_id=uuid.uuid4(),
            execution_record_id=uuid.uuid4(),
            attempt_number=1,
            idempotency_key="old",
            input_payload_hash="0" * 64,
            tool_name="research.mock_search",
            tool_args={},
            expected_output="ok",
            verification_criteria="ok",
        )
    )
    with pytest.raises(ExecutionConflictError):
        capture_late_tool_result(
            factory,
            user_id=user.id,
            batch_id=b1.id,
            dispatch=stale_dispatch,
            tool_output={"tool": "research.mock_search", "mock": True},
            tool_error=None,
        )


def test_stage23_worker_callback_cannot_double_release_or_corrupt_accounting() -> None:
    gate = threading.Event()
    bounded = BoundedToolExecutor(
        max_workers=MAX_TOOL_WORKERS, max_outstanding=MAX_OUTSTANDING_TOOL_INVOCATIONS
    )
    callback_done = threading.Event()
    captured: list[tuple[dict[str, object] | None, str | None]] = []

    sub = bounded.try_submit(
        lambda _a: (gate.wait(timeout=2.0), {"ok": True})[1], {}
    )
    assert sub is not None
    assert bounded.active_invocations == 1

    # Calling release_once multiple times must only decrement once
    def _cb(out: dict[str, object] | None, err: str | None) -> None:
        sub.release_once()
        captured.append((out, err))
        callback_done.set()

    sub.future.add_done_callback(lambda f: _cb(f.result(), None))
    gate.set()
    assert callback_done.wait(timeout=2.0)
    sub.release_once()
    assert bounded.active_invocations == 0
    assert captured == [({"ok": True}, None)]
    assert get_tool_worker_stats()["max_workers"] == MAX_TOOL_WORKERS


def test_senior_audit_cancel_workflow_retry_idempotency_and_dag_claim() -> None:
    _, factory = _make_sqlite_factory()

    # 1. Bug 1: Cancelling a batch with READY items transitions their Workflows to CANCELLED
    with factory() as db:
        u1, p1, _, _ = _seed_approved_plan(db, num_items=1)
        b1 = prepare_execution_batch(db, user=u1, proposal_id=p1.id, idempotency_key="audit-c1")
        db.commit()
        it1 = b1.items[0]
        wf_id = it1.workflow_id
        assert wf_id is not None

        cancelled = cancel_execution_batch(db, user=u1, batch_id=b1.id)
        db.commit()
        assert cancelled.status == "CANCELLED"
        wf_row = db.get(Workflow, wf_id)
        assert wf_row is not None and wf_row.state == "CANCELLED"

    # 2. Bug 2: An unrelated BLOCKED item at rank 1 must NOT block an independent READY item
    with factory() as db:
        u2, p2, items2, task2 = _seed_approved_plan(db, num_items=2)
        # Make rank 1 item blocked (bucket='blocked'), rank 2 item ready
        items2[0].bucket = "blocked"
        items2[0].task_id = None
        items2[1].bucket = "must_do"
        items2[1].task_id = task2.id
        db.commit()

        b2 = prepare_execution_batch(db, user=u2, proposal_id=p2.id, idempotency_key="audit-dag")
        db.commit()
        assert b2.blocked_items == 1
        assert b2.eligible_items == 1

    res = run_execution_chunk(factory, user=u2, batch_id=b2.id, runner_id="r-dag")
    assert len(res.item_outcomes) == 1
    assert res.item_outcomes[0][1] == "verified"
    assert res.batch_status == "PARTIAL_SUCCESS"

    # 3. Bug 5: create_retry_batch is idempotent on replay with the same idempotency_key
    with factory() as db:
        u3, p3, _, _ = _seed_approved_plan(db, num_items=1)
        b3 = prepare_execution_batch(db, user=u3, proposal_id=p3.id, idempotency_key="audit-r1")
        db.commit()

    tok3 = uuid.uuid4()
    i3 = claim_next_ready_item(
        factory, user=u3, batch_id=b3.id, chunk_token=tok3, runner_id="r3"
    )
    assert i3 is not None
    with factory() as db:
        b3_row = db.get(PlanningExecutionBatch, b3.id)
        assert b3_row is not None
        b3_row.chunk_lease_acquired_at = datetime.now(UTC) - timedelta(seconds=65)
        b3_row.chunk_lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
        db.commit()
    recover_expired_lease(factory, user=u3, batch_id=b3.id)

    with factory() as db:
        rb1, ri1 = create_retry_batch(
            db, user=u3, batch_id=b3.id, item_id=i3, idempotency_key="audit-retry-idem"
        )
        db.commit()
        rb2, ri2 = create_retry_batch(
            db, user=u3, batch_id=b3.id, item_id=i3, idempotency_key="audit-retry-idem"
        )
        assert rb2.id == rb1.id
        assert ri2.id == ri1.id
        with pytest.raises(ExecutionConflictError):
            create_retry_batch(
                db,
                user=u3,
                batch_id=b3.id,
                item_id=uuid.uuid4(),
                idempotency_key="audit-retry-idem",
            )

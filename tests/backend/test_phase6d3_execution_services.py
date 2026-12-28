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
)
from app.orchestration.executor import _MOCK_TOOL_REGISTRY
from app.orchestration.policy import compute_step_payload_hash
from app.services.planning_execution_errors import (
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
    aggregate_batch_status,
    claim_next_ready_item,
    finish_dispatched_item,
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
            "plan_step_id": str(dispatch.plan_step_id),
            "tool_name": dispatch.tool_name,
            "attempt_number": dispatch.attempt_number,
            "idempotency_key": dispatch.idempotency_key,
            "input_payload_hash": expected_hash,
        }

        # S2.1-H01 negative tests: tampered evidence fields must fail closed
        for bad_field, bad_val in (
            ("workflow_id", str(uuid.uuid4())),
            ("execution_record_id", str(uuid.uuid4())),
            ("plan_step_id", str(uuid.uuid4())),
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

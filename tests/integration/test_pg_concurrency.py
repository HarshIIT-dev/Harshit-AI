"""PostgreSQL 16 real multi-threaded concurrency tests using independent sessions."""

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from app.core.security import hash_password
from app.db.models import (
    ApprovalRequest,
    AuditEvent,
    ExecutionRecord,
    Plan,
    PlanStep,
    User,
    Workflow,
    WorkflowEvent,
)
from app.db.session import create_db_engine, create_session_factory
from app.orchestration.approvals import (
    ApprovalLifecycleError,
    resolve_approval,
    verify_and_consume_approval,
)
from app.orchestration.executor import DuplicateExecutionError, execute_plan_step
from app.orchestration.policy import compute_step_payload_hash
from app.orchestration.state_machine import (
    ConcurrentWorkflowModificationError,
    WorkflowState,
    transition_workflow,
)
from sqlalchemy import func, select

pytestmark = pytest.mark.postgres


def _seed_user(db_url: str, email: str) -> uuid.UUID:
    engine = create_db_engine(db_url)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            user = User(
                email=email,
                display_name="Conc User",
                password_hash=hash_password("very-secure-password-123"),
            )
            db.add(user)
            db.commit()
            return user.id
    finally:
        engine.dispose()


def test_pg_concurrent_workflow_state_transitions(pg_clean_db: str) -> None:
    """5 concurrent threads race to transition the same workflow at state_version=1; only 1 wins."""
    user_id = _seed_user(pg_clean_db, "conc_wf@example.com")
    engine = create_db_engine(pg_clean_db)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            wf = Workflow(
                user_id=user_id,
                original_request="Concurrent transition test",
                state=WorkflowState.WAITING_APPROVAL.value,
                state_version=1,
            )
            db.add(wf)
            db.commit()
            wf_id = wf.id

        barrier = threading.Barrier(5)

        def worker(idx: int) -> str:
            target = WorkflowState.READY if idx % 2 == 0 else WorkflowState.CANCELLED
            with sf() as db:
                row = db.get(Workflow, wf_id)
                assert row is not None
                barrier.wait(timeout=5)
                try:
                    transition_workflow(
                        db,
                        row,
                        target,
                        event_type=f"concurrent.{idx}",
                        reason=f"Worker {idx}",
                    )
                    db.commit()
                    return "ok"
                except ConcurrentWorkflowModificationError:
                    db.rollback()
                    return "conflict"

        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(worker, range(5)))

        assert results.count("ok") == 1
        assert results.count("conflict") == 4

        with sf() as db:
            final_wf = db.get(Workflow, wf_id)
            assert final_wf is not None
            assert final_wf.state_version == 2
            event_count = db.scalar(
                select(func.count(WorkflowEvent.id)).where(WorkflowEvent.workflow_id == wf_id)
            )
            assert event_count == 1
    finally:
        engine.dispose()


def test_pg_concurrent_approval_resolution_approve_vs_reject(pg_clean_db: str) -> None:
    """Concurrent approve and reject on the same PENDING approval: exactly 1 succeeds."""
    user_id = _seed_user(pg_clean_db, "conc_app@example.com")
    engine = create_db_engine(pg_clean_db)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            wf = Workflow(
                user_id=user_id,
                original_request="Concurrent approval",
                state=WorkflowState.WAITING_APPROVAL.value,
            )
            db.add(wf)
            db.flush()
            plan = Plan(workflow_id=wf.id, goal="G", validation_status="valid")
            db.add(plan)
            db.flush()
            step = PlanStep(
                plan_id=plan.id,
                step_key="s1",
                step_order=1,
                title="Draft",
                description="Draft",
                dependencies_json=[],
                required_capability="external.draft",
                risk_class="A2",
                expected_output="Out",
                verification_criteria="Approved",
                tool_name="artifact.mock_create",
                tool_args_json={"title": "Draft"},
            )
            db.add(step)
            db.flush()
            approval = ApprovalRequest(
                workflow_id=wf.id,
                plan_id=plan.id,
                plan_step_id=step.id,
                user_id=user_id,
                capability="external.draft",
                risk_class="A2",
                action_payload_json={"tool_name": "artifact.mock_create"},
                payload_hash=compute_step_payload_hash(step),
                reason="Needs approval",
                status="PENDING",
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
            db.add(approval)
            db.commit()
            wf_id, app_id = wf.id, approval.id

        barrier = threading.Barrier(2)

        def resolver(decision: str) -> str:
            with sf() as db:
                u = db.get(User, user_id)
                w = db.get(Workflow, wf_id)
                a = db.get(ApprovalRequest, app_id)
                assert u is not None and w is not None and a is not None
                barrier.wait(timeout=5)
                try:
                    resolve_approval(
                        db,
                        workflow=w,
                        approval=a,
                        user=u,
                        decision=decision,  # type: ignore[arg-type]
                    )
                    db.commit()
                    return f"committed:{decision}"
                except (ApprovalLifecycleError, ConcurrentWorkflowModificationError):
                    db.rollback()
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            res = list(pool.map(resolver, ["approve", "reject"]))

        assert len([r for r in res if r.startswith("committed:")]) == 1
        assert res.count("conflict") == 1

        with sf() as db:
            final_app = db.get(ApprovalRequest, app_id)
            assert final_app is not None
            assert final_app.status in ("APPROVED", "REJECTED")
            audit_count = db.scalar(
                select(func.count(AuditEvent.id)).where(
                    AuditEvent.entity_type == "approval_request",
                    AuditEvent.entity_id == str(app_id),
                )
            )
            assert audit_count == 1
    finally:
        engine.dispose()


def test_pg_concurrent_approval_consumption(pg_clean_db: str) -> None:
    """4 concurrent threads race to consume the same APPROVED approval; only 1 succeeds."""
    user_id = _seed_user(pg_clean_db, "conc_cons@example.com")
    engine = create_db_engine(pg_clean_db)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            wf = Workflow(
                user_id=user_id,
                original_request="Concurrent consume",
                state=WorkflowState.RUNNING.value,
            )
            db.add(wf)
            db.flush()
            plan = Plan(workflow_id=wf.id, goal="G", validation_status="valid")
            db.add(plan)
            db.flush()
            step = PlanStep(
                plan_id=plan.id,
                step_key="s1",
                step_order=1,
                title="Draft",
                description="Draft",
                dependencies_json=[],
                required_capability="external.draft",
                risk_class="A2",
                expected_output="Out",
                verification_criteria="Approved",
                tool_name="artifact.mock_create",
                tool_args_json={"title": "Draft"},
            )
            db.add(step)
            db.flush()
            approval = ApprovalRequest(
                workflow_id=wf.id,
                plan_id=plan.id,
                plan_step_id=step.id,
                user_id=user_id,
                capability="external.draft",
                risk_class="A2",
                action_payload_json={"tool_name": "artifact.mock_create"},
                payload_hash=compute_step_payload_hash(step),
                reason="Needs approval",
                status="APPROVED",
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
            db.add(approval)
            db.commit()
            wf_id, plan_id, step_id, app_id = wf.id, plan.id, step.id, approval.id

        barrier = threading.Barrier(4)

        def consumer(_idx: int) -> str:
            with sf() as db:
                u = db.get(User, user_id)
                w = db.get(Workflow, wf_id)
                p = db.get(Plan, plan_id)
                s = db.get(PlanStep, step_id)
                assert u is not None and w is not None and p is not None and s is not None
                barrier.wait(timeout=5)
                try:
                    verify_and_consume_approval(db, user=u, workflow=w, plan=p, step=s)
                    db.commit()
                    return "consumed"
                except ApprovalLifecycleError:
                    db.rollback()
                    return "rejected"

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(consumer, range(4)))

        assert results.count("consumed") == 1
        assert results.count("rejected") == 3

        with sf() as db:
            final_app = db.get(ApprovalRequest, app_id)
            assert final_app is not None
            assert final_app.status == "CONSUMED"
    finally:
        engine.dispose()


def test_pg_concurrent_duplicate_execution_prevention(pg_clean_db: str) -> None:
    """4 concurrent threads race to execute the same PlanStep; only 1 ExecutionRecord succeeds."""
    user_id = _seed_user(pg_clean_db, "conc_exec@example.com")
    engine = create_db_engine(pg_clean_db)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            wf = Workflow(
                user_id=user_id,
                original_request="Concurrent exec",
                state=WorkflowState.RUNNING.value,
            )
            db.add(wf)
            db.flush()
            plan = Plan(workflow_id=wf.id, goal="G", validation_status="valid")
            db.add(plan)
            db.flush()
            step = PlanStep(
                plan_id=plan.id,
                step_key="s1",
                step_order=1,
                title="Search",
                description="Search",
                dependencies_json=[],
                required_capability="research.read",
                risk_class="A0",
                expected_output="Res",
                verification_criteria="Ok",
                tool_name="research.mock_search",
                tool_args_json={"query": "concurrent"},
                policy_decision="ALLOW",
            )
            db.add(step)
            db.commit()
            wf_id, step_id = wf.id, step.id

        barrier = threading.Barrier(4)

        def runner(_idx: int) -> str:
            with sf() as db:
                w = db.get(Workflow, wf_id)
                s = db.get(PlanStep, step_id)
                assert w is not None and s is not None
                barrier.wait(timeout=5)
                try:
                    rec = execute_plan_step(db, workflow=w, step=s)
                    db.commit()
                    return f"executed:{rec.attempt_number}"
                except DuplicateExecutionError:
                    db.rollback()
                    return "duplicate"

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(runner, range(4)))

        assert results.count("executed:1") == 1
        assert results.count("duplicate") == 3

        with sf() as db:
            count = db.scalar(
                select(func.count(ExecutionRecord.id)).where(
                    ExecutionRecord.plan_step_id == step_id
                )
            )
            assert count == 1
    finally:
        engine.dispose()

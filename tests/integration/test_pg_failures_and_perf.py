"""PostgreSQL 16 failure/recovery scenarios and controlled latency observations."""

import time

import pytest
from app.core.config import Settings
from app.core.security import hash_password
from app.db.models import AuditEvent, ExecutionRecord, Goal, Plan, PlanStep, User, Workflow
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from app.orchestration.executor import DuplicateExecutionError, execute_plan_step
from app.orchestration.state_machine import WorkflowState
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

pytestmark = pytest.mark.postgres


def test_pg_connection_loss_and_timeout_recovery(pg_clean_db: str) -> None:
    """Verify connection failure, statement timeout rollback, and clean pool recovery."""
    # 1. Unreachable DB port before transaction
    bad_engine = create_db_engine("postgresql+psycopg://paios:wrong@127.0.0.1:59999/paios_test")
    try:
        with pytest.raises(OperationalError), bad_engine.connect():
            pass
    finally:
        bad_engine.dispose()

    # 2. PostgreSQL statement_timeout during transaction rolls back cleanly
    engine = create_db_engine(pg_clean_db)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            db.execute(text("SET LOCAL statement_timeout = '20ms'"))
            with pytest.raises(OperationalError):
                db.execute(text("SELECT pg_sleep(0.2)"))
            db.rollback()
            # Session remains usable after rollback
            assert db.execute(text("SELECT 1")).scalar_one() == 1
    finally:
        engine.dispose()


def test_pg_interrupted_execution_and_audit_rollback_behavior(pg_clean_db: str) -> None:
    """Verify rollback atomicity and interrupted-execution (status='started') behavior."""
    engine = create_db_engine(pg_clean_db)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            user = User(
                email="rec_pg@example.com",
                display_name="Recovery PG",
                password_hash=hash_password("very-secure-password-123"),
            )
            db.add(user)
            db.commit()
            user_id = user.id

        # Failed transaction rolls back both entity and audit event atomically
        with sf() as db:
            db.add(
                AuditEvent(
                    actor_id=user_id,
                    event_type="goal.created",
                    entity_type="goal",
                    entity_id="rolled-back",
                )
            )
            db.add(Goal(user_id=user_id, title="Invalid", progress=999))
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

        with sf() as db:
            audit_rows = db.execute(
                select_stmt := text(
                    "SELECT count(*) FROM audit_events WHERE entity_id = 'rolled-back'"
                )
            ).scalar_one()
            assert select_stmt is not None
            assert audit_rows == 0

            # Interrupted execution (status='started') blocks blind duplicate execution
            wf = Workflow(
                user_id=user_id,
                original_request="Interrupted test",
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
                tool_args_json={"query": "x"},
                policy_decision="ALLOW",
            )
            db.add(step)
            db.flush()
            db.add(
                ExecutionRecord(
                    workflow_id=wf.id,
                    plan_id=plan.id,
                    plan_step_id=step.id,
                    attempt_number=1,
                    idempotency_key=f"{wf.id}:{step.id}:attempt:1",
                    tool_name="research.mock_search",
                    input_payload_hash="abc",
                    status="started",
                )
            )
            db.commit()

            with pytest.raises(DuplicateExecutionError):
                execute_plan_step(db, workflow=wf, step=step)
    finally:
        engine.dispose()


def test_pg_controlled_latency_and_pool_return(
    pg_clean_db: str, pg_settings: Settings
) -> None:
    """Measure modest workflow creation, retrieval, approval, and execution latencies on PG."""
    app = create_app(pg_settings)
    with TestClient(app) as client:
        boot = client.post(
            "/api/v1/auth/bootstrap",
            json={
                "email": "perf_pg@example.com",
                "display_name": "Perf PG",
                "password": "very-secure-password-123",
            },
        ).json()
        headers = {"X-CSRF-Token": boot["csrf_token"]}

        t0 = time.perf_counter()
        wf = client.post(
            "/api/v1/workflows",
            json={"request": "Send email externally perf"},
            headers=headers,
        ).json()
        create_ms = (time.perf_counter() - t0) * 1000

        t1 = time.perf_counter()
        client.get(f"/api/v1/workflows/{wf['id']}")
        get_ms = (time.perf_counter() - t1) * 1000

        app_id = client.get(f"/api/v1/workflows/{wf['id']}/approvals").json()[0]["id"]
        t2 = time.perf_counter()
        client.post(
            f"/api/v1/workflows/{wf['id']}/approvals/{app_id}/resolve",
            json={"decision": "approve"},
            headers=headers,
        )
        resolve_ms = (time.perf_counter() - t2) * 1000

        t3 = time.perf_counter()
        exec_res = client.post(f"/api/v1/workflows/{wf['id']}/execute", headers=headers)
        exec_ms = (time.perf_counter() - t3) * 1000
        assert exec_res.status_code == 200
        assert exec_res.json()["state"] == "SUCCEEDED"

        # Verify no leaked checked-out connections in SQLAlchemy pool
        pool = app.state.db_engine.pool
        assert pool.checkedout() == 0
        # Sanity bounds (generous to avoid flakiness while catching hangs)
        assert create_ms < 5000 and get_ms < 2000 and resolve_ms < 2000 and exec_ms < 5000

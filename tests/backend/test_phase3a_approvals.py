"""Phase 3A tests: approval lifecycle, security invariants, controlled execution, and ledger."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.core.config import Settings
from app.core.security import hash_password
from app.db.models import ApprovalRequest, PlanStep, User, Workflow
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from app.orchestration.executor import (
    DuplicateExecutionError,
    ExecutionFailedError,
    execute_plan_step,
)
from app.orchestration.state_machine import WorkflowState
from fastapi.testclient import TestClient


def _seed_user(db_url: str, email: str = "p3a@example.com") -> User:
    engine = create_db_engine(db_url)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            user = User(
                email=email,
                display_name="Phase 3A User",
                password_hash=hash_password("very-secure-password-123"),
            )
            db.add(user)
            db.commit()
            db.refresh(user)
            return user
    finally:
        engine.dispose()


def test_approval_approve_and_explicit_execute_lifecycle(
    auth_client: tuple[TestClient, str],
) -> None:
    """Approval transitions WAITING_APPROVAL -> READY; explicit execute -> SUCCEEDED."""
    c, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}

    # 1. Submit A2 request -> pauses in WAITING_APPROVAL
    wf = c.post(
        "/api/v1/workflows",
        json={"request": "Send email externally with draft"},
        headers=headers,
    ).json()
    wf_id = wf["id"]
    assert wf["state"] == "WAITING_APPROVAL"
    assert len(wf["execution_records"]) == 0

    # 2. Cannot execute before approval
    early_exec = c.post(f"/api/v1/workflows/{wf_id}/execute", headers=headers)
    assert early_exec.status_code == 409

    # 3. Inspect approvals
    approvals = c.get(f"/api/v1/workflows/{wf_id}/approvals").json()
    assert len(approvals) == 1
    app_id = approvals[0]["id"]
    assert approvals[0]["status"] == "PENDING"
    assert approvals[0]["risk_class"] == "A2"
    assert approvals[0]["expires_at"] is not None

    # 4. Approve -> READY (still NOT executed!)
    resolved = c.post(
        f"/api/v1/workflows/{wf_id}/approvals/{app_id}/resolve",
        json={"decision": "approve"},
        headers=headers,
    )
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "APPROVED"

    wf_ready = c.get(f"/api/v1/workflows/{wf_id}").json()
    assert wf_ready["state"] == "READY"
    assert len(wf_ready["execution_records"]) == 0

    # 5. Double resolution rejected
    double_res = c.post(
        f"/api/v1/workflows/{wf_id}/approvals/{app_id}/resolve",
        json={"decision": "reject"},
        headers=headers,
    )
    assert double_res.status_code == 409

    # 6. Explicit execute -> CONSUMED approval + ExecutionRecord + VerificationRecord -> SUCCEEDED
    executed = c.post(f"/api/v1/workflows/{wf_id}/execute", headers=headers)
    assert executed.status_code == 200
    ex_data = executed.json()
    assert ex_data["state"] == "SUCCEEDED"
    assert len(ex_data["execution_records"]) == 1
    assert ex_data["execution_records"][0]["attempt_number"] == 1
    assert ex_data["execution_records"][0]["verification_status"] == "passed"

    app_after = c.get(f"/api/v1/workflows/{wf_id}/approvals/{app_id}").json()
    assert app_after["status"] == "CONSUMED"
    assert app_after["consumed_at"] is not None

    # 7. Duplicate execute rejected
    dup_exec = c.post(f"/api/v1/workflows/{wf_id}/execute", headers=headers)
    assert dup_exec.status_code == 409


def test_approval_reject_and_revoke_block_workflow(
    auth_client: tuple[TestClient, str],
) -> None:
    """Rejecting or revoking an approval transitions workflow to BLOCKED and prevents execution."""
    c, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}

    # Reject flow
    wf1 = c.post(
        "/api/v1/workflows",
        json={"request": "Send email externally 1"},
        headers=headers,
    ).json()
    app1 = c.get(f"/api/v1/workflows/{wf1['id']}/approvals").json()[0]
    rej = c.post(
        f"/api/v1/workflows/{wf1['id']}/approvals/{app1['id']}/resolve",
        json={"decision": "reject"},
        headers=headers,
    )
    assert rej.status_code == 200
    assert rej.json()["status"] == "REJECTED"
    assert c.get(f"/api/v1/workflows/{wf1['id']}").json()["state"] == "BLOCKED"
    assert c.post(f"/api/v1/workflows/{wf1['id']}/execute", headers=headers).status_code == 409

    # Approve then revoke flow
    wf2 = c.post(
        "/api/v1/workflows",
        json={"request": "Send email externally 2"},
        headers=headers,
    ).json()
    app2 = c.get(f"/api/v1/workflows/{wf2['id']}/approvals").json()[0]
    c.post(
        f"/api/v1/workflows/{wf2['id']}/approvals/{app2['id']}/resolve",
        json={"decision": "approve"},
        headers=headers,
    )
    rev = c.post(
        f"/api/v1/workflows/{wf2['id']}/approvals/{app2['id']}/revoke",
        headers=headers,
    )
    assert rev.status_code == 200
    assert rev.json()["status"] == "REVOKED"
    assert c.get(f"/api/v1/workflows/{wf2['id']}").json()["state"] == "BLOCKED"
    assert c.post(f"/api/v1/workflows/{wf2['id']}/execute", headers=headers).status_code == 409


def test_expired_approval_and_payload_tampering_prevent_execution(
    auth_client: tuple[TestClient, str],
) -> None:
    """Expired approval or modified step payload after approval fails execution."""
    c, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}
    sf = c.app.state.session_factory  # type: ignore[attr-defined]

    # 1. Expired approval before resolution
    wf1 = c.post(
        "/api/v1/workflows",
        json={"request": "Send email externally expired"},
        headers=headers,
    ).json()
    app1 = c.get(f"/api/v1/workflows/{wf1['id']}/approvals").json()[0]
    with sf() as db:
        rec = db.get(ApprovalRequest, uuid.UUID(app1["id"]))
        assert rec is not None
        rec.expires_at = datetime.now(UTC) - timedelta(minutes=5)
        db.commit()

    exp_res = c.post(
        f"/api/v1/workflows/{wf1['id']}/approvals/{app1['id']}/resolve",
        json={"decision": "approve"},
        headers=headers,
    )
    assert exp_res.status_code == 409
    assert c.get(f"/api/v1/workflows/{wf1['id']}").json()["state"] == "EXPIRED"

    # 2. Tampered step payload after approval
    wf2 = c.post(
        "/api/v1/workflows",
        json={"request": "Send email externally tamper"},
        headers=headers,
    ).json()
    app2 = c.get(f"/api/v1/workflows/{wf2['id']}/approvals").json()[0]
    assert (
        c.post(
            f"/api/v1/workflows/{wf2['id']}/approvals/{app2['id']}/resolve",
            json={"decision": "approve"},
            headers=headers,
        ).status_code
        == 200
    )
    with sf() as db:
        step = db.get(PlanStep, uuid.UUID(app2["plan_step_id"]))
        assert step is not None
        step.tool_args_json = {"title": "Tampered External Action"}
        db.commit()

    exec_tampered = c.post(f"/api/v1/workflows/{wf2['id']}/execute", headers=headers)
    assert exec_tampered.status_code == 200
    assert exec_tampered.json()["state"] == "FAILED"
    assert len(exec_tampered.json()["execution_records"]) == 0


def test_cross_user_approval_and_execution_isolation(test_db_url: str) -> None:
    """User B cannot list, view, resolve, revoke, or execute User A's approvals/workflows."""
    _seed_user(test_db_url, email="a3a@example.com")
    _seed_user(test_db_url, email="b3a@example.com")
    settings = Settings(_env_file=None, app_env="test", database_url=test_db_url)
    app = create_app(settings)

    with TestClient(app) as ca, TestClient(app) as cb:
        la = ca.post(
            "/api/v1/auth/login",
            json={"email": "a3a@example.com", "password": "very-secure-password-123"},
        )
        ha = {"X-CSRF-Token": la.json()["csrf_token"]}
        wf = ca.post(
            "/api/v1/workflows",
            json={"request": "Send email externally"},
            headers=ha,
        ).json()
        app_id = ca.get(f"/api/v1/workflows/{wf['id']}/approvals").json()[0]["id"]

        lb = cb.post(
            "/api/v1/auth/login",
            json={"email": "b3a@example.com", "password": "very-secure-password-123"},
        )
        hb = {"X-CSRF-Token": lb.json()["csrf_token"]}

        assert cb.get(f"/api/v1/workflows/{wf['id']}/approvals").status_code == 404
        assert cb.get(f"/api/v1/workflows/{wf['id']}/approvals/{app_id}").status_code == 404
        assert (
            cb.post(
                f"/api/v1/workflows/{wf['id']}/approvals/{app_id}/resolve",
                json={"decision": "approve"},
                headers=hb,
            ).status_code
            == 404
        )
        assert (
            cb.post(
                f"/api/v1/workflows/{wf['id']}/approvals/{app_id}/revoke",
                headers=hb,
            ).status_code
            == 404
        )
        assert cb.post(f"/api/v1/workflows/{wf['id']}/execute", headers=hb).status_code == 404


def test_execution_retry_after_failure_increments_attempt_and_blocks_after_success(
    test_db_url: str,
) -> None:
    """Failed execution allows retry with attempt_number=2; succeeded execution blocks repeats."""
    user = _seed_user(test_db_url)
    engine = create_db_engine(test_db_url)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            wf = Workflow(
                user_id=user.id,
                original_request="Retry test",
                state=WorkflowState.RUNNING.value,
            )
            db.add(wf)
            db.flush()
            from app.db.models import Plan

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
                expected_output="Results",
                verification_criteria="Ok",
                tool_name="research.mock_search",
                tool_args_json={"query": "paios", "simulate_error": True},
                policy_decision="ALLOW",
            )
            db.add(step)
            db.commit()
            wf_id, step_id = wf.id, step.id

        # Attempt 1 fails
        with sf() as db:
            wf1 = db.get(Workflow, wf_id)
            s1 = db.get(PlanStep, step_id)
            assert wf1 is not None and s1 is not None
            with pytest.raises(ExecutionFailedError):
                execute_plan_step(db, workflow=wf1, step=s1)
            db.commit()

        # Attempt 2 succeeds after clearing simulate_error
        with sf() as db:
            wf2 = db.get(Workflow, wf_id)
            s2 = db.get(PlanStep, step_id)
            assert wf2 is not None and s2 is not None
            s2.tool_args_json = {"query": "paios"}
            rec2 = execute_plan_step(db, workflow=wf2, step=s2)
            assert rec2.attempt_number == 2
            assert rec2.status == "succeeded"
            db.commit()

        # Attempt 3 blocked because attempt 2 succeeded
        with sf() as db:
            wf3 = db.get(Workflow, wf_id)
            s3 = db.get(PlanStep, step_id)
            assert wf3 is not None and s3 is not None
            with pytest.raises(DuplicateExecutionError):
                execute_plan_step(db, workflow=wf3, step=s3)
    finally:
        engine.dispose()


def test_migration_0004_downgrade_and_upgrade(tmp_path: Path) -> None:
    """Alembic 0004 upgrades and downgrades cleanly."""
    db_path = tmp_path / "p3a_mig.db"
    db_url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    backend_dir = Path(__file__).resolve().parents[2] / "backend"
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "0003_phase2_1_hardening")
    command.upgrade(alembic_cfg, "head")

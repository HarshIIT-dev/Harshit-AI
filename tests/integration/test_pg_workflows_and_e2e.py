"""PostgreSQL 16 end-to-end workflow, approval, execution, and isolation tests."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.core.config import Settings
from app.core.security import hash_password
from app.db.models import ApprovalRequest, User
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from app.orchestration.engine import create_and_run_workflow
from app.orchestration.provider import DeterministicMockProvider
from fastapi.testclient import TestClient

pytestmark = pytest.mark.postgres


def test_pg_e2e_workflow_approval_execute_and_restart_retrieval(
    pg_clean_db: str, pg_settings: Settings
) -> None:
    """Full HTTP + PostgreSQL 16 E2E: bootstrap -> workflow -> approve -> execute -> restart."""
    app1 = create_app(pg_settings)
    with TestClient(app1) as c1:
        boot = c1.post(
            "/api/v1/auth/bootstrap",
            json={
                "email": "e2e@example.com",
                "display_name": "E2E User",
                "password": "very-secure-password-123",
            },
        )
        assert boot.status_code == 201
        headers = {"X-CSRF-Token": boot.json()["csrf_token"]}

        # 1. Submit approval-required workflow
        wf_resp = c1.post(
            "/api/v1/workflows",
            json={"request": "Send email externally with quarterly summary"},
            headers=headers,
        )
        assert wf_resp.status_code == 201
        wf_id = wf_resp.json()["id"]
        assert wf_resp.json()["state"] == "WAITING_APPROVAL"

        # 2. Retrieve approval request and approve
        approvals = c1.get(f"/api/v1/workflows/{wf_id}/approvals").json()
        assert len(approvals) == 1
        app_id = approvals[0]["id"]
        assert approvals[0]["status"] == "PENDING"

        res = c1.post(
            f"/api/v1/workflows/{wf_id}/approvals/{app_id}/resolve",
            json={"decision": "approve"},
            headers=headers,
        )
        assert res.status_code == 200
        assert res.json()["status"] == "APPROVED"

        # 3. Verify workflow is READY (not yet executed)
        ready_wf = c1.get(f"/api/v1/workflows/{wf_id}").json()
        assert ready_wf["state"] == "READY"
        assert len(ready_wf["execution_records"]) == 0

        # 4. Explicit execution -> SUCCEEDED
        exec_resp = c1.post(f"/api/v1/workflows/{wf_id}/execute", headers=headers)
        assert exec_resp.status_code == 200
        ex_data = exec_resp.json()
        assert ex_data["state"] == "SUCCEEDED"
        assert len(ex_data["execution_records"]) == 1
        assert ex_data["execution_records"][0]["status"] == "succeeded"
        assert ex_data["execution_records"][0]["verification_status"] == "passed"
        assert len(ex_data["verification_records"]) == 1
        assert ex_data["verification_records"][0]["status"] == "passed"

    # 5. Restart app and verify full history in fresh DB session
    app2 = create_app(pg_settings)
    with TestClient(app2) as c2:
        login = c2.post(
            "/api/v1/auth/login",
            json={"email": "e2e@example.com", "password": "very-secure-password-123"},
        )
        assert login.status_code == 200
        detail = c2.get(f"/api/v1/workflows/{wf_id}").json()
        assert detail["state"] == "SUCCEEDED"
        assert len(detail["execution_records"]) == 1
        assert len(detail["verification_records"]) == 1
        events = c2.get(f"/api/v1/workflows/{wf_id}/events").json()
        assert [e["to_state"] for e in events] == [
            "CREATED",
            "VALIDATING",
            "PLANNING",
            "WAITING_APPROVAL",
            "READY",
            "RUNNING",
            "VERIFYING",
            "SUCCEEDED",
        ]
        plan = c2.get(f"/api/v1/workflows/{wf_id}/plan").json()
        assert plan["validation_status"] == "valid"
        assert plan["steps"][0]["status"] == "verified"


def test_pg_rejection_expiration_and_execution_failure(
    pg_clean_db: str, pg_client: TestClient
) -> None:
    """Verify rejection -> BLOCKED, expiration -> EXPIRED, and mock executor failure -> FAILED."""
    boot = pg_client.post(
        "/api/v1/auth/bootstrap",
        json={
            "email": "e2e_fail@example.com",
            "display_name": "E2E Fail",
            "password": "very-secure-password-123",
        },
    ).json()
    headers = {"X-CSRF-Token": boot["csrf_token"]}
    user_id = uuid.UUID(boot["user"]["id"])

    # Rejection
    wf_rej = pg_client.post(
        "/api/v1/workflows",
        json={"request": "Send email externally reject"},
        headers=headers,
    ).json()
    app_rej = pg_client.get(f"/api/v1/workflows/{wf_rej['id']}/approvals").json()[0]
    assert (
        pg_client.post(
            f"/api/v1/workflows/{wf_rej['id']}/approvals/{app_rej['id']}/resolve",
            json={"decision": "reject"},
            headers=headers,
        ).status_code
        == 200
    )
    assert pg_client.get(f"/api/v1/workflows/{wf_rej['id']}").json()["state"] == "BLOCKED"

    # Expiration
    wf_exp = pg_client.post(
        "/api/v1/workflows",
        json={"request": "Send email externally expire"},
        headers=headers,
    ).json()
    app_exp = pg_client.get(f"/api/v1/workflows/{wf_exp['id']}/approvals").json()[0]
    engine = create_db_engine(pg_clean_db)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            rec = db.get(ApprovalRequest, uuid.UUID(app_exp["id"]))
            assert rec is not None
            rec.expires_at = datetime.now(UTC) - timedelta(minutes=2)
            db.commit()

        assert (
            pg_client.post(
                f"/api/v1/workflows/{wf_exp['id']}/approvals/{app_exp['id']}/resolve",
                json={"decision": "approve"},
                headers=headers,
            ).status_code
            == 409
        )
        assert pg_client.get(f"/api/v1/workflows/{wf_exp['id']}").json()["state"] == "EXPIRED"

        # Execution failure via DeterministicMockProvider
        with sf() as db:
            user = db.get(User, user_id)
            assert user is not None
            wf_fail = create_and_run_workflow(
                db,
                user=user,
                original_request="Fail execution",
                provider=DeterministicMockProvider(scenario="executor_fail"),
            )
            db.commit()
            assert wf_fail.state == "FAILED"
            assert wf_fail.failure_info_json is not None
            assert wf_fail.failure_info_json["error_class"] == "ExecutionFailedError"
    finally:
        engine.dispose()


def test_pg_cross_user_workflow_and_approval_isolation(
    pg_clean_db: str, pg_settings: Settings
) -> None:
    """User B cannot access or mutate User A's workflows or approvals in PostgreSQL."""
    engine = create_db_engine(pg_clean_db)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            db.add(
                User(
                    email="ua@example.com",
                    display_name="UA",
                    password_hash=hash_password("very-secure-password-123"),
                )
            )
            db.add(
                User(
                    email="ub@example.com",
                    display_name="UB",
                    password_hash=hash_password("very-secure-password-123"),
                )
            )
            db.commit()
    finally:
        engine.dispose()

    app = create_app(pg_settings)
    with TestClient(app) as ca, TestClient(app) as cb:
        la = ca.post(
            "/api/v1/auth/login",
            json={"email": "ua@example.com", "password": "very-secure-password-123"},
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
            json={"email": "ub@example.com", "password": "very-secure-password-123"},
        )
        hb = {"X-CSRF-Token": lb.json()["csrf_token"]}

        assert cb.get(f"/api/v1/workflows/{wf['id']}").status_code == 404
        assert cb.get(f"/api/v1/workflows/{wf['id']}/approvals/{app_id}").status_code == 404
        assert (
            cb.post(
                f"/api/v1/workflows/{wf['id']}/approvals/{app_id}/resolve",
                json={"decision": "approve"},
                headers=hb,
            ).status_code
            == 404
        )
        assert cb.post(f"/api/v1/workflows/{wf['id']}/execute", headers=hb).status_code == 404

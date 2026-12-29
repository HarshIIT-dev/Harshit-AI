"""Tests for Phase 6E.3 report job history listing, filtering, and owner isolation."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from app.core.security import hash_password
from app.db.models import User
from app.db.session import create_db_engine, create_session_factory
from app.services.report_jobs import enqueue_report_job, process_next_report_job
from fastapi.testclient import TestClient


def test_list_report_jobs_requires_auth(client: TestClient) -> None:
    unauth = client.get("/api/v1/report-jobs")
    assert unauth.status_code == 401


def test_list_report_jobs_validates_params(
    auth_client: tuple[TestClient, str],
) -> None:
    authed, _ = auth_client
    assert authed.get("/api/v1/report-jobs?limit=0").status_code == 422
    assert authed.get("/api/v1/report-jobs?limit=101").status_code == 422
    assert authed.get("/api/v1/report-jobs?kind=invalid").status_code == 422
    assert authed.get("/api/v1/report-jobs?status=UNKNOWN").status_code == 422


def test_list_report_jobs_filters_orders_and_isolates_owner(
    auth_client: tuple[TestClient, str], test_db_url: str
) -> None:
    authed, _ = auth_client
    me = authed.get("/api/v1/auth/me")
    assert me.status_code == 200
    owner_id = uuid.UUID(me.json()["id"])

    engine = create_db_engine(test_db_url)
    factory = create_session_factory(engine)
    src_plan = uuid.uuid4()
    src_exec = uuid.uuid4()
    other_src = uuid.uuid4()

    with factory() as db:
        other_user = User(
            id=uuid.uuid4(),
            email="other-rj@example.com",
            display_name="Other",
            password_hash=hash_password("StrongPass123!"),
        )
        db.add(other_user)
        db.flush()

        # Other user's job must never appear for owner
        other_job = enqueue_report_job(
            db,
            user_id=other_user.id,
            kind="planning",
            source_id=other_src,
            snapshot={"invalid": True},
        )
        other_job.created_at = datetime.now(UTC) - timedelta(minutes=3)

        # Owner's planning job (will fail on invalid snapshot when processed)
        j_fail = enqueue_report_job(
            db,
            user_id=owner_id,
            kind="planning",
            source_id=src_plan,
            snapshot={"invalid": True},
        )
        j_fail.created_at = datetime.now(UTC) - timedelta(minutes=2)

        # Owner's execution job (valid minimal snapshot -> COMPLETED)
        j_ok = enqueue_report_job(
            db,
            user_id=owner_id,
            kind="execution",
            source_id=src_exec,
            snapshot={
                "id": str(src_exec),
                "planning_plan_id": str(uuid.uuid4()),
                "planning_plan_version": 1,
                "retry_of_batch_id": None,
                "status": "SUCCEEDED",
                "total_items": 0,
                "eligible_items": 0,
                "blocked_items": 0,
                "failure_reason": None,
                "created_at": datetime.now(UTC).isoformat(),
                "updated_at": datetime.now(UTC).isoformat(),
                "items": [],
            },
        )
        j_ok.created_at = datetime.now(UTC) - timedelta(minutes=1)

        # Owner's queued job (newest)
        j_queued = enqueue_report_job(
            db,
            user_id=owner_id,
            kind="planning",
            source_id=src_plan,
            snapshot={"queued": True},
        )
        db.commit()

        # Process first two jobs (other_user's + j_fail -> FAILED, then j_ok -> COMPLETED)
        assert process_next_report_job(db) is True
        assert process_next_report_job(db) is True
        assert process_next_report_job(db) is True
        db.commit()

        fail_id = str(j_fail.id)
        ok_id = str(j_ok.id)
        queued_id = str(j_queued.id)

    all_resp = authed.get("/api/v1/report-jobs")
    assert all_resp.status_code == 200
    rows = all_resp.json()
    assert [r["id"] for r in rows] == [queued_id, ok_id, fail_id]
    assert all(r["source_id"] != str(other_src) for r in rows)

    exec_resp = authed.get("/api/v1/report-jobs?kind=execution")
    assert exec_resp.status_code == 200
    assert [r["id"] for r in exec_resp.json()] == [ok_id]
    assert exec_resp.json()[0]["status"] == "COMPLETED"
    assert exec_resp.json()[0]["markdown"] is not None

    failed_resp = authed.get("/api/v1/report-jobs?status=FAILED")
    assert failed_resp.status_code == 200
    assert [r["id"] for r in failed_resp.json()] == [fail_id]

    src_resp = authed.get(f"/api/v1/report-jobs?source_id={src_plan}&limit=1")
    assert src_resp.status_code == 200
    assert [r["id"] for r in src_resp.json()] == [queued_id]

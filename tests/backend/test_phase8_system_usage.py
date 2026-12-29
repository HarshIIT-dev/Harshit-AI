"""Tests for Phase 8.1 owner-scoped system usage & observability summary."""

from __future__ import annotations

import uuid

from app.core.security import hash_password
from app.db.models import AgentRun, ReportJob, User, Workflow
from app.db.session import create_db_engine, create_session_factory
from fastapi.testclient import TestClient


def test_system_usage_requires_auth(client: TestClient) -> None:
    resp = client.get("/api/v1/system/usage")
    assert resp.status_code == 401


def test_system_usage_aggregates_owner_scoped_metrics(
    auth_client: tuple[TestClient, str], test_db_url: str
) -> None:
    authed, _ = auth_client
    me = authed.get("/api/v1/auth/me")
    assert me.status_code == 200
    owner_id = uuid.UUID(me.json()["id"])

    engine = create_db_engine(test_db_url)
    factory = create_session_factory(engine)
    with factory() as db:
        other = User(
            id=uuid.uuid4(),
            email="other-usage@example.com",
            display_name="Other",
            password_hash=hash_password("StrongPass123!"),
        )
        db.add(other)
        db.flush()

        wf_owner = Workflow(
            id=uuid.uuid4(),
            user_id=owner_id,
            original_request="Owner workflow",
            state="SUCCEEDED",
        )
        wf_other = Workflow(
            id=uuid.uuid4(),
            user_id=other.id,
            original_request="Other workflow",
            state="SUCCEEDED",
        )
        db.add_all([wf_owner, wf_other])
        db.flush()

        db.add_all(
            [
                AgentRun(
                    workflow_id=wf_owner.id,
                    agent_role="planner",
                    model_provider="gemini",
                    model_name="gemini-2.5-flash",
                    status="completed",
                    token_usage_json={
                        "prompt_tokens": 120,
                        "completion_tokens": 80,
                        "total_tokens": 200,
                    },
                    metadata_json={"latency_ms": 150.0},
                ),
                AgentRun(
                    workflow_id=wf_owner.id,
                    agent_role="verifier",
                    model_provider="mock",
                    model_name="paios-deterministic-mock-v1",
                    status="failed",
                    token_usage_json={"prompt_tokens": 30, "completion_tokens": 10},
                    metadata_json={"latency_ms": 50.0},
                ),
                # Other user's run must not leak
                AgentRun(
                    workflow_id=wf_other.id,
                    agent_role="planner",
                    model_provider="gemini",
                    model_name="gemini-2.5-flash",
                    status="completed",
                    token_usage_json={
                        "prompt_tokens": 9999,
                        "completion_tokens": 9999,
                        "total_tokens": 19998,
                    },
                    metadata_json={"latency_ms": 999.0},
                ),
                ReportJob(
                    user_id=owner_id,
                    kind="planning",
                    source_id=uuid.uuid4(),
                    status="QUEUED",
                    snapshot_json={},
                ),
                ReportJob(
                    user_id=owner_id,
                    kind="execution",
                    source_id=uuid.uuid4(),
                    status="COMPLETED",
                    snapshot_json={},
                ),
                ReportJob(
                    user_id=other.id,
                    kind="planning",
                    source_id=uuid.uuid4(),
                    status="FAILED",
                    snapshot_json={},
                ),
            ]
        )
        db.commit()

    resp = authed.get("/api/v1/system/usage")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total_agent_runs"] == 2
    assert data["completed_agent_runs"] == 1
    assert data["failed_agent_runs"] == 1
    assert data["total_prompt_tokens"] == 150
    assert data["total_completion_tokens"] == 90
    assert data["total_tokens"] == 240
    assert data["avg_latency_ms"] == 100.0
    assert data["runs_by_provider"] == {"gemini": 1, "mock": 1}
    assert data["report_jobs_queued"] == 1
    assert data["report_jobs_completed"] == 1
    assert data["report_jobs_failed"] == 0

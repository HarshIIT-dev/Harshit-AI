"""Tests for Phase 8.2 owner-scoped, secret-free JSON data export."""

from __future__ import annotations

import json
import uuid

from app.core.security import hash_password
from app.db.models import AuditEvent, Goal, MemoryItem, Project, Task, User, Workflow
from app.db.session import create_db_engine, create_session_factory
from fastapi.testclient import TestClient
from sqlalchemy import select


def test_data_export_requires_auth(client: TestClient) -> None:
    resp = client.get("/api/v1/system/export")
    assert resp.status_code == 401


def test_data_export_is_owner_scoped_secret_free_and_audited(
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
            email="other-export@example.com",
            display_name="Other Export",
            password_hash=hash_password("StrongPass123!"),
        )
        db.add(other)
        db.flush()

        g_owner = Goal(id=uuid.uuid4(), user_id=owner_id, title="Owner Goal")
        g_other = Goal(id=uuid.uuid4(), user_id=other.id, title="Secret Other Goal")
        db.add_all([g_owner, g_other])
        db.flush()

        db.add_all(
            [
                Project(id=uuid.uuid4(), user_id=owner_id, goal_id=g_owner.id, name="Owner Proj"),
                Project(id=uuid.uuid4(), user_id=other.id, goal_id=g_other.id, name="Other Proj"),
                Task(id=uuid.uuid4(), user_id=owner_id, goal_id=g_owner.id, title="Owner Task"),
                Task(id=uuid.uuid4(), user_id=other.id, goal_id=g_other.id, title="Other Task"),
                MemoryItem(
                    id=uuid.uuid4(),
                    user_id=owner_id,
                    category="semantic",
                    title="Owner Mem",
                    content="Prefers dark mode",
                    content_hash="a" * 64,
                    status="active",
                    provenance_type="user_stated",
                    source_trust="high",
                    confirmation_status="confirmed",
                ),
                MemoryItem(
                    id=uuid.uuid4(),
                    user_id=other.id,
                    category="semantic",
                    title="Other Mem",
                    content="Other secret memory",
                    content_hash="b" * 64,
                    status="active",
                    provenance_type="user_stated",
                    source_trust="high",
                    confirmation_status="confirmed",
                ),
                Workflow(
                    id=uuid.uuid4(),
                    user_id=owner_id,
                    goal_id=g_owner.id,
                    original_request="Owner wf",
                    state="READY",
                ),
                Workflow(
                    id=uuid.uuid4(),
                    user_id=other.id,
                    goal_id=g_other.id,
                    original_request="Other wf",
                    state="READY",
                ),
            ]
        )
        db.commit()

    resp = authed.get("/api/v1/system/export")
    assert resp.status_code == 200
    payload = resp.json()
    serialized = json.dumps(payload)

    assert payload["schema_version"] == "1.0"
    assert payload["owner"]["id"] == str(owner_id)
    assert "password_hash" not in serialized
    assert [g["title"] for g in payload["goals"]] == ["Owner Goal"]
    assert [p["name"] for p in payload["projects"]] == ["Owner Proj"]
    assert [t["title"] for t in payload["tasks"]] == ["Owner Task"]
    assert [m["title"] for m in payload["memories"]] == ["Owner Mem"]
    assert [w["original_request"] for w in payload["workflows"]] == ["Owner wf"]

    with factory() as db:
        ev = db.scalar(
            select(AuditEvent).where(
                AuditEvent.actor_id == owner_id,
                AuditEvent.event_type == "system.data_exported",
            )
        )
        assert ev is not None

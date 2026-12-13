"""API, authorization, CSRF, concurrency, and lifecycle tests for Phase 5E memory endpoints."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from app.core.config import Settings
from app.core.security import hash_password
from app.db.models import AuditEvent, MemoryRevision, Project, User
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from app.services.memory import create_memory, upsert_identity_profile
from app.services.memory_admission import evaluate_and_admit_candidate
from app.services.memory_curation import MemoryCandidateProposal, TrustedSourceContext
from fastapi.testclient import TestClient
from sqlalchemy import select


def _bootstrap_owner(client: TestClient) -> str:
    resp = client.post(
        "/api/v1/auth/bootstrap",
        json={
            "email": "owner5e@example.com",
            "display_name": "Owner 5E",
            "password": "StrongPassword123!",
        },
    )
    assert resp.status_code == 201
    csrf = client.cookies.get("paios_csrf")
    assert csrf is not None
    return csrf


def test_memory_api_auth_csrf_and_cross_user_isolation(test_settings: Settings) -> None:
    """Verify unauthenticated rejection, CSRF enforcement, and strict owner isolation."""
    app = create_app(settings=test_settings)
    with TestClient(app) as client:
        # Unauthenticated requests rejected
        assert client.get("/api/v1/memories").status_code == 401
        assert client.get("/api/v1/memories/summary").status_code == 401
        assert client.get("/api/v1/memories/search?q=python").status_code == 401
        assert client.get("/api/v1/identity").status_code == 401

        csrf_alice = _bootstrap_owner(client)

        # Create Bob directly in DB + Alice's & Bob's memories
        engine = create_db_engine(test_settings.database_url.get_secret_value())  # type: ignore[union-attr]
        SessionLocal = create_session_factory(engine)
        try:
            with SessionLocal() as db:
                alice = db.scalar(select(User).where(User.email == "owner5e@example.com"))
                assert alice is not None
                bob = User(
                    email="bob5e@example.com",
                    display_name="Bob",
                    password_hash=hash_password("StrongPassword123!"),
                )
                db.add(bob)
                db.flush()

                alice_mem = create_memory(
                    db,
                    user_id=alice.id,
                    category="semantic",
                    title="Alice Pref",
                    content="Prefers Python 3.12 and FastAPI.",
                    provenance_type="user_stated",
                )
                bob_mem = create_memory(
                    db,
                    user_id=bob.id,
                    category="semantic",
                    title="Bob Secret",
                    content="Bob prefers Python secrets.",
                    provenance_type="user_stated",
                )
                bob_proj = Project(user_id=bob.id, name="Bob Project")
                db.add(bob_proj)
                db.commit()
                bob_mem_id = bob_mem.id
                alice_mem_id = alice_mem.id
                bob_proj_id = bob_proj.id
                db.commit()
        finally:
            engine.dispose()

        # Alice cannot see Bob's memory in list, summary, search, or any ID-based endpoint
        list_resp = client.get("/api/v1/memories")
        assert list_resp.status_code == 200
        assert [i["id"] for i in list_resp.json()["items"]] == [str(alice_mem_id)]

        search_resp = client.get("/api/v1/memories/search?q=Python")
        assert search_resp.status_code == 200
        assert [h["item"]["id"] for h in search_resp.json()["hits"]] == [str(alice_mem_id)]
        assert (
            client.get(
                f"/api/v1/memories/search?q=Python&project_id={bob_proj_id}"
            ).status_code
            == 404
        )

        assert client.get(f"/api/v1/memories/{bob_mem_id}").status_code == 404
        assert (
            client.patch(
                f"/api/v1/memories/{bob_mem_id}",
                headers={"X-CSRF-Token": csrf_alice},
                json={"expected_revision": 1, "content": "hijack"},
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/v1/memories/{bob_mem_id}/confirm",
                headers={"X-CSRF-Token": csrf_alice},
                json={"confirm": True},
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/v1/memories/{bob_mem_id}/archive",
                headers={"X-CSRF-Token": csrf_alice},
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/v1/memories/{bob_mem_id}/restore",
                headers={"X-CSRF-Token": csrf_alice},
            ).status_code
            == 404
        )
        assert (
            client.delete(
                f"/api/v1/memories/{bob_mem_id}",
                headers={"X-CSRF-Token": csrf_alice},
            ).status_code
            == 404
        )

        # Missing CSRF rejected on state-changing routes
        assert (
            client.patch(
                f"/api/v1/memories/{alice_mem_id}",
                json={"expected_revision": 1, "content": "no csrf"},
            ).status_code
            == 403
        )
        assert client.post(f"/api/v1/memories/{alice_mem_id}/archive").status_code == 403
        assert client.delete(f"/api/v1/memories/{alice_mem_id}").status_code == 403

        # Bob session also isolated from Alice
        with TestClient(app) as bob_client:
            login_bob = bob_client.post(
                "/api/v1/auth/login",
                json={"email": "bob5e@example.com", "password": "StrongPassword123!"},
            )
            assert login_bob.status_code == 200
            assert bob_client.get(f"/api/v1/memories/{alice_mem_id}").status_code == 404


def test_memory_lifecycle_edit_confirm_archive_restore_delete_and_identity(
    test_settings: Settings,
) -> None:
    """Verify full lifecycle, optimistic concurrency, sensitivity block, and identity view."""
    app = create_app(settings=test_settings)
    with TestClient(app) as client:
        csrf = _bootstrap_owner(client)

        # Unconfigured identity falls back to account defaults
        id0 = client.get("/api/v1/identity")
        assert id0.status_code == 200
        assert id0.json()["configured"] is False

        engine = create_db_engine(test_settings.database_url.get_secret_value())  # type: ignore[union-attr]
        SessionLocal = create_session_factory(engine)
        try:
            with SessionLocal() as db:
                alice = db.scalar(select(User).where(User.email == "owner5e@example.com"))
                assert alice is not None
                upsert_identity_profile(
                    db,
                    user_id=alice.id,
                    preferred_name="Harshit",
                    principles=["Verify first"],
                    skills=["Python", "PostgreSQL"],
                )
                # Pending AI-inferred candidate
                adm = evaluate_and_admit_candidate(
                    db,
                    candidate=MemoryCandidateProposal(
                        title="Editor Preference",
                        content="Prefers VS Code for backend development.",
                        category="semantic",
                        proposed_provenance_type="ai_inferred",
                        confidence=0.85,
                        relevance_rationale="Observed preference",
                    ),
                    source_context=TrustedSourceContext(
                        user_id=alice.id, source_channel="agent_inference"
                    ),
                )
                assert adm.memory_id is not None
                pending_id = adm.memory_id

                # Expired pending working memory
                exp_wm = create_memory(
                    db,
                    user_id=alice.id,
                    category="working",
                    content="Expired working note",
                    status="pending",
                    confirmation_status="unconfirmed",
                    expires_at=datetime.now(UTC) + timedelta(minutes=5),
                )
                exp_wm.expires_at = datetime.now(UTC) - timedelta(minutes=1)
                db.commit()
                exp_id = exp_wm.id
        finally:
            engine.dispose()

        # Configured versioned identity returned read-only
        id1 = client.get("/api/v1/identity")
        assert id1.status_code == 200
        assert id1.json()["configured"] is True
        assert id1.json()["version"] == 1
        assert id1.json()["skills"] == ["Python", "PostgreSQL"]

        # Summary counts reflect pending item
        sum1 = client.get("/api/v1/memories/summary").json()
        assert sum1["pending_count"] == 1

        # Editing pending AI-inferred memory does NOT promote provenance or confirm it
        patch_ok = client.patch(
            f"/api/v1/memories/{pending_id}",
            headers={"X-CSRF-Token": csrf},
            json={
                "expected_revision": 1,
                "title": "Editor Preference",
                "content": "Prefers VS Code and Cursor for backend work.",
            },
        )
        assert patch_ok.status_code == 200
        assert patch_ok.json()["revision_number"] == 2
        assert patch_ok.json()["provenance_type"] == "ai_inferred"
        assert patch_ok.json()["confirmation_status"] == "unconfirmed"

        # Stale expected_revision -> 409 Conflict
        patch_stale = client.patch(
            f"/api/v1/memories/{pending_id}",
            headers={"X-CSRF-Token": csrf},
            json={"expected_revision": 1, "content": "Stale overwrite"},
        )
        assert patch_stale.status_code == 409

        # Sensitivity block on update -> 422 without echoing secret
        patch_secret = client.patch(
            f"/api/v1/memories/{pending_id}",
            headers={"X-CSRF-Token": csrf},
            json={"expected_revision": 2, "content": "api_key=AIzaSySecretTestKey1234567890abcd"},
        )
        assert patch_secret.status_code == 422
        assert "AIzaSy" not in patch_secret.text

        # Confirm pending memory -> active + confirmed; repeated confirm is idempotent
        conf1 = client.post(
            f"/api/v1/memories/{pending_id}/confirm",
            headers={"X-CSRF-Token": csrf},
            json={"confirm": True},
        )
        assert conf1.status_code == 200
        assert conf1.json()["status"] == "active"
        assert conf1.json()["confirmation_status"] == "confirmed"
        conf2 = client.post(
            f"/api/v1/memories/{pending_id}/confirm",
            headers={"X-CSRF-Token": csrf},
            json={"confirm": True},
        )
        assert conf2.status_code == 200

        # Expired memory cannot be confirmed -> 409
        assert (
            client.post(
                f"/api/v1/memories/{exp_id}/confirm",
                headers={"X-CSRF-Token": csrf},
                json={"confirm": True},
            ).status_code
            == 409
        )

        # Archive excludes from search, keeps revisions; Restore brings it back
        arch = client.post(
            f"/api/v1/memories/{pending_id}/archive", headers={"X-CSRF-Token": csrf}
        )
        assert arch.status_code == 200
        assert arch.json()["status"] == "archived"
        assert client.get("/api/v1/memories/search?q=Cursor").json()["hits"] == []

        detail = client.get(f"/api/v1/memories/{pending_id}").json()
        assert len(detail["revisions"]) == 2
        assert detail["retrieval_eligible"] is False
        assert "STATUS_ARCHIVED" in detail["exclusion_reasons"]

        rest = client.post(
            f"/api/v1/memories/{pending_id}/restore", headers={"X-CSRF-Token": csrf}
        )
        assert rest.status_code == 200
        assert rest.json()["status"] == "active"

        # Permanent delete -> 204, repeated delete -> 404, tombstone has no content
        del1 = client.delete(f"/api/v1/memories/{pending_id}", headers={"X-CSRF-Token": csrf})
        assert del1.status_code == 204
        del2 = client.delete(f"/api/v1/memories/{pending_id}", headers={"X-CSRF-Token": csrf})
        assert del2.status_code == 404

        engine2 = create_db_engine(test_settings.database_url.get_secret_value())  # type: ignore[union-attr]
        SessionLocal2 = create_session_factory(engine2)
        try:
            with SessionLocal2() as db:
                assert (
                    db.scalars(
                        select(MemoryRevision).where(MemoryRevision.memory_id == pending_id)
                    ).all()
                    == []
                )
                tomb = db.scalar(
                    select(AuditEvent).where(
                        AuditEvent.event_type == "memory.deleted",
                        AuditEvent.entity_id == str(pending_id),
                    )
                )
                assert tomb is not None
                assert "Cursor" not in str(tomb.metadata_json)
        finally:
            engine2.dispose()

        # Unknown UUID -> 404
        assert client.get(f"/api/v1/memories/{uuid.uuid4()}").status_code == 404

        # Malformed filters, oversized limits, invalid UUID, and read-only identity enforcement
        assert client.get("/api/v1/memories?limit=101").status_code == 422
        assert client.get("/api/v1/memories?limit=0").status_code == 422
        assert client.get("/api/v1/memories?offset=-1").status_code == 422
        assert client.get("/api/v1/memories?category=nonexistent").status_code == 422
        assert client.get("/api/v1/memories/not-a-uuid").status_code == 422
        assert (
            client.put(
                "/api/v1/identity",
                headers={"X-CSRF-Token": csrf},
                json={"preferred_name": "Hack"},
            ).status_code
            == 405
        )


def test_memory_audit_edge_cases_rejection_restore_and_extra_forbid(
    test_settings: Settings,
) -> None:
    """Verify foreign list filter, extra_forbid user_id, reject->restore block, and dup restore."""
    app = create_app(settings=test_settings)
    with TestClient(app) as client:
        csrf = _bootstrap_owner(client)
        engine = create_db_engine(test_settings.database_url.get_secret_value())  # type: ignore[union-attr]
        SessionLocal = create_session_factory(engine)
        try:
            with SessionLocal() as db:
                alice = db.scalar(select(User).where(User.email == "owner5e@example.com"))
                assert alice is not None
                bob = User(
                    email="bob5e_edge@example.com",
                    display_name="BobEdge",
                    password_hash=hash_password("StrongPassword123!"),
                )
                db.add(bob)
                db.flush()
                bob_proj = Project(user_id=bob.id, name="Bob Proj")
                db.add(bob_proj)

                # Pending candidate to be explicitly rejected
                pend = evaluate_and_admit_candidate(
                    db,
                    candidate=MemoryCandidateProposal(
                        title="Rejectable",
                        content="Candidate to reject explicitly.",
                        category="semantic",
                        proposed_provenance_type="ai_inferred",
                        confidence=0.6,
                        relevance_rationale="Test reject",
                    ),
                    source_context=TrustedSourceContext(
                        user_id=alice.id, source_channel="agent_inference"
                    ),
                )
                # Archived memory that will collide with a newly created active duplicate
                arch = create_memory(
                    db,
                    user_id=alice.id,
                    category="semantic",
                    title="Dup Restore",
                    content="Archived duplicate content.",
                    provenance_type="user_stated",
                )
                arch.status = "archived"
                create_memory(
                    db,
                    user_id=alice.id,
                    category="semantic",
                    title="Dup Restore",
                    content="Archived duplicate content.",
                    provenance_type="user_stated",
                )
                db.commit()
                bob_proj_id = bob_proj.id
                pend_id = pend.memory_id
                arch_id = arch.id
                assert pend_id is not None
        finally:
            engine.dispose()

        # Foreign project_id on GET /memories fails closed (404)
        assert client.get(f"/api/v1/memories?project_id={bob_proj_id}").status_code == 404

        # Client-supplied user_id rejected by extra="forbid"
        assert (
            client.patch(
                f"/api/v1/memories/{arch_id}",
                headers={"X-CSRF-Token": csrf},
                json={
                    "expected_revision": 1,
                    "content": "Valid",
                    "user_id": str(uuid.uuid4()),
                },
            ).status_code
            == 422
        )

        # Explicit reject -> archived+rejected, cannot be restored (409)
        rej = client.post(
            f"/api/v1/memories/{pend_id}/confirm",
            headers={"X-CSRF-Token": csrf},
            json={"confirm": False},
        )
        assert rej.status_code == 200
        assert rej.json()["confirmation_status"] == "rejected"
        assert rej.json()["status"] == "archived"
        assert (
            client.post(
                f"/api/v1/memories/{pend_id}/restore", headers={"X-CSRF-Token": csrf}
            ).status_code
            == 409
        )

        # Restore blocked when an active duplicate already exists (409)
        assert (
            client.post(
                f"/api/v1/memories/{arch_id}/restore", headers={"X-CSRF-Token": csrf}
            ).status_code
            == 409
        )

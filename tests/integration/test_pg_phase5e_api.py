"""PostgreSQL 16 integration & concurrency tests for Phase 5E Memory Management APIs."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from app.core.config import Settings
from app.db.models import MemoryItem, MemoryRevision, User
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from app.services.memory import create_memory
from app.services.memory_admission import evaluate_and_admit_candidate
from app.services.memory_curation import MemoryCandidateProposal, TrustedSourceContext
from fastapi.testclient import TestClient
from sqlalchemy import select

pytestmark = pytest.mark.postgres


def test_pg_phase5e_api_lifecycle_and_concurrent_operations(
    pg_clean_db: str, pg_settings: Settings
) -> None:
    """Verify real PG 16 API requests, concurrent PATCH, concurrent confirm, and delete."""
    app = create_app(pg_settings)
    with TestClient(app) as client:
        boot = client.post(
            "/api/v1/auth/bootstrap",
            json={
                "email": "pg5e_owner@example.com",
                "display_name": "PG 5E",
                "password": "StrongPassword123!",
            },
        )
        assert boot.status_code == 201
        csrf = boot.json()["csrf_token"]
        session_cookie = client.cookies.get("paios_session")
        assert session_cookie

        engine = create_db_engine(pg_clean_db)
        SessionLocal = create_session_factory(engine)
        try:
            with SessionLocal() as db:
                owner = db.scalar(select(User).where(User.email == "pg5e_owner@example.com"))
                assert owner is not None
                m_edit = create_memory(
                    db,
                    user_id=owner.id,
                    category="semantic",
                    title="PG Concurrency",
                    content="Initial PostgreSQL memory content.",
                    provenance_type="user_stated",
                )
                adm = evaluate_and_admit_candidate(
                    db,
                    candidate=MemoryCandidateProposal(
                        title="PG Confirm Race",
                        content="Prefers strict PostgreSQL migrations.",
                        category="procedural",
                        proposed_provenance_type="ai_inferred",
                        confidence=0.9,
                        relevance_rationale="PG test",
                    ),
                    source_context=TrustedSourceContext(
                        user_id=owner.id, source_channel="agent_inference"
                    ),
                )
                db.commit()
                edit_id = m_edit.id
                conf_id = adm.memory_id
                assert conf_id is not None

            # 1. Concurrent PATCH with expected_revision=1 -> one 200, one 409
            def patch_worker(idx: int) -> int:
                with TestClient(app) as c:
                    c.cookies.set("paios_session", session_cookie)
                    c.cookies.set("paios_csrf", csrf)
                    r = c.patch(
                        f"/api/v1/memories/{edit_id}",
                        headers={"X-CSRF-Token": csrf},
                        json={"expected_revision": 1, "content": f"Updated by writer {idx}"},
                    )
                    return r.status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                patch_codes = list(pool.map(patch_worker, [1, 2]))
            assert sorted(patch_codes) == [200, 409]

            # 2. Concurrent POST /confirm -> both 200 idempotent
            def confirm_worker(_i: int) -> int:
                with TestClient(app) as c:
                    c.cookies.set("paios_session", session_cookie)
                    c.cookies.set("paios_csrf", csrf)
                    r = c.post(
                        f"/api/v1/memories/{conf_id}/confirm",
                        headers={"X-CSRF-Token": csrf},
                        json={"confirm": True},
                    )
                    return r.status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                conf_codes = list(pool.map(confirm_worker, [1, 2]))
            assert conf_codes == [200, 200]

            # 3. Search finds confirmed memory via PG FTS
            sr = client.get("/api/v1/memories/search?q=PostgreSQL")
            assert sr.status_code == 200
            assert len(sr.json()["hits"]) >= 1

            # 4. Repeated permanent delete -> 204 then 404 + cascade verified
            assert (
                client.delete(
                    f"/api/v1/memories/{edit_id}", headers={"X-CSRF-Token": csrf}
                ).status_code
                == 204
            )
            assert (
                client.delete(
                    f"/api/v1/memories/{edit_id}", headers={"X-CSRF-Token": csrf}
                ).status_code
                == 404
            )
            with SessionLocal() as db:
                assert db.scalar(select(MemoryItem).where(MemoryItem.id == edit_id)) is None
                assert (
                    db.scalars(
                        select(MemoryRevision).where(MemoryRevision.memory_id == edit_id)
                    ).all()
                    == []
                )

            # 5. Concurrent restore vs delete on PostgreSQL 16
            with SessionLocal() as db:
                owner = db.scalar(select(User).where(User.email == "pg5e_owner@example.com"))
                assert owner is not None
                m_race = create_memory(
                    db,
                    user_id=owner.id,
                    category="semantic",
                    title="PG Restore Race",
                    content="Archived item racing restore vs delete.",
                    provenance_type="user_stated",
                )
                m_race.status = "archived"
                db.commit()
                race_id = m_race.id

            def restore_or_delete(action: str) -> tuple[str, int]:
                with TestClient(app) as c:
                    c.cookies.set("paios_session", session_cookie)
                    c.cookies.set("paios_csrf", csrf)
                    if action == "restore":
                        r = c.post(
                            f"/api/v1/memories/{race_id}/restore",
                            headers={"X-CSRF-Token": csrf},
                        )
                    else:
                        r = c.delete(
                            f"/api/v1/memories/{race_id}",
                            headers={"X-CSRF-Token": csrf},
                        )
                    return action, r.status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                race_out = dict(pool.map(restore_or_delete, ["restore", "delete"]))

            assert race_out["delete"] == 204
            assert race_out["restore"] in (200, 404)
            with SessionLocal() as db:
                assert db.scalar(select(MemoryItem).where(MemoryItem.id == race_id)) is None
        finally:
            engine.dispose()

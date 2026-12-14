"""Phase 6C Domain Intelligence unit, security, classification, and AI-fallback tests."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.security import hash_password
from app.db.models import (
    AuditEvent,
    Goal,
    GoalMilestone,
    IdentityProfile,
    MemoryItem,
    Project,
    ProjectContext,
    ProjectDecision,
    Task,
    User,
)
from app.db.session import create_session_factory
from app.orchestration.provider import ProviderTimeoutError
from fastapi.testclient import TestClient
from sqlalchemy import func, select


class _FailingProvider:
    provider_name = "mock"
    model_name = "failing-mock"

    def generate_structured(self, request: Any, output_schema: Any) -> Any:
        del request, output_schema
        raise ProviderTimeoutError("Simulated provider timeout")


def test_phase6c_domains_requires_auth(client: TestClient) -> None:
    """Verify unauthenticated requests are rejected with 401."""
    assert client.get("/api/v1/domains").status_code == 401
    assert client.get("/api/v1/domains/career/context").status_code == 401
    assert client.get("/api/v1/domains/career/summary").status_code == 401


def test_phase6c_domains_validation_and_empty_states(
    auth_client: tuple[TestClient, str],
) -> None:
    """Verify strict domain/query validation and honest empty domain responses."""
    authed, _csrf = auth_client
    assert authed.get("/api/v1/domains/unknown/context").status_code == 422
    assert authed.get("/api/v1/domains/unclassified/context").status_code == 422
    assert authed.get("/api/v1/domains?bogus=1").status_code == 422
    assert authed.get("/api/v1/domains/career/context?bogus=1").status_code == 422

    ov = authed.get("/api/v1/domains")
    assert ov.status_code == 200
    ov_json = ov.json()
    assert ov_json["read_only"] is True
    assert [d["domain"] for d in ov_json["domains"]] == [
        "career",
        "learning",
        "projects",
        "personal",
    ]
    for dom in ("career", "learning", "projects", "personal"):
        res = authed.get(f"/api/v1/domains/{dom}/context")
        assert res.status_code == 200
        body = res.json()
        assert body["domain"] == dom
        assert body["goals"] == []
        assert body["projects"] == []
        assert body["tasks"] == []
        assert body["memories"] == []
        assert body["ai_recommendations"] == []
        assert body["provider_status"] == "not_requested"
        assert len(body["missing_information"]) >= 1


def test_phase6c_domain_classification_isolation_privacy_and_ai_fallback(
    auth_client: tuple[TestClient, str],
) -> None:
    """Verify 4 domains, unclassified isolation, memory filtering, and AI fallback."""
    authed, _csrf = auth_client
    me = authed.get("/api/v1/auth/me").json()
    engine = authed.app.state.db_engine  # type: ignore[union-attr]
    sf = create_session_factory(engine)

    with sf() as db:
        owner = db.scalar(select(User).where(User.email == me["email"]))
        assert owner is not None

        other = User(
            email="other-6c@example.com",
            display_name="Other User",
            password_hash=hash_password("OtherPass!123"),
        )
        db.add(other)
        db.flush()

        db.add(
            IdentityProfile(
                user_id=owner.id,
                version=1,
                is_active=True,
                preferred_name="Owner",
                skills_json=["Python", "PostgreSQL"],
                preferences_json={
                    "target_roles": ["Staff Backend Engineer"],
                    "api_key": "should-be-filtered",
                },
                constraints_json={"medical_record": "private", "max_hours_per_week": 40},
            )
        )

        g_career = Goal(user_id=owner.id, title="Staff Engineer Track", category="career")
        g_learn = Goal(user_id=owner.id, title="Distributed Systems Course", category="learning")
        g_proj = Goal(user_id=owner.id, title="Ship PAIOS", category="projects")
        g_pers = Goal(user_id=owner.id, title="Marathon Prep", category="personal")
        g_other = Goal(user_id=other.id, title="Foreign Career Goal", category="career")
        db.add_all([g_career, g_learn, g_proj, g_pers, g_other])
        db.flush()

        db.add(
            GoalMilestone(
                user_id=owner.id,
                goal_id=g_career.id,
                title="AWS Solutions Architect Certification",
                status="completed",
                evidence_status="verified",
                position=0,
            )
        )
        db.add(
            GoalMilestone(
                user_id=owner.id,
                goal_id=g_learn.id,
                title="Raft Consensus Lab",
                status="blocked",
                position=0,
            )
        )

        p_proj = Project(user_id=owner.id, goal_id=g_proj.id, name="PAIOS Engine")
        db.add(p_proj)
        db.flush()
        db.add(
            ProjectContext(
                user_id=owner.id,
                project_id=p_proj.id,
                technology_stack_json=["FastAPI", "PostgreSQL 16"],
                current_blockers_json=["Pending load test"],
            )
        )
        db.add(
            ProjectDecision(
                user_id=owner.id,
                project_id=p_proj.id,
                title="Use SQLAlchemy 2.x",
                description="Keep deterministic ORM layer.",
                rationale="Strong transaction control.",
            )
        )

        # Unlinked task must remain unclassified (NOT in personal)
        t_unlinked = Task(user_id=owner.id, title="Unlinked Errand", status="pending")
        t_learn = Task(
            user_id=owner.id,
            goal_id=g_learn.id,
            title="Midterm Exam Review",
            status="pending",
        )
        db.add_all([t_unlinked, t_learn])

        # Confirmed vs unconfirmed/expired/foreign memories
        m_career_ok = MemoryItem(
            user_id=owner.id,
            goal_id=g_career.id,
            category="semantic",
            title="Career Certification Note",
            content="Completed PostgreSQL certification prep.",
            content_hash=hashlib.sha256(b"m_career_ok").hexdigest(),
            provenance_type="user_stated",
            confirmation_status="confirmed",
            status="active",
        )
        m_unconfirmed = MemoryItem(
            user_id=owner.id,
            goal_id=g_career.id,
            category="semantic",
            title="Unconfirmed Rumor",
            content="Should not appear in career context.",
            content_hash=hashlib.sha256(b"m_unconfirmed").hexdigest(),
            provenance_type="ai_inferred",
            confirmation_status="unconfirmed",
            status="active",
        )
        m_expired = MemoryItem(
            user_id=owner.id,
            goal_id=g_career.id,
            category="semantic",
            title="Expired Note",
            content="Expired career note.",
            content_hash=hashlib.sha256(b"m_expired").hexdigest(),
            provenance_type="user_stated",
            confirmation_status="confirmed",
            status="active",
            expires_at=datetime.now(UTC) - timedelta(days=1),
        )
        m_other = MemoryItem(
            user_id=other.id,
            goal_id=g_other.id,
            category="semantic",
            title="Other User Secret",
            content="Cross-user leak check.",
            content_hash=hashlib.sha256(b"m_other").hexdigest(),
            provenance_type="user_stated",
            confirmation_status="confirmed",
            status="active",
        )
        db.add_all([m_career_ok, m_unconfirmed, m_expired, m_other])
        db.commit()
        audit_before = db.scalar(select(func.count(AuditEvent.id))) or 0

    # Overview includes unclassified counts separately from personal
    ov = authed.get("/api/v1/domains").json()
    assert ov["unclassified_counts"]["task_count"] >= 1

    # Career domain checks
    career = authed.get("/api/v1/domains/career/context?include_ai=true").json()
    assert career["provider_status"] == "succeeded"
    assert len(career["ai_recommendations"]) >= 1
    assert all(r["provenance_type"] == "ai_inferred" for r in career["ai_recommendations"])
    assert career["domain_focus"]["target_roles"] == ["Staff Backend Engineer"]
    assert "AWS Solutions Architect Certification" in (
        career["domain_focus"]["certifications_and_credentials"]
    )
    mem_titles = {m["title"] for m in career["memories"]}
    assert "Career Certification Note" in mem_titles
    assert "Unconfirmed Rumor" not in mem_titles
    assert "Expired Note" not in mem_titles
    assert "Other User Secret" not in mem_titles
    goal_titles = {g["title"] for g in career["goals"]}
    assert "Staff Engineer Track" in goal_titles
    assert "Foreign Career Goal" not in goal_titles
    assert "Distributed Systems Course" not in goal_titles

    # Learning domain checks
    learning = authed.get("/api/v1/domains/learning/context").json()
    assert "mastery" in learning["domain_focus"]["mastery_disclaimer"].lower()
    assert len(learning["blockers"]) >= 1

    # Projects domain checks
    projects = authed.get("/api/v1/domains/projects/summary").json()
    assert projects["summary"]["project_count"] == 1
    assert projects["summary"]["decision_count"] == 1

    # Personal domain checks: unlinked task excluded, sensitive keys stripped
    personal = authed.get("/api/v1/domains/personal/context").json()
    assert all(t["title"] != "Unlinked Errand" for t in personal["tasks"])
    prefs = personal["domain_focus"]["preferences_and_constraints"]["preferences"]
    consts = personal["domain_focus"]["preferences_and_constraints"]["constraints"]
    assert "api_key" not in prefs
    assert "medical_record" not in consts
    assert consts.get("max_hours_per_week") == 40

    # AI provider failure falls back deterministically without fabricating recommendations
    orig_provider = authed.app.state.model_provider  # type: ignore[union-attr]
    authed.app.state.model_provider = _FailingProvider()  # type: ignore[union-attr]
    try:
        fallback = authed.get("/api/v1/domains/career/context?include_ai=true")
        assert fallback.status_code == 200
        fb = fallback.json()
        assert fb["provider_status"] == "unavailable_fallback_deterministic"
        assert fb["ai_recommendations"] == []
        assert len(fb["deterministic_observations"]) >= 1
    finally:
        authed.app.state.model_provider = orig_provider  # type: ignore[union-attr]

    # Verify read-only behavior (no audit/entity mutations from GET requests)
    with sf() as db:
        audit_after = db.scalar(select(func.count(AuditEvent.id))) or 0
        assert audit_after == audit_before


def test_phase6c1_identity_privacy_gap_provenance_and_scoped_memory(
    auth_client: tuple[TestClient, str],
) -> None:
    """Verify 6C-M01 recursive identity sanitization, 6C-M02 gap provenance, and 6C-L02."""
    authed, _csrf = auth_client
    me = authed.get("/api/v1/auth/me").json()
    engine = authed.app.state.db_engine  # type: ignore[union-attr]
    sf = create_session_factory(engine)

    deep_nested: dict[str, Any] = {"ok": "val"}
    for _ in range(8):
        deep_nested = {"wrap": deep_nested}

    with sf() as db:
        owner = db.scalar(select(User).where(User.email == me["email"]))
        assert owner is not None

        db.add(
            IdentityProfile(
                user_id=owner.id,
                version=1,
                is_active=True,
                preferred_name="Owner",
                skills_json=["Python", "sk-1234567890abcdef1234567890"],
                preferences_json={
                    "target_roles": ["Staff Engineer", "AKIAIOSFODNN7EXAMPLE"],
                    "work_style": {
                        "safe": "async",
                        "nested": {"api_token": "secret-tok-123"},
                    },
                    "daily_routine": [
                        "morning run",
                        "Bearer eyJhbGciOiJIUzI1NiJ9.payload123456.sig123456",
                        {"Password": "do-not-leak"},
                    ],
                    "timezone": "UTC",
                    "unknown_extra_key": "must-be-excluded",
                    "communication_style": deep_nested,
                },
                constraints_json={
                    "max_hours_per_week": 40,
                    "MEDICAL_NOTE": "private",
                    "quiet_hours": {"start": "22:00", "secret_pin": "1234"},
                },
            )
        )

        g_career = Goal(user_id=owner.id, title="Career Goal", category="career")
        g_proj = Goal(user_id=owner.id, title="Projects Goal", category="projects")
        db.add_all([g_career, g_proj])
        db.flush()

        # 6C-L02: 55 recent project memories must not crowd out 2 older career memories
        for idx in range(2):
            db.add(
                MemoryItem(
                    user_id=owner.id,
                    goal_id=g_career.id,
                    category="semantic",
                    title=f"Older Career Memory {idx}",
                    content="Important career credential",
                    content_hash=hashlib.sha256(f"older-car-{idx}".encode()).hexdigest(),
                    provenance_type="user_stated",
                    confirmation_status="confirmed",
                    status="active",
                    updated_at=datetime.now(UTC) - timedelta(days=10),
                )
            )
        for idx in range(55):
            db.add(
                MemoryItem(
                    user_id=owner.id,
                    goal_id=g_proj.id,
                    category="semantic",
                    title=f"Recent Project Memory {idx}",
                    content="Project architecture note",
                    content_hash=hashlib.sha256(f"rec-proj-{idx}".encode()).hexdigest(),
                    provenance_type="user_stated",
                    confirmation_status="confirmed",
                    status="active",
                )
            )
        db.commit()

    # 6C-M01: Check serialized API responses for both career and personal
    career = authed.get("/api/v1/domains/career/context?include_ai=true").json()
    career_text = str(career)
    assert "sk-1234567890abcdef1234567890" not in career_text
    assert "AKIAIOSFODNN7EXAMPLE" not in career_text
    assert "secret-tok-123" not in career_text
    assert "do-not-leak" not in career_text
    assert "unknown_extra_key" not in career_text
    assert "MEDICAL_NOTE" not in career_text
    assert career["identity_summary"]["skills"] == ["Python"]
    assert career["identity_summary"]["preferences"]["target_roles"] == ["Staff Engineer"]
    assert career["identity_summary"]["preferences"]["work_style"] == {"safe": "async"}
    assert "daily_routine" not in career["identity_summary"]["preferences"]

    # 6C-L02: Career memories are not crowded out by 55 project memories
    car_mem_titles = {m["title"] for m in career["memories"]}
    assert "Older Career Memory 0" in car_mem_titles
    assert "Older Career Memory 1" in car_mem_titles

    personal = authed.get("/api/v1/domains/personal/context").json()
    pers_text = str(personal)
    assert "do-not-leak" not in pers_text
    assert "secret_pin" not in pers_text
    assert "eyJhbGciOiJIUzI1NiJ9" not in pers_text
    assert "target_roles" not in personal["identity_summary"]["preferences"]
    assert personal["identity_summary"]["skills"] == []
    pers_prefs = personal["domain_focus"]["preferences_and_constraints"]["preferences"]
    assert pers_prefs["timezone"] == "UTC"
    assert pers_prefs["daily_routine"] == ["morning run"]
    assert personal["domain_focus"]["preferences_and_constraints"]["constraints"] == {
        "max_hours_per_week": 40,
        "quiet_hours": {"start": "22:00"},
    }
    # Deeply nested communication_style (>6 levels) was excluded safely
    assert "communication_style" not in personal["identity_summary"]["preferences"]

    # Stored IdentityProfile in DB was NOT mutated
    with sf() as db:
        prof = db.scalar(select(IdentityProfile).where(IdentityProfile.is_active.is_(True)))
        assert prof is not None
        assert "unknown_extra_key" in prof.preferences_json

    # 6C-M02: AI-inferred gaps carry explicit provenance_type="ai_inferred"
    class _GapProvider:
        provider_name = "mock"
        model_name = "gap-mock"

        def generate_structured(self, request: Any, output_schema: Any) -> Any:
            del request
            from app.orchestration.provider import StructuredGenerationResult, TokenUsage

            return StructuredGenerationResult(
                output=output_schema.model_validate(
                    {
                        "observations": [],
                        "recommendations": ["Practice system design"],
                        "identified_gaps": ["Distributed consensus depth"],
                        "missing_information": [],
                    }
                ),
                raw_text="{}",
                model_name="gap-mock",
                provider_name="mock",
                latency_ms=1.0,
                token_usage=TokenUsage(),
            )

    orig_provider = authed.app.state.model_provider  # type: ignore[union-attr]
    authed.app.state.model_provider = _GapProvider()  # type: ignore[union-attr]
    try:
        gap_res = authed.get("/api/v1/domains/career/context?include_ai=true").json()
        gaps = gap_res["domain_focus"]["identified_skill_gaps"]
        assert len(gaps) == 1
        assert gaps[0]["kind"] == "ai_recommendation"
        assert gaps[0]["provenance_type"] == "ai_inferred"
        assert gaps[0]["detail"] == "Distributed consensus depth"
    finally:
        authed.app.state.model_provider = orig_provider  # type: ignore[union-attr]

    # 6C.2-L03: Direct validation test rejecting forged gap objects / provenance
    import pytest
    from app.schemas.domains import DomainRecommendationProposal
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        DomainRecommendationProposal.model_validate(
            {
                "observations": [],
                "recommendations": [],
                "identified_gaps": [
                    {"detail": "Forged user fact", "provenance_type": "user_stated"}
                ],
                "missing_information": [],
            }
        )

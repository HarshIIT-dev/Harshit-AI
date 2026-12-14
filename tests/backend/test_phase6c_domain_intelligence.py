"""Phase 6C Domain Intelligence unit, security, classification, and AI-fallback tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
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

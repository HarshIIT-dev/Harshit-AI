"""Phase 6B unit, lifecycle, progress/health, and API security tests."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest
from app.core.security import hash_password
from app.db.models import AuditEvent, Goal, GoalMilestone, GoalProposal, User
from app.db.session import create_db_engine, create_session_factory
from app.orchestration.provider import DeterministicMockProvider
from app.schemas.goal_intelligence import (
    GoalDecompositionProposal,
    ProposedMilestone,
    SuccessCriterion,
)
from app.services.goal_intelligence import (
    GoalIntelligenceError,
    _validate_and_sanitize_proposal,
    generate_goal_proposal,
)
from app.services.goal_progress import (
    DependencyValidationError,
    compute_goal_health,
    validate_dependency_dag,
)
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, select


def test_success_criterion_and_dependency_dag_validation() -> None:
    """Validate typed criteria and deterministic DAG cycle/self/duplicate/missing detection."""
    with pytest.raises(ValidationError):
        SuccessCriterion(
            criterion_id="c1",
            criterion_type="numeric",
            description="Missing target and unit",
        )
    with pytest.raises(ValidationError):
        SuccessCriterion(
            criterion_id="c2",
            criterion_type="evidence",
            description="Missing required_evidence",
        )

    assert validate_dependency_dag(
        node_ids=["a", "b", "c"],
        edges=[("b", "a"), ("c", "b")],
    ) == ["a", "b", "c"]

    with pytest.raises(DependencyValidationError, match="Self-dependency"):
        validate_dependency_dag(node_ids=["a"], edges=[("a", "a")])

    with pytest.raises(DependencyValidationError, match="Circular dependency"):
        validate_dependency_dag(node_ids=["a", "b"], edges=[("a", "b"), ("b", "a")])

    with pytest.raises(DependencyValidationError, match="Duplicate dependency"):
        validate_dependency_dag(node_ids=["a", "b"], edges=[("b", "a"), ("b", "a")])

    with pytest.raises(DependencyValidationError, match="unknown milestone"):
        validate_dependency_dag(node_ids=["a"], edges=[("a", "missing")])


def test_nesting_depth_and_provenance_clamping() -> None:
    """Reject nesting > 2 and clamp model-forged provenance to ai_inferred."""
    c = SuccessCriterion(
        criterion_id="c1", criterion_type="boolean", description="Check passed"
    )
    deep = GoalDecompositionProposal(
        outcome_summary="Too deep",
        milestones=[
            ProposedMilestone(
                proposal_milestone_id="m1", title="L1", position=0, success_criteria=[c]
            ),
            ProposedMilestone(
                proposal_milestone_id="m2",
                title="L2",
                parent_proposal_milestone_id="m1",
                position=1,
                success_criteria=[c],
            ),
            ProposedMilestone(
                proposal_milestone_id="m3",
                title="L3",
                parent_proposal_milestone_id="m2",
                position=2,
                success_criteria=[c],
            ),
        ],
    )
    with pytest.raises(GoalIntelligenceError, match="nesting depth"):
        _validate_and_sanitize_proposal(deep)

    forged = GoalDecompositionProposal(
        outcome_summary="Forged provenance",
        milestones=[
            ProposedMilestone(
                proposal_milestone_id="m1",
                title="M1",
                position=0,
                provenance_type="user_stated",
                success_criteria=[c],
            )
        ],
    )
    sanitized, summary = _validate_and_sanitize_proposal(forged)
    assert sanitized.milestones[0].provenance_type == "ai_inferred"
    assert summary["provenance_clamped_count"] == 1


def test_goal_intelligence_lifecycle_progress_health_and_security(
    auth_client: tuple[TestClient, str],
    test_db_url: str,
) -> None:
    """End-to-end Phase 6B proposal lifecycle, evidence gating, stale detection, and IDOR checks."""
    authed, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}

    # 1. Create goal via existing CRUD API
    goal_resp = authed.post(
        "/api/v1/goals",
        headers=headers,
        json={
            "title": "Become Data Engineering Ready",
            "description": "Master SQL, ETL pipelines, and distributed processing.",
            "category": "career",
            "priority": "high",
            "target_date": (date.today() + timedelta(days=30)).isoformat(),
        },
    )
    assert goal_resp.status_code == 201
    goal_id = goal_resp.json()["id"]

    # 2. Progress on goal with 0 milestones is explicitly not_yet_measurable
    prog0 = authed.get(f"/api/v1/goals/{goal_id}/progress")
    assert prog0.status_code == 200
    assert prog0.json()["measurable"] is False
    assert prog0.json()["completion_percentage"] is None
    assert prog0.json()["progress_state"] == "not_yet_measurable"

    health0 = authed.get(f"/api/v1/goals/{goal_id}/health")
    assert health0.status_code == 200
    assert health0.json()["health_state"] == "NEEDS_INFORMATION"

    # 3. Generate proposal (must NOT create milestones yet)
    gen_resp = authed.post(
        f"/api/v1/goals/{goal_id}/proposals",
        headers=headers,
        json={"additional_context": "Focus on PostgreSQL and Python."},
    )
    assert gen_resp.status_code == 201
    prop = gen_resp.json()
    assert prop["status"] == "READY_FOR_REVIEW"
    assert prop["proposal_version"] == 1
    assert len(prop["proposal_json"]["milestones"]) == 3

    graph_before = authed.get(f"/api/v1/goals/{goal_id}/milestones/dependencies")
    assert graph_before.status_code == 200
    assert graph_before.json()["milestones"] == []

    # 4. CSRF required on state-changing proposal approval
    no_csrf = authed.post(
        f"/api/v1/goals/{goal_id}/proposals/{prop['id']}/approve",
        json={"expected_proposal_version": 1},
    )
    assert no_csrf.status_code == 403

    # 5. Approve and apply proposal atomically
    app_resp = authed.post(
        f"/api/v1/goals/{goal_id}/proposals/{prop['id']}/approve",
        headers=headers,
        json={"expected_proposal_version": 1},
    )
    assert app_resp.status_code == 200
    assert app_resp.json()["status"] == "APPLIED"

    # Duplicate application fails with 409
    dup_resp = authed.post(
        f"/api/v1/goals/{goal_id}/proposals/{prop['id']}/approve",
        headers=headers,
        json={"expected_proposal_version": 2},
    )
    assert dup_resp.status_code == 409

    # 6. Inspect dependency graph & enforce prerequisite + evidence gating
    graph_after = authed.get(f"/api/v1/goals/{goal_id}/milestones/dependencies").json()
    assert len(graph_after["milestones"]) == 3
    assert len(graph_after["edges"]) == 2
    assert graph_after["has_cycle"] is False
    ms_by_title = {m["title"]: m for m in graph_after["milestones"]}
    m_found = ms_by_title["Establish Core Foundations"]
    m_build = ms_by_title["Build Practical Deliverable"]

    # Cannot complete m_build before m_found is completed (and before evidence)
    early_comp = authed.patch(
        f"/api/v1/goals/{goal_id}/milestones/{m_build['id']}/status",
        headers=headers,
        json={"status": "completed"},
    )
    assert early_comp.status_code == 409

    # m_found has evidence_requirements -> submit evidence then complete m_found
    assert (
        authed.patch(
            f"/api/v1/goals/{goal_id}/milestones/{m_found['id']}/status",
            headers=headers,
            json={"status": "completed"},
        ).status_code
        == 409
    )
    assert (
        authed.post(
            f"/api/v1/goals/{goal_id}/milestones/{m_found['id']}/evidence",
            headers=headers,
            json={"summary": "Completed 10 baseline SQL exercises.", "mark_ready_for_review": True},
        ).status_code
        == 200
    )
    comp_found = authed.patch(
        f"/api/v1/goals/{goal_id}/milestones/{m_found['id']}/status",
        headers=headers,
        json={"status": "completed"},
    )
    assert comp_found.status_code == 200

    # m_build still requires evidence ('awaiting_evidence')
    no_ev = authed.patch(
        f"/api/v1/goals/{goal_id}/milestones/{m_build['id']}/status",
        headers=headers,
        json={"status": "completed"},
    )
    assert no_ev.status_code == 409

    ev_resp = authed.post(
        f"/api/v1/goals/{goal_id}/milestones/{m_build['id']}/evidence",
        headers=headers,
        json={"summary": "ETL pipeline and pytest suite passed", "mark_ready_for_review": True},
    )
    assert ev_resp.status_code == 200
    assert ev_resp.json()["evidence_status"] == "ready_for_review"

    comp_build = authed.patch(
        f"/api/v1/goals/{goal_id}/milestones/{m_build['id']}/status",
        headers=headers,
        json={"status": "completed"},
    )
    assert comp_build.status_code == 200
    assert comp_build.json()["evidence_status"] == "verified"

    prog_mid = authed.get(f"/api/v1/goals/{goal_id}/progress").json()
    # weights: m_found=1.0, m_build=2.0, m_review=1.0 -> 3.0/4.0 = 75.0%
    assert prog_mid["completion_percentage"] == 75.0

    # 7. Stale goal version detection: generate proposal, update goal, then try approving
    prop2 = authed.post(
        f"/api/v1/goals/{goal_id}/proposals",
        headers=headers,
        json={},
    ).json()
    upd = authed.patch(
        f"/api/v1/goals/{goal_id}",
        headers=headers,
        json={"description": "Updated description bumps goal.version"},
    )
    assert upd.status_code == 200
    assert upd.json()["version"] == 2

    stale_app = authed.post(
        f"/api/v1/goals/{goal_id}/proposals/{prop2['id']}/approve",
        headers=headers,
        json={"expected_proposal_version": 1},
    )
    assert stale_app.status_code == 409
    assert "Stale proposal" in stale_app.json()["detail"]

    # Rejecting prop2 works cleanly
    rej = authed.post(
        f"/api/v1/goals/{goal_id}/proposals/{prop2['id']}/reject",
        headers=headers,
        json={"expected_proposal_version": 1, "reason": "Stale"},
    )
    assert rej.status_code == 200
    assert rej.json()["status"] == "REJECTED"

    # 8. Cross-user isolation & adversarial provider failure modes
    engine = create_db_engine(test_db_url)
    factory = create_session_factory(engine)
    db = factory()
    try:
        other = User(
            email="other-6b@example.com",
            display_name="Other 6B",
            password_hash=hash_password("OtherPass6B!123"),
        )
        db.add(other)
        db.flush()
        other_goal = Goal(user_id=other.id, title="Other Secret Goal", category="career")
        db.add(other_goal)
        db.commit()
        other_goal_id = other_goal.id

        # Adversarial mock provider tests (cycle + timeout)
        owner_user = db.scalar(select(User).where(User.email == "owner@example.com"))
        assert owner_user is not None
        g_uuid = uuid.UUID(goal_id)

        cyc_res = generate_goal_proposal(
            db,
            user=owner_user,
            goal_id=g_uuid,
            provider=DeterministicMockProvider(scenario="goal_cycle"),
        )
        assert cyc_res.status == "FAILED"
        assert "Circular dependency" in (cyc_res.failure_reason or "")

        to_res = generate_goal_proposal(
            db,
            user=owner_user,
            goal_id=g_uuid,
            provider=DeterministicMockProvider(scenario="timeout"),
            max_retries=1,
        )
        assert to_res.status == "FAILED"
        assert "ProviderTimeoutError" in (to_res.failure_reason or "")

        # Verify BLOCKED and OVERDUE health states
        g_row = db.scalar(select(Goal).where(Goal.id == g_uuid))
        assert g_row is not None
        blocked_ms = GoalMilestone(
            user_id=owner_user.id,
            goal_id=g_row.id,
            title="Blocked MS",
            status="blocked",
            position=9,
        )
        db.add(blocked_ms)
        db.flush()
        assert compute_goal_health(db, user_id=owner_user.id, goal=g_row).health_state == "BLOCKED"

        blocked_ms.target_date = date.today() - timedelta(days=2)
        db.flush()
        assert compute_goal_health(db, user_id=owner_user.id, goal=g_row).health_state == "OVERDUE"
        db.rollback()

        audit_cnt = db.scalar(select(func.count(AuditEvent.id))) or 0
        assert audit_cnt >= 4
        assert db.scalar(select(func.count(GoalProposal.id))) >= 2
    finally:
        db.close()
        engine.dispose()

    assert authed.get(f"/api/v1/goals/{other_goal_id}/progress").status_code == 404
    assert authed.get(f"/api/v1/goals/{other_goal_id}/health").status_code == 404
    assert (
        authed.post(
            f"/api/v1/goals/{other_goal_id}/proposals", headers=headers, json={}
        ).status_code
        == 404
    )

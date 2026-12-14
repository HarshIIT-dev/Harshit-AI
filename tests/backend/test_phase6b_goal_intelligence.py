"""Phase 6B unit, lifecycle, progress/health, and API security tests."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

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
        json={"status": "completed", "expected_goal_version": 2},
    )
    assert early_comp.status_code == 409

    # m_found has evidence_requirements -> submit evidence then complete m_found
    assert (
        authed.patch(
            f"/api/v1/goals/{goal_id}/milestones/{m_found['id']}/status",
            headers=headers,
            json={"status": "completed", "expected_goal_version": 2},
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
        json={"status": "completed", "expected_goal_version": 3},
    )
    assert comp_found.status_code == 200

    # m_build still requires evidence ('awaiting_evidence')
    no_ev = authed.patch(
        f"/api/v1/goals/{goal_id}/milestones/{m_build['id']}/status",
        headers=headers,
        json={"status": "completed", "expected_goal_version": 4},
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
        json={"status": "completed", "expected_goal_version": 5},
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
    assert upd.json()["version"] == 7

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


def test_phase6b1_audit_remediation_unit_regressions(
    auth_client: tuple[TestClient, str],
) -> None:
    """Verify 6B-L01, 6B-L02, 6B-L03, and 6B-L05 rules at the API and service layers."""
    c, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}

    # 6B-L05: Manual progress on POST / PATCH cannot inject or overwrite calculated progress
    created = c.post(
        "/api/v1/goals",
        json={"title": "Auth Progress Goal", "category": "career", "progress": 85},
        headers=headers,
    )
    assert created.status_code == 201
    g = created.json()
    goal_id = g["id"]
    assert g["progress"] == 0
    assert g["measurable"] is False
    assert g["progress_state"] == "not_yet_measurable"
    assert g["completion_percentage"] is None

    patched_manual = c.patch(
        f"/api/v1/goals/{goal_id}",
        json={"progress": 99},
        headers=headers,
    )
    assert patched_manual.status_code == 200
    assert patched_manual.json()["progress"] == 0
    assert patched_manual.json()["measurable"] is False
    # Sending only ignored 'progress' does not bump goal.version
    assert patched_manual.json()["version"] == 1

    # Generate & approve proposal -> goal becomes measurable
    prop = c.post(f"/api/v1/goals/{goal_id}/proposals", headers=headers, json={}).json()
    app_res = c.post(
        f"/api/v1/goals/{goal_id}/proposals/{prop['id']}/approve",
        headers=headers,
        json={"expected_proposal_version": 1},
    )
    assert app_res.status_code == 200

    graph = c.get(f"/api/v1/goals/{goal_id}/milestones/dependencies").json()
    ms_list = graph["milestones"]
    m1_id = ms_list[0]["id"]
    m2_id = ms_list[1]["id"]
    m3_id = ms_list[2]["id"]

    # 6B-L03: Evidence allowed on pending, in_progress, blocked; appended without auto-complete
    ev1 = c.post(
        f"/api/v1/goals/{goal_id}/milestones/{m1_id}/evidence",
        headers=headers,
        json={"summary": "Initial draft", "mark_ready_for_review": False},
    )
    assert ev1.status_code == 200
    assert len(ev1.json()["evidence_json"]) == 1
    assert ev1.json()["status"] == "pending"

    assert (
        c.patch(
            f"/api/v1/goals/{goal_id}/milestones/{m1_id}/status",
            headers=headers,
            json={"status": "in_progress", "expected_goal_version": 3},
        ).status_code
        == 200
    )
    ev2 = c.post(
        f"/api/v1/goals/{goal_id}/milestones/{m1_id}/evidence",
        headers=headers,
        json={"summary": "Final benchmark", "mark_ready_for_review": True},
    )
    assert ev2.status_code == 200
    assert len(ev2.json()["evidence_json"]) == 2
    assert ev2.json()["status"] == "in_progress"

    # Blocked milestone also accepts evidence without auto-completing
    assert (
        c.patch(
            f"/api/v1/goals/{goal_id}/milestones/{m2_id}/status",
            headers=headers,
            json={"status": "blocked", "expected_goal_version": 5},
        ).status_code
        == 200
    )
    ev_blk = c.post(
        f"/api/v1/goals/{goal_id}/milestones/{m2_id}/evidence",
        headers=headers,
        json={"summary": "Blocker diagnostic log", "mark_ready_for_review": False},
    )
    assert ev_blk.status_code == 200
    assert ev_blk.json()["status"] == "blocked"

    # Complete m1 -> evidence on completed milestone must be rejected (409)
    assert (
        c.patch(
            f"/api/v1/goals/{goal_id}/milestones/{m1_id}/status",
            headers=headers,
            json={"status": "completed", "expected_goal_version": 7},
        ).status_code
        == 200
    )
    ev_done = c.post(
        f"/api/v1/goals/{goal_id}/milestones/{m1_id}/evidence",
        headers=headers,
        json={"summary": "Post-completion tamper"},
    )
    assert ev_done.status_code == 409

    # Skip m3 -> evidence on skipped milestone must be rejected (409)
    assert (
        c.patch(
            f"/api/v1/goals/{goal_id}/milestones/{m3_id}/status",
            headers=headers,
            json={"status": "skipped", "expected_goal_version": 8},
        ).status_code
        == 200
    )
    ev_skip = c.post(
        f"/api/v1/goals/{goal_id}/milestones/{m3_id}/evidence",
        headers=headers,
        json={"summary": "Skipped milestone evidence"},
    )
    assert ev_skip.status_code == 409

    # 6B-L05: Calculated progress is reflected across /goals, /dashboard, and /personal-context
    goal_after = c.get(f"/api/v1/goals/{goal_id}").json()
    assert goal_after["measurable"] is True
    assert goal_after["completion_percentage"] == 33.33
    assert goal_after["progress"] == 33

    # Manual PATCH progress=10 cannot overwrite calculated 33.33%
    patch_override = c.patch(f"/api/v1/goals/{goal_id}", headers=headers, json={"progress": 10})
    assert patch_override.status_code == 200
    assert patch_override.json()["completion_percentage"] == 33.33
    assert patch_override.json()["progress"] == 33

    dash = c.get("/api/v1/dashboard/summary").json()
    dash_goal = next(item for item in dash["active_goals"] if item["id"] == goal_id)
    assert dash_goal["completion_percentage"] == 33.33

    ctx = c.get("/api/v1/personal-context?scope=career").json()
    ctx_goal = next(item for item in ctx["active_goals"] if item["id"] == goal_id)
    assert ctx_goal["completion_percentage"] == 33.33

    # 6B-L02 & 6B.2: Missing expected_goal_version -> 422; stale expected_goal_version -> 409
    missing_ms = c.patch(
        f"/api/v1/goals/{goal_id}/milestones/{m2_id}/status",
        headers=headers,
        json={"status": "in_progress"},
    )
    assert missing_ms.status_code == 422
    stale_ms = c.patch(
        f"/api/v1/goals/{goal_id}/milestones/{m2_id}/status",
        headers=headers,
        json={"status": "in_progress", "expected_goal_version": 999},
    )
    assert stale_ms.status_code == 409

    # 6B-L01 & 6B-L02: Proposal expiry persistence + repeated rejection + archived goal
    prop2 = c.post(f"/api/v1/goals/{goal_id}/proposals", headers=headers, json={}).json()
    rej1 = c.post(
        f"/api/v1/goals/{goal_id}/proposals/{prop2['id']}/reject",
        headers=headers,
        json={"expected_proposal_version": 1, "reason": "Not needed"},
    )
    assert rej1.status_code == 200
    assert rej1.json()["status"] == "REJECTED"
    # Repeated rejection returns 409
    rej2 = c.post(
        f"/api/v1/goals/{goal_id}/proposals/{prop2['id']}/reject",
        headers=headers,
        json={"expected_proposal_version": 2},
    )
    assert rej2.status_code == 409

    # Expiry persistence test via DB timestamp backdate
    prop3 = c.post(f"/api/v1/goals/{goal_id}/proposals", headers=headers, json={}).json()
    engine = c.app.state.db_engine  # type: ignore[union-attr]
    sf = create_session_factory(engine)
    with sf() as db:
        p3_row = db.scalar(select(GoalProposal).where(GoalProposal.id == uuid.UUID(prop3["id"])))
        assert p3_row is not None
        p3_row.expires_at = datetime.now(UTC) - timedelta(hours=1)
        db.commit()

    exp_res = c.post(
        f"/api/v1/goals/{goal_id}/proposals/{prop3['id']}/approve",
        headers=headers,
        json={"expected_proposal_version": 1},
    )
    assert exp_res.status_code == 409
    assert "expired" in exp_res.json()["detail"].lower()

    with sf() as db:
        p3_after = db.scalar(select(GoalProposal).where(GoalProposal.id == uuid.UUID(prop3["id"])))
        assert p3_after is not None
        assert p3_after.status == "EXPIRED"

    # Repeated approval after expiry returns consistent 409 expired message
    exp_res2 = c.post(
        f"/api/v1/goals/{goal_id}/proposals/{prop3['id']}/approve",
        headers=headers,
        json={"expected_proposal_version": 1},
    )
    assert exp_res2.status_code == 409
    assert "expired" in exp_res2.json()["detail"].lower()

    # Archive goal -> milestone status & evidence updates blocked (409)
    arch_res = c.patch(
        f"/api/v1/goals/{goal_id}", headers=headers, json={"status": "archived"}
    )
    assert arch_res.status_code == 200
    assert (
        c.patch(
            f"/api/v1/goals/{goal_id}/milestones/{m2_id}/status",
            headers=headers,
            json={"status": "in_progress", "expected_goal_version": 10},
        ).status_code
        == 409
    )
    assert (
        c.post(
            f"/api/v1/goals/{goal_id}/milestones/{m2_id}/evidence",
            headers=headers,
            json={"summary": "Archived goal evidence"},
        ).status_code
        == 409
    )

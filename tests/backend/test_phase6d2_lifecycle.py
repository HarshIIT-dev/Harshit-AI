"""Unit & API tests for Phase 6D.2 Planning Lifecycle, Review, Staleness, and Approval."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from app.core.security import hash_password
from app.db.models import (
    AuditEvent,
    ExecutionRecord,
    GoalMilestone,
    GoalMilestoneDependency,
    Task,
    User,
)
from app.services.planning_lifecycle import validate_plan_transition
from fastapi.testclient import TestClient
from sqlalchemy import func, select


def _bootstrap_and_login(client: TestClient, email: str = "owner6d2@example.com") -> str:
    r_boot = client.post(
        "/api/v1/auth/bootstrap",
        json={
            "email": email,
            "display_name": "Owner 6D2",
            "password": "StrongPassword!1234",
        },
    )
    assert r_boot.status_code in (200, 201), r_boot.text
    r_login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPassword!1234"},
    )
    assert r_login.status_code == 200, r_login.text
    return str(r_login.json()["csrf_token"])


def test_phase6d2_lifecycle_transition_matrix() -> None:
    """Verify allowed and forbidden planning lifecycle transitions."""
    validate_plan_transition("DRAFT", "READY_FOR_REVIEW")
    validate_plan_transition("READY_FOR_REVIEW", "APPROVED")
    validate_plan_transition("READY_FOR_REVIEW", "REJECTED")
    validate_plan_transition("READY_FOR_REVIEW", "STALE")
    validate_plan_transition("READY_FOR_REVIEW", "EXPIRED")
    validate_plan_transition("APPROVED", "SUPERSEDED")

    from app.services.planning_lifecycle import PlanningConflictError

    for bad_src, bad_tgt in (
        ("APPROVED", "READY_FOR_REVIEW"),
        ("REJECTED", "APPROVED"),
        ("STALE", "APPROVED"),
        ("EXPIRED", "APPROVED"),
        ("SUPERSEDED", "APPROVED"),
    ):
        with pytest.raises(PlanningConflictError):
            validate_plan_transition(bad_src, bad_tgt)  # type: ignore[arg-type]


def test_phase6d2_api_auth_csrf_generate_adjust_approve_supersede_and_stale(
    client: TestClient,
) -> None:
    """Verify full API lifecycle, CSRF, stale detection, supersession, and no execution."""
    app = client.app
    if True:
        # Unauthenticated rejected
        assert client.get("/api/v1/planning/proposals").status_code == 401
        csrf = _bootstrap_and_login(client)
        headers = {"X-CSRF-Token": csrf}

        # CSRF required on state-changing routes
        assert (
            client.patch(
                "/api/v1/planning/capacity",
                json={"weekday_capacity_hours": 8.0},
            ).status_code
            == 403
        )

        # Configure capacity
        r_cap = client.patch(
            "/api/v1/planning/capacity",
            headers=headers,
            json={"weekday_capacity_hours": 8.0, "buffer_ratio": 0.0},
        )
        assert r_cap.status_code == 200
        assert r_cap.json()["capacity_configured"] is True

        # Create goal, milestone dependency, and tasks
        r_g = client.post(
            "/api/v1/goals",
            headers=headers,
            json={"title": "Career Goal", "category": "career", "priority": "high"},
        )
        assert r_g.status_code == 201
        gid = r_g.json()["id"]

        db = app.state.session_factory()  # type: ignore[attr-defined]
        try:
            owner = db.scalar(select(User))
            assert owner is not None
            m1 = GoalMilestone(user_id=owner.id, goal_id=uuid.UUID(gid), title="Prereq")
            m2 = GoalMilestone(user_id=owner.id, goal_id=uuid.UUID(gid), title="Blocked MS")
            db.add_all([m1, m2])
            db.flush()
            db.add(
                GoalMilestoneDependency(
                    user_id=owner.id,
                    goal_id=uuid.UUID(gid),
                    milestone_id=m2.id,
                    depends_on_milestone_id=m1.id,
                )
            )
            t1 = Task(
                user_id=owner.id,
                goal_id=uuid.UUID(gid),
                title="Task A",
                priority="high",
                estimated_effort_hours=2.0,
            )
            t2 = Task(
                user_id=owner.id,
                goal_id=uuid.UUID(gid),
                title="Task B",
                priority="medium",
                estimated_effort_hours=2.0,
            )
            t_blk = Task(
                user_id=owner.id,
                goal_id=uuid.UUID(gid),
                milestone_id=m2.id,
                title="Blocked Task",
                priority="critical",
                estimated_effort_hours=1.0,
            )
            t_no_eff = Task(
                user_id=owner.id,
                goal_id=uuid.UUID(gid),
                title="No Effort Task",
                priority="high",
                estimated_effort_hours=None,
            )
            db.add_all([t1, t2, t_blk, t_no_eff])
            db.commit()
            t1_id, t_blk_title = t1.id, t_blk.title
        finally:
            db.close()

        today = date.today().isoformat()
        # Generate proposal v1
        r_gen = client.post(
            "/api/v1/planning/proposals",
            headers=headers,
            json={"horizon": "daily", "start_date": today},
        )
        assert r_gen.status_code == 201, r_gen.text
        prop1 = r_gen.json()
        assert prop1["status"] == "READY_FOR_REVIEW"
        assert prop1["is_stale"] is False

        # Unknown query param rejected
        assert client.get("/api/v1/planning/proposals?foo=bar").status_code == 422

        # Blocked item cannot be manually moved
        blk_item = next(i for i in prop1["items"] if i["task_title"] == t_blk_title)
        r_bad_adj = client.patch(
            f"/api/v1/planning/proposals/{prop1['id']}/adjust",
            headers=headers,
            json={
                "expected_version": prop1["plan_version"],
                "item_id": blk_item["id"],
                "action": "move_date",
                "target_date": today,
            },
        )
        assert r_bad_adj.status_code == 409

        # Exclude Task B cleanly
        b_item = next(i for i in prop1["items"] if i["task_title"] == "Task B")
        r_adj = client.patch(
            f"/api/v1/planning/proposals/{prop1['id']}/adjust",
            headers=headers,
            json={
                "expected_version": prop1["plan_version"],
                "item_id": b_item["id"],
                "action": "exclude",
                "reason": "Deferring",
            },
        )
        assert r_adj.status_code == 200
        prop1_v2 = r_adj.json()
        assert prop1_v2["plan_version"] == 2

        # Approve prop1 (idempotent on repeat; zero ExecutionRecord created)
        r_app = client.post(
            f"/api/v1/planning/proposals/{prop1['id']}/approve",
            headers=headers,
            json={"expected_version": 2, "note": "Looks good"},
        )
        assert r_app.status_code == 200
        assert r_app.json()["status"] == "APPROVED"

        r_app_idem = client.post(
            f"/api/v1/planning/proposals/{prop1['id']}/approve",
            headers=headers,
            json={"expected_version": 2},
        )
        assert r_app_idem.status_code == 200
        assert r_app_idem.json()["status"] == "APPROVED"

        # Approved proposal cannot be adjusted or rejected
        assert (
            client.post(
                f"/api/v1/planning/proposals/{prop1['id']}/reject",
                headers=headers,
                json={"expected_version": 2},
            ).status_code
            == 409
        )

        # Generate prop2 and approve -> supersedes prop1 without rewriting prop1 snapshot
        r_gen2 = client.post(
            "/api/v1/planning/proposals",
            headers=headers,
            json={"horizon": "daily", "start_date": today},
        )
        assert r_gen2.status_code == 201
        prop2 = r_gen2.json()
        r_app2 = client.post(
            f"/api/v1/planning/proposals/{prop2['id']}/approve",
            headers=headers,
            json={"expected_version": prop2["plan_version"]},
        )
        assert r_app2.status_code == 200
        assert r_app2.json()["supersedes_plan_id"] == prop1["id"]
        assert (
            client.get(f"/api/v1/planning/proposals/{prop1['id']}").json()["status"]
            == "SUPERSEDED"
        )

        # Generate prop3, mutate Task A effort -> prop3 becomes STALE and cannot be approved
        r_gen3 = client.post(
            "/api/v1/planning/proposals",
            headers=headers,
            json={"horizon": "daily", "start_date": today},
        )
        prop3 = r_gen3.json()
        db = app.state.session_factory()  # type: ignore[attr-defined]
        try:
            t_row = db.get(Task, t1_id)
            assert t_row is not None
            t_row.estimated_effort_hours = 4.0
            db.commit()
        finally:
            db.close()

        assert client.get(f"/api/v1/planning/proposals/{prop3['id']}").json()["is_stale"] is True
        r_stale_app = client.post(
            f"/api/v1/planning/proposals/{prop3['id']}/approve",
            headers=headers,
            json={"expected_version": prop3["plan_version"]},
        )
        assert r_stale_app.status_code == 409
        assert (
            client.get(f"/api/v1/planning/proposals/{prop3['id']}").json()["status"] == "STALE"
        )

        # Cross-user isolation & zero executions
        db = app.state.session_factory()  # type: ignore[attr-defined]
        try:
            assert db.scalar(select(func.count()).select_from(ExecutionRecord)) == 0
            # Verify no duplicate approved audit events for prop1
            app_audits = db.scalar(
                select(func.count())
                .select_from(AuditEvent)
                .where(
                    AuditEvent.entity_id == prop1["id"],
                    AuditEvent.event_type == "planning_plan.approved",
                )
            )
            assert app_audits == 1

            # Foreign user cannot read prop2
            other = User(
                email="foreign6d2@example.com",
                display_name="Foreign",
                password_hash=hash_password("Foreign!1234"),
                role="owner",
                status="active",
            )
            db.add(other)
            db.commit()
            from app.services.planning_lifecycle import PlanningNotFoundError
            from app.services.planning_service import get_planning_proposal

            with pytest.raises(PlanningNotFoundError):
                get_planning_proposal(db, user=other, proposal_id=uuid.UUID(prop2["id"]))
        finally:
            db.close()

        # Expired proposal cannot be approved and persists EXPIRED
        r_gen4 = client.post(
            "/api/v1/planning/proposals",
            headers=headers,
            json={"horizon": "daily", "start_date": today, "expires_in_hours": 1},
        )
        prop4 = r_gen4.json()
        db = app.state.session_factory()  # type: ignore[attr-defined]
        try:
            from app.db.models import PlanningPlan

            p4_row = db.get(PlanningPlan, uuid.UUID(prop4["id"]))
            assert p4_row is not None
            p4_row.expires_at = datetime.now(UTC) - timedelta(minutes=5)
            db.commit()
        finally:
            db.close()
        assert (
            client.post(
                f"/api/v1/planning/proposals/{prop4['id']}/approve",
                headers=headers,
                json={"expected_version": 1},
            ).status_code
            == 409
        )
        assert (
            client.get(f"/api/v1/planning/proposals/{prop4['id']}").json()["status"] == "EXPIRED"
        )

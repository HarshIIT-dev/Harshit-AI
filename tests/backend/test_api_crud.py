"""Automated tests for Goals, Projects, Tasks, Dashboard, and Activity endpoints."""

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient


def test_goal_project_task_crud_and_pagination(auth_client: tuple[TestClient, str]) -> None:
    """CRUD operations, links, pagination, validation, and task completion work end-to-end."""
    c, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}

    # Create 2 goals and verify pagination
    g1 = c.post(
        "/api/v1/goals",
        json={"title": "Goal 1", "category": "career", "progress": 20},
        headers=headers,
    )
    assert g1.status_code == 201
    goal_id = g1.json()["id"]

    g2 = c.post(
        "/api/v1/goals",
        json={"title": "Goal 2", "category": "learning", "progress": 10},
        headers=headers,
    )
    assert g2.status_code == 201

    invalid_goal = c.post(
        "/api/v1/goals",
        json={"title": "Bad", "progress": 200},
        headers=headers,
    )
    assert invalid_goal.status_code == 422

    page = c.get("/api/v1/goals?limit=1&offset=0")
    assert page.status_code == 200
    assert page.json()["total"] == 2
    assert len(page.json()["items"]) == 1

    # Create project linked to Goal 1
    p1 = c.post(
        "/api/v1/projects",
        json={"name": "PAIOS Core", "goal_id": goal_id, "priority": "high"},
        headers=headers,
    )
    assert p1.status_code == 201
    project_id = p1.json()["id"]

    # Create task linked to project & goal
    t1 = c.post(
        "/api/v1/tasks",
        json={
            "title": "Implement Phase 1",
            "project_id": project_id,
            "goal_id": goal_id,
            "priority": "high",
        },
        headers=headers,
    )
    assert t1.status_code == 201
    task_id = t1.json()["id"]
    assert t1.json()["completed_at"] is None

    # Complete task -> completed_at populated
    done = c.patch(
        f"/api/v1/tasks/{task_id}",
        json={"status": "completed"},
        headers=headers,
    )
    assert done.status_code == 200
    assert done.json()["status"] == "completed"
    assert done.json()["completed_at"] is not None

    # Delete task
    deleted = c.delete(f"/api/v1/tasks/{task_id}", headers=headers)
    assert deleted.status_code == 204
    assert c.get(f"/api/v1/tasks/{task_id}").status_code == 404


def test_dashboard_summary_and_activity_history(auth_client: tuple[TestClient, str]) -> None:
    """Dashboard summary aggregates live counts and activity logs record safe metadata."""
    c, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}

    now = datetime.now(UTC)
    overdue_due = (now - timedelta(days=2)).isoformat()
    upcoming_due = (now + timedelta(days=2)).isoformat()

    c.post("/api/v1/goals", json={"title": "Active Goal"}, headers=headers)
    c.post("/api/v1/projects", json={"name": "Active Project"}, headers=headers)
    c.post(
        "/api/v1/tasks",
        json={"title": "Overdue Task", "due_date": overdue_due},
        headers=headers,
    )
    c.post(
        "/api/v1/tasks",
        json={"title": "Upcoming Task", "due_date": upcoming_due},
        headers=headers,
    )
    c.post(
        "/api/v1/tasks",
        json={"title": "Done Task", "status": "completed"},
        headers=headers,
    )

    summary = c.get("/api/v1/dashboard/summary")
    assert summary.status_code == 200
    data = summary.json()
    assert data["active_goals_count"] == 1
    assert data["active_projects_count"] == 1
    assert data["pending_tasks_count"] == 2
    assert data["completed_tasks_count"] == 1
    assert data["overdue_tasks_count"] == 1
    assert len(data["overdue_tasks"]) == 1
    assert len(data["upcoming_deadlines"]) == 1

    activity = c.get("/api/v1/activity?entity_type=task")
    assert activity.status_code == 200
    assert activity.json()["total"] == 3
    assert "correct-horse-battery-staple" not in activity.text

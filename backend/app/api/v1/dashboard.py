"""Dashboard summary aggregation endpoint under /api/v1/dashboard."""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.db.models import AuditEvent, Goal, Project, Task, User
from app.db.session import get_db
from app.schemas.dashboard import AuditEventResponse, DashboardSummaryResponse
from app.schemas.projects import ProjectResponse
from app.schemas.tasks import TaskResponse
from app.services.goal_progress import build_goal_response

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("/summary", response_model=DashboardSummaryResponse, summary="Get dashboard summary")
def get_dashboard_summary(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> DashboardSummaryResponse:
    """Return real database-backed counts, upcoming items, and recent activity."""
    now = datetime.now(UTC)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_end = today_start + timedelta(days=1)
    upcoming_end = today_start + timedelta(days=7)

    active_goals_count = (
        db.scalar(
            select(func.count(Goal.id)).where(Goal.user_id == user.id, Goal.status == "active")
        )
        or 0
    )
    active_projects_count = (
        db.scalar(
            select(func.count(Project.id)).where(
                Project.user_id == user.id, Project.status == "active"
            )
        )
        or 0
    )
    pending_tasks_count = (
        db.scalar(
            select(func.count(Task.id)).where(
                Task.user_id == user.id, Task.status.in_(["pending", "in_progress"])
            )
        )
        or 0
    )
    completed_tasks_count = (
        db.scalar(
            select(func.count(Task.id)).where(Task.user_id == user.id, Task.status == "completed")
        )
        or 0
    )
    overdue_tasks_count = (
        db.scalar(
            select(func.count(Task.id)).where(
                Task.user_id == user.id,
                Task.status.in_(["pending", "in_progress"]),
                Task.due_date.is_not(None),
                Task.due_date < now,
            )
        )
        or 0
    )

    active_goals = db.scalars(
        select(Goal)
        .where(Goal.user_id == user.id, Goal.status == "active")
        .order_by(Goal.updated_at.desc())
        .limit(5)
    ).all()

    active_projects = db.scalars(
        select(Project)
        .where(Project.user_id == user.id, Project.status == "active")
        .order_by(Project.updated_at.desc())
        .limit(5)
    ).all()

    todays_tasks = db.scalars(
        select(Task)
        .where(
            Task.user_id == user.id,
            Task.status.in_(["pending", "in_progress"]),
            Task.due_date.is_not(None),
            Task.due_date >= today_start,
            Task.due_date < today_end,
        )
        .order_by(Task.due_date.asc())
        .limit(10)
    ).all()

    overdue_tasks = db.scalars(
        select(Task)
        .where(
            Task.user_id == user.id,
            Task.status.in_(["pending", "in_progress"]),
            Task.due_date.is_not(None),
            Task.due_date < now,
        )
        .order_by(Task.due_date.asc())
        .limit(10)
    ).all()

    upcoming_deadlines = db.scalars(
        select(Task)
        .where(
            Task.user_id == user.id,
            Task.status.in_(["pending", "in_progress"]),
            Task.due_date.is_not(None),
            Task.due_date >= now,
            Task.due_date <= upcoming_end,
        )
        .order_by(Task.due_date.asc())
        .limit(10)
    ).all()

    recent_activity = db.scalars(
        select(AuditEvent)
        .where(AuditEvent.actor_id == user.id)
        .order_by(AuditEvent.created_at.desc())
        .limit(10)
    ).all()

    return DashboardSummaryResponse(
        active_goals_count=active_goals_count,
        active_projects_count=active_projects_count,
        pending_tasks_count=pending_tasks_count,
        completed_tasks_count=completed_tasks_count,
        overdue_tasks_count=overdue_tasks_count,
        active_goals=[build_goal_response(db, user_id=user.id, goal=g) for g in active_goals],
        active_projects=[ProjectResponse.model_validate(p) for p in active_projects],
        todays_tasks=[TaskResponse.model_validate(t) for t in todays_tasks],
        overdue_tasks=[TaskResponse.model_validate(t) for t in overdue_tasks],
        upcoming_deadlines=[TaskResponse.model_validate(t) for t in upcoming_deadlines],
        recent_activity=[AuditEventResponse.model_validate(a) for a in recent_activity],
    )

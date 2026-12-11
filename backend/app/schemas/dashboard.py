"""Dashboard aggregation and activity/audit response schemas."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.schemas.goals import GoalResponse
from app.schemas.projects import ProjectResponse
from app.schemas.tasks import TaskResponse


class AuditEventResponse(BaseModel):
    """Serialized audit/activity event."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    actor_id: uuid.UUID | None
    event_type: str
    entity_type: str
    entity_id: str | None
    metadata_json: dict[str, Any]
    created_at: datetime


class DashboardSummaryResponse(BaseModel):
    """Live database-backed summary for the PAIOS main dashboard."""

    active_goals_count: int
    active_projects_count: int
    pending_tasks_count: int
    completed_tasks_count: int
    overdue_tasks_count: int
    active_goals: list[GoalResponse]
    active_projects: list[ProjectResponse]
    todays_tasks: list[TaskResponse]
    overdue_tasks: list[TaskResponse]
    upcoming_deadlines: list[TaskResponse]
    recent_activity: list[AuditEventResponse]

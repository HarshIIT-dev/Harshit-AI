"""Project request and response schemas."""

import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import Priority, ProjectStatus


class ProjectCreate(BaseModel):
    """Payload for creating a new project."""

    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=5000)
    status: ProjectStatus = "active"
    priority: Priority = "medium"
    goal_id: uuid.UUID | None = None
    start_date: date | None = None
    target_date: date | None = None


class ProjectUpdate(BaseModel):
    """Payload for partially updating an existing project."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    status: ProjectStatus | None = None
    priority: Priority | None = None
    goal_id: uuid.UUID | None = None
    start_date: date | None = None
    target_date: date | None = None


class ProjectResponse(BaseModel):
    """Serialized project record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    goal_id: uuid.UUID | None
    name: str
    description: str
    status: ProjectStatus
    priority: Priority
    start_date: date | None
    target_date: date | None
    created_at: datetime
    updated_at: datetime

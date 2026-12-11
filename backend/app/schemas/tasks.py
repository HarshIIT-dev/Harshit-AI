"""Task request and response schemas."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import Priority, TaskStatus


class TaskCreate(BaseModel):
    """Payload for creating a new task."""

    title: str = Field(min_length=1, max_length=240)
    description: str = Field(default="", max_length=5000)
    status: TaskStatus = "pending"
    priority: Priority = "medium"
    project_id: uuid.UUID | None = None
    goal_id: uuid.UUID | None = None
    due_date: datetime | None = None


class TaskUpdate(BaseModel):
    """Payload for partially updating an existing task."""

    title: str | None = Field(default=None, min_length=1, max_length=240)
    description: str | None = Field(default=None, max_length=5000)
    status: TaskStatus | None = None
    priority: Priority | None = None
    project_id: uuid.UUID | None = None
    goal_id: uuid.UUID | None = None
    due_date: datetime | None = None


class TaskResponse(BaseModel):
    """Serialized task record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    project_id: uuid.UUID | None
    goal_id: uuid.UUID | None
    title: str
    description: str
    status: TaskStatus
    priority: Priority
    due_date: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime

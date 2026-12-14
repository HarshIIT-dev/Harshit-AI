"""Goal request and response schemas."""

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import GoalStatus, Priority


class GoalCreate(BaseModel):
    """Payload for creating a new goal."""

    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=5000)
    category: str = Field(default="personal", min_length=1, max_length=64)
    status: GoalStatus = "active"
    priority: Priority = "medium"
    target_date: date | None = None
    progress: int = Field(default=0, ge=0, le=100)


class GoalUpdate(BaseModel):
    """Payload for partially updating an existing goal."""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    category: str | None = Field(default=None, min_length=1, max_length=64)
    status: GoalStatus | None = None
    priority: Priority | None = None
    target_date: date | None = None
    progress: int | None = Field(default=None, ge=0, le=100)
    expected_version: int | None = Field(default=None, ge=1)


class GoalResponse(BaseModel):
    """Serialized goal record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    title: str
    description: str
    category: str
    status: GoalStatus
    priority: Priority
    target_date: date | None
    progress: int
    measurable: bool = False
    progress_state: Literal["not_yet_measurable", "in_progress", "completed"] = (
        "not_yet_measurable"
    )
    completion_percentage: float | None = Field(default=None, ge=0.0, le=100.0)
    evidence_completeness: float | None = Field(default=None, ge=0.0, le=1.0)
    dependency_readiness: float | None = Field(default=None, ge=0.0, le=1.0)
    version: int = 1
    created_at: datetime
    updated_at: datetime

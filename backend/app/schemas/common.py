"""Shared pagination, enum literals, and base schema types."""

from typing import Literal

from pydantic import BaseModel

Priority = Literal["low", "medium", "high", "critical"]
GoalStatus = Literal["active", "paused", "completed", "archived"]
ProjectStatus = Literal["active", "paused", "completed", "archived"]
TaskStatus = Literal["pending", "in_progress", "completed", "cancelled"]


class PaginatedResponse[T](BaseModel):
    """Standard paginated list envelope."""

    items: list[T]
    total: int
    limit: int
    offset: int

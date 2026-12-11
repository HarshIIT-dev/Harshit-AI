"""Authentication and user identity/profile schemas."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AuthStatusResponse(BaseModel):
    """Public initialization status for login vs first-run setup routing."""

    initialized: bool
    bootstrap_enabled: bool


class BootstrapRequest(BaseModel):
    """First-run owner account creation request."""

    email: str = Field(min_length=3, max_length=320)
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=12, max_length=256)
    bootstrap_secret: str | None = Field(default=None, max_length=256)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if "@" not in cleaned or "." not in cleaned.split("@", 1)[-1]:
            raise ValueError("A valid email address is required.")
        return cleaned

    @field_validator("display_name")
    @classmethod
    def strip_display_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Display name cannot be empty.")
        return cleaned


class LoginRequest(BaseModel):
    """User login credentials."""

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class UserProfileResponse(BaseModel):
    """Authenticated user profile and explicit identity settings."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    display_name: str
    role: str
    status: str
    identity_principles: list[str]
    preferences: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class UserProfileUpdateRequest(BaseModel):
    """Update user display name, explicit identity principles, or preferences."""

    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    identity_principles: list[str] | None = None
    preferences: dict[str, Any] | None = None


class AuthResponse(BaseModel):
    """Authentication response carrying user profile and CSRF token."""

    user: UserProfileResponse
    csrf_token: str

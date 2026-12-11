"""Automated tests for environment configuration loading and validation."""

import pytest
from app.core.config import Settings
from pydantic import ValidationError


def test_settings_defaults_are_safe() -> None:
    """Default settings load cleanly for local development."""
    settings = Settings(_env_file=None)
    assert settings.app_env == "development"
    assert settings.backend_host == "127.0.0.1"
    assert settings.backend_port == 8000
    assert "http://localhost:5173" in settings.cors_origins


def test_settings_parses_comma_separated_cors_origins() -> None:
    """Comma-separated CORS origins are parsed into a list."""
    settings = Settings(
        _env_file=None,
        cors_origins="http://localhost:5173, http://127.0.0.1:5173",
    )
    assert settings.cors_origins == ["http://localhost:5173", "http://127.0.0.1:5173"]


def test_settings_rejects_non_postgres_database_url() -> None:
    """Non-PostgreSQL database URLs fail validation."""
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="sqlite:///./local.db")


def test_settings_rejects_wildcard_cors_in_production() -> None:
    """Wildcard CORS is forbidden in pilot and production environments."""
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_env="production", cors_origins=["*"])

    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_env="pilot", cors_origins=["*"])

"""Environment-based configuration loading and validation for PAIOS."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AppEnvironment = Literal["development", "test", "pilot", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
ModelProviderName = Literal["mock", "gemini"]


class Settings(BaseSettings):
    """Validated application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: AppEnvironment = "development"
    app_name: str = "PAIOS"
    app_version: str = "0.1.0"
    log_level: LogLevel = "INFO"

    backend_host: str = "127.0.0.1"
    backend_port: int = Field(default=8000, ge=1, le=65535)

    cors_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ]
    )

    database_url: SecretStr | None = None

    # Authentication & session security
    session_ttl_hours: int = Field(default=24, ge=1, le=720)
    session_cookie_name: str = "paios_session"
    csrf_cookie_name: str = "paios_csrf"
    cookie_secure: bool | None = None
    bootstrap_enabled: bool = False
    bootstrap_secret: SecretStr | None = None
    login_rate_limit_max_attempts: int = Field(default=5, ge=1, le=100)
    login_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)

    # Model provider configuration (Phase 4A)
    paios_model_provider: ModelProviderName = "mock"
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_timeout_seconds: float = Field(default=45.0, ge=1.0, le=300.0)
    gemini_max_retries: int = Field(default=2, ge=0, le=5)
    gemini_temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    gemini_max_output_tokens: int = Field(default=2048, ge=128, le=65536)

    @property
    def effective_cookie_secure(self) -> bool:
        """Use Secure cookies by default in pilot and production."""
        if self.cookie_secure is not None:
            return self.cookie_secure
        return self.app_env in ("pilot", "production")

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: object) -> object:
        """Allow comma-separated CORS origins in addition to JSON lists."""
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                return value
            return [origin.strip() for origin in stripped.split(",") if origin.strip()]
        return value

    @model_validator(mode="after")
    def validate_environment_security(self) -> "Settings":
        """Enforce stricter defaults outside local development."""
        if self.app_env in ("pilot", "production") and "*" in self.cors_origins:
            raise ValueError("Wildcard '*' CORS origin is not allowed in pilot or production.")
        if self.app_env == "production" and self.bootstrap_enabled:
            raise ValueError(
                "Web bootstrap cannot be enabled in production. Use 'python -m app.cli bootstrap'."
            )
        if (
            self.app_env == "pilot"
            and self.bootstrap_enabled
            and self.bootstrap_secret is None
        ):
            raise ValueError(
                "BOOTSTRAP_SECRET is required when BOOTSTRAP_ENABLED=true in pilot."
            )
        if self.database_url is not None:
            raw_db = self.database_url.get_secret_value().strip()
            allowed_prefixes = (
                ("postgresql://", "postgresql+", "sqlite://", "sqlite+")
                if self.app_env == "test"
                else ("postgresql://", "postgresql+")
            )
            if raw_db and not raw_db.startswith(allowed_prefixes):
                raise ValueError("DATABASE_URL must be a PostgreSQL connection URI.")
        if self.paios_model_provider == "gemini":
            key = (
                self.gemini_api_key.get_secret_value().strip()
                if self.gemini_api_key is not None
                else ""
            )
            if not key:
                raise ValueError(
                    "GEMINI_API_KEY must be configured when PAIOS_MODEL_PROVIDER=gemini."
                )
            if not self.gemini_model.strip():
                raise ValueError("GEMINI_MODEL must not be empty.")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()

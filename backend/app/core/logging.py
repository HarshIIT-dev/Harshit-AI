"""Structured JSON logging with correlation IDs and secret redaction."""

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

correlation_id_ctx: ContextVar[str | None] = ContextVar("correlation_id", default=None)

_SENSITIVE_KEY_FRAGMENTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "credential",
    "database_url",
    "dsn",
)

_URI_CREDENTIALS_PATTERN = re.compile(r"(://[^:\s/@]+:)([^@\s]+)(@)")
_BEARER_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)


def redact_string(value: str) -> str:
    """Redact credentials in URIs and bearer tokens from log strings."""
    redacted = _URI_CREDENTIALS_PATTERN.sub(r"\1***\3", value)
    return _BEARER_PATTERN.sub(r"\1***", redacted)


def redact_value(key: str, value: Any) -> Any:
    """Redact sensitive values based on field name or nested structure."""
    lowered = key.lower()
    if any(fragment in lowered for fragment in _SENSITIVE_KEY_FRAGMENTS):
        return "***REDACTED***"
    if isinstance(value, dict):
        return {str(k): redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(key, item) for item in value]
    if isinstance(value, str):
        return redact_string(value)
    return value


class JsonLogFormatter(logging.Formatter):
    """Format log records as single-line JSON with secret redaction."""

    _STANDARD_RECORD_ATTRS = frozenset(
        logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys()
    )

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_string(record.getMessage()),
        }

        correlation_id = correlation_id_ctx.get()
        if correlation_id is not None:
            payload["correlation_id"] = correlation_id

        for key, value in record.__dict__.items():
            if key not in self._STANDARD_RECORD_ATTRS and not key.startswith("_"):
                payload[key] = redact_value(key, value)

        if record.exc_info:
            payload["exception"] = redact_string(self.formatException(record.exc_info))

        return json.dumps(payload, default=str)


def configure_logging(log_level: str = "INFO") -> None:
    """Configure root and application loggers to emit structured JSON."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLogFormatter())

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(log_level.upper())

    for uvicorn_logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(uvicorn_logger_name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True

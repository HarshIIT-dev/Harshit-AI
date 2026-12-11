"""Automated tests for structured JSON logging and secret redaction."""

import json
import logging

from app.core.logging import JsonLogFormatter, correlation_id_ctx


def test_json_log_formatter_redacts_secrets_and_includes_correlation_id() -> None:
    """Sensitive fields, URI passwords, and bearer tokens are redacted from logs."""
    formatter = JsonLogFormatter()
    token = correlation_id_ctx.set("corr-123")
    try:
        record = logging.LogRecord(
            name="paios.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg=(
                "Connecting to postgresql+psycopg://paios:topsecret@localhost:5432/paios "
                "with Bearer abc.def"
            ),
            args=(),
            exc_info=None,
        )
        record.api_key = "sk-live-12345"
        record.nested = {"password": "my-password", "safe": "ok"}

        rendered = json.loads(formatter.format(record))
    finally:
        correlation_id_ctx.reset(token)

    assert rendered["correlation_id"] == "corr-123"
    assert "topsecret" not in rendered["message"]
    assert "abc.def" not in rendered["message"]
    assert rendered["api_key"] == "***REDACTED***"
    assert rendered["nested"]["password"] == "***REDACTED***"
    assert rendered["nested"]["safe"] == "ok"

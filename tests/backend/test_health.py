"""Automated tests for PAIOS health endpoints and CORS security defaults."""

from app.core.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient


def test_health_endpoint_returns_non_sensitive_metadata() -> None:
    """Health endpoint returns ok status without leaking secrets or DB URLs."""
    settings = Settings(
        app_env="test",
        app_name="PAIOS",
        app_version="0.1.0",
        database_url="postgresql+psycopg://user:supersecret@localhost:5432/paios",
    )
    app = create_app(settings)
    client = TestClient(app)

    response = client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload == {
        "status": "ok",
        "service": "PAIOS",
        "version": "0.1.0",
        "environment": "test",
    }
    assert "supersecret" not in response.text
    assert "database_url" not in payload
    assert "X-Correlation-ID" in response.headers


def test_versioned_health_endpoint_matches_root_health() -> None:
    """Versioned /api/v1/health endpoint returns the same liveness payload."""
    app = create_app(Settings(app_env="test"))
    client = TestClient(app)

    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_cors_allows_configured_origin_and_blocks_unknown_origin() -> None:
    """CORS headers are emitted only for configured development origins."""
    settings = Settings(
        app_env="test",
        cors_origins=["http://localhost:5173"],
    )
    app = create_app(settings)
    client = TestClient(app)

    allowed = client.get("/health", headers={"Origin": "http://localhost:5173"})
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:5173"

    disallowed = client.get("/health", headers={"Origin": "https://evil.example.com"})
    assert "access-control-allow-origin" not in disallowed.headers

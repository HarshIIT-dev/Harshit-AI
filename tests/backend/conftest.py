"""Shared pytest fixtures using an isolated temporary database per test."""

from collections.abc import Generator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.core.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient


def run_alembic_upgrade(db_url: str) -> None:
    """Run Alembic migrations against an isolated test database URL."""
    backend_dir = Path(__file__).resolve().parents[2] / "backend"
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")


@pytest.fixture()
def test_db_url(tmp_path: Path) -> str:
    """Create a fresh migrated SQLite test database for a single test."""
    db_path = tmp_path / "paios_test.db"
    db_url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    run_alembic_upgrade(db_url)
    return db_url


@pytest.fixture()
def test_settings(test_db_url: str) -> Settings:
    """Return isolated test Settings."""
    return Settings(
        _env_file=None,
        app_env="test",
        database_url=test_db_url,
        bootstrap_enabled=True,
        login_rate_limit_max_attempts=3,
        login_rate_limit_window_seconds=60,
    )


@pytest.fixture()
def client(test_settings: Settings) -> Generator[TestClient, None, None]:
    """Yield a FastAPI TestClient wired to an isolated test database."""
    app = create_app(test_settings)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def auth_client(client: TestClient) -> tuple[TestClient, str]:
    """Bootstrap an owner account and return (client, csrf_token)."""
    resp = client.post(
        "/api/v1/auth/bootstrap",
        json={
            "email": "owner@example.com",
            "display_name": "PAIOS Owner",
            "password": "correct-horse-battery-staple",
        },
    )
    assert resp.status_code == 201
    csrf_token = resp.json()["csrf_token"]
    return client, csrf_token

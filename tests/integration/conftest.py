"""PostgreSQL 16 integration test fixtures targeting dedicated paios_test database only."""

import os
from collections.abc import Generator
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import pytest
from alembic import command
from alembic.config import Config
from app.core.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text


def _resolve_postgres_test_url() -> str:
    """Resolve dedicated paios_test PostgreSQL URL without touching dev database."""
    explicit = os.environ.get("PAIOS_TEST_DATABASE_URL", "").strip()
    if explicit:
        raw_url = explicit
    else:
        env_file = Path(__file__).resolve().parents[2] / ".env"
        if not env_file.exists():
            pytest.skip("PAIOS_TEST_DATABASE_URL not set and .env not found.")
        raw_url = ""
        for line in env_file.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("DATABASE_URL="):
                raw_url = stripped.split("=", 1)[1].strip().strip('"').strip("'")
                break
        if not raw_url:
            pytest.skip("DATABASE_URL not found in .env for deriving paios_test URL.")

    parsed = urlparse(raw_url)
    if not parsed.scheme.startswith("postgresql"):
        pytest.fail(f"PostgreSQL integration tests require postgresql URI, got {parsed.scheme}")

    db_name = parsed.path.lstrip("/")
    if db_name == "paios":
        parsed = parsed._replace(path="/paios_test")
        db_name = "paios_test"

    if db_name != "paios_test":
        pytest.fail(
            f"Safety guard: integration tests may only run against 'paios_test', not '{db_name}'."
        )

    return urlunparse(parsed)


def run_pg_alembic(db_url: str, target: str = "head", downgrade: bool = False) -> None:
    """Run Alembic upgrade or downgrade against paios_test."""
    backend_dir = Path(__file__).resolve().parents[2] / "backend"
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    if downgrade:
        command.downgrade(alembic_cfg, target)
    else:
        command.upgrade(alembic_cfg, target)


@pytest.fixture(scope="session")
def pg_test_url() -> str:
    """Verify PostgreSQL 16 connectivity and migrate paios_test to head once per session."""
    url = _resolve_postgres_test_url()
    engine = create_engine(url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        pytest.fail(f"PostgreSQL 16 test database unreachable: {type(exc).__name__}")
    finally:
        engine.dispose()

    run_pg_alembic(url, "head")
    return url


@pytest.fixture()
def pg_clean_db(pg_test_url: str) -> Generator[str, None, None]:
    """Truncate all application tables in paios_test before each test."""
    engine = create_engine(pg_test_url, pool_pre_ping=True)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "TRUNCATE TABLE "
                    "approval_requests, verification_records, execution_records, "
                    "plan_steps, plans, agent_runs, workflow_events, workflows, "
                    "audit_events, tasks, projects, goals, user_sessions, users "
                    "RESTART IDENTITY CASCADE"
                )
            )
    finally:
        engine.dispose()
    yield pg_test_url


@pytest.fixture()
def pg_settings(pg_clean_db: str) -> Settings:
    """Return Settings wired to clean paios_test PostgreSQL database."""
    return Settings(
        _env_file=None,
        app_env="development",
        database_url=pg_clean_db,
        bootstrap_enabled=True,
        login_rate_limit_max_attempts=5,
        login_rate_limit_window_seconds=60,
    )


@pytest.fixture()
def pg_client(pg_settings: Settings) -> Generator[TestClient, None, None]:
    """Yield a FastAPI TestClient connected to PostgreSQL 16."""
    app = create_app(pg_settings)
    with TestClient(app) as client:
        yield client

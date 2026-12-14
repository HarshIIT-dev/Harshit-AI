"""Shared fixtures for Phase 5F memory evaluation, QA, and performance tests."""

from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path
from urllib.parse import urlparse

import pytest
from alembic import command
from alembic.config import Config
from app.core.security import hash_password
from app.db.models import User
from app.db.session import create_db_engine, create_session_factory
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
DATASETS_DIR = Path(__file__).resolve().parent / "datasets"
SCRATCH_REPORT_DIR = Path(
    r"C:\Users\harid\.gemini\antigravity\brain\b8697c57-8b51-4caa-ad23-d3ecbc61cb6d\scratch"
)


def run_alembic_upgrade(db_url: str) -> None:
    """Run Alembic migrations to head against the specified database URL."""
    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")


def resolve_postgres_test_url() -> str:
    """Resolve and validate the dedicated paios_test PostgreSQL URL."""
    explicit = os.environ.get("PAIOS_TEST_DATABASE_URL", "").strip()
    if explicit:
        url = explicit
    else:
        env_path = REPO_ROOT / ".env"
        base_url = ""
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if stripped.startswith("DATABASE_URL="):
                    base_url = stripped.split("=", 1)[1].strip().strip('"').strip("'")
                    break
        if not base_url or not base_url.startswith("postgresql"):
            pytest.skip(
                "PostgreSQL test URL not configured "
                "(set PAIOS_TEST_DATABASE_URL or .env DATABASE_URL)."
            )
        parsed = urlparse(base_url)
        url = parsed._replace(path="/paios_test").geturl()

    parsed_final = urlparse(url)
    db_name = parsed_final.path.lstrip("/")
    if db_name != "paios_test":
        raise RuntimeError(
            "Safety guard: Phase 5F evaluation tests may ONLY run against "
            f"'paios_test', got '{db_name}'."
        )
    return url


@pytest.fixture()
def eval_sqlite_db_url(tmp_path: Path) -> str:
    """Create an isolated migrated SQLite database for evaluation tests."""
    db_path = tmp_path / "phase5f_eval.db"
    db_url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    run_alembic_upgrade(db_url)
    return db_url


@pytest.fixture()
def eval_sqlite_engine(eval_sqlite_db_url: str) -> Generator[Engine, None, None]:
    """Yield a SQLAlchemy Engine bound to the isolated SQLite DB."""
    engine = create_db_engine(eval_sqlite_db_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def eval_sqlite_session(eval_sqlite_engine: Engine) -> Generator[Session, None, None]:
    """Yield a SQLAlchemy Session bound to the isolated SQLite DB."""
    factory = create_session_factory(eval_sqlite_engine)
    db = factory()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="session")
def eval_pg_url() -> str:
    """Resolve paios_test PostgreSQL URL and ensure migrations are at head."""
    url = resolve_postgres_test_url()
    engine = create_db_engine(url)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        engine.dispose()
        pytest.skip(f"PostgreSQL paios_test unavailable: {type(exc).__name__}")
    engine.dispose()
    run_alembic_upgrade(url)
    return url


@pytest.fixture()
def eval_pg_engine(eval_pg_url: str) -> Generator[Engine, None, None]:
    """Clean all application tables in paios_test and yield a PostgreSQL Engine."""
    engine = create_db_engine(eval_pg_url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE "
                "memory_feedback, memory_access_logs, memory_relationships, "
                "memory_revisions, memory_items, project_decisions, project_contexts, "
                "goal_milestones, identity_profiles, "
                "approval_requests, verification_records, execution_records, "
                "plan_steps, plans, agent_runs, workflow_events, workflows, "
                "audit_events, tasks, projects, goals, user_sessions, users "
                "RESTART IDENTITY CASCADE"
            )
        )
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def eval_pg_session(eval_pg_engine: Engine) -> Generator[Session, None, None]:
    """Yield a SQLAlchemy Session bound to paios_test."""
    factory = create_session_factory(eval_pg_engine)
    db = factory()
    try:
        yield db
    finally:
        db.close()


def create_eval_user(db: Session, *, email: str, display_name: str) -> User:
    """Create and persist an evaluation user."""
    user = User(
        email=email,
        display_name=display_name,
        password_hash=hash_password("EvalPhase5F!Pass123"),
    )
    db.add(user)
    db.flush()
    return user

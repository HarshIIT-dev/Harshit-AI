# PAIOS Working Memory

> Purpose: Compact engineering context so future sessions do not need to re-read the entire repository. Keep updated after each phase or structural change.

## Current Phase
- **Phase 0 (Engineering Foundation):** Complete.
- **Phase 1 (Core Application & Persistent Data Layer):** Complete.
- **Phase 1.1 (Independent Security Audit & Hardening):** Complete.
- **Phase 2 (Intelligence & Orchestration Engine):** Complete.
- **Phase 2.1 (Orchestration Security & Reliability Audit):** Complete.
- **Phase 3A (Human Approval & Controlled Execution):** Complete & verified (2026-12-10). See `docs/PHASE_3A_APPROVAL_AND_EXECUTION.md`.
- **Next:** Phase 3B / Phase 4 — Workspace-scoped local worker & real tool adapters (after human review).

## Approved Architecture Summary (from `docs/`)
- **Style:** Modular monolith control plane + separate worker processes (`ADR-001`).
- **Stack:** Python 3.12 + FastAPI + SQLAlchemy 2.x + Alembic + PostgreSQL (`ADR-003`); React 19 + strict TypeScript + Vite.
- **Security Invariants (`docs/ANTIGRAVITY_RULES.md`, `docs/SECURITY_POLICY.md`):**
  - Argon2id password hashing, SHA-256 hashed server-side sessions (`user_sessions`), `HttpOnly` + `SameSite=Lax` cookies, `X-CSRF-Token` on mutations, login rate limiting, redacted audit events.
  - Deterministic policy engine outside the LLM (`ADR-002`) — to be built in Phase 3.
  - No hardcoded secrets; never commit `.env`.

## Implemented Structure (Phase 0 + Phase 1)
- Root: `.gitignore`, `.env.example`, `README.md`, `memory.md`
- Backend (`backend/`):
  - `pyproject.toml`, `alembic.ini`, `alembic/env.py`, `alembic/versions/0001_initial_phase1_schema.py`
  - `app/core/config.py`, `app/core/logging.py`, `app/core/security.py`
  - `app/db/base.py`, `app/db/models.py` (`User`, `UserSession`, `Goal`, `Project`, `Task`, `AuditEvent`), `app/db/session.py`
  - `app/services/audit.py`
  - `app/schemas/` (`common.py`, `auth.py`, `goals.py`, `projects.py`, `tasks.py`, `dashboard.py`)
  - `app/api/health.py`, `app/api/v1/` (`auth.py`, `goals.py`, `projects.py`, `tasks.py`, `dashboard.py`, `activity.py`)
  - `app/cli.py` (`python -m app.cli bootstrap`), `app/main.py`
  - Skeleton packages for Phase 2+: `app/domain/`, `app/orchestration/`, `app/workers/`, `app/memory/`
- Frontend (`frontend/`):
  - `src/api/types.ts`, `src/api/client.ts`
  - `src/components/Layout.tsx`, `src/components/ConfirmDialog.tsx`
  - `src/pages/` (`BootstrapPage.tsx`, `LoginPage.tsx`, `DashboardPage.tsx`, `GoalsPage.tsx`, `ProjectsPage.tsx`, `TasksPage.tsx`, `ActivityPage.tsx`, `SettingsPage.tsx`)
  - `src/App.tsx`, `src/index.css` (dark/light themes), `src/test/` (`setup.ts`, `App.test.tsx`)
- Infrastructure: `infrastructure/docker-compose.yml` (PostgreSQL 16 dev service)
- Tests (`tests/backend/`): `conftest.py`, `test_health.py`, `test_config.py`, `test_logging.py`, `test_migrations_and_db.py`, `test_auth.py`, `test_api_crud.py`

## Verified Commands
- Backend tests: `cd backend; .\.venv\Scripts\python.exe -m pytest -v` (**51 passed**)
- Backend lint: `cd backend; .\.venv\Scripts\ruff.exe check app ../tests/backend` (**passed**)
- Backend types: `cd backend; .\.venv\Scripts\mypy.exe app` (**43 source files, 0 errors**)
- Frontend: `cd frontend; npm run typecheck; npm test; npm run build` (**typecheck 0 errors, 5/5 Vitest passed, Vite build succeeded**)

## Known Limitations & Environment Notes
- Live **PostgreSQL 16** (`postgres:16-alpine` via `infrastructure/docker-compose.yml` on `127.0.0.1:15432`) verified with `alembic upgrade head` (`0004_phase3a_approval_ledger (head)`) and all 15 tables present.
- Automated `pytest` suite (`51 passed`) runs against isolated temporary SQLite databases (`PRAGMA foreign_keys=ON`) per test so it never touches dev PostgreSQL data.
- Live LLM provider, local worker, and external integrations are not implemented yet (mock provider/tools only).

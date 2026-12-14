# PAIOS Working Memory

> Purpose: Compact engineering context so future sessions do not need to re-read the entire repository. Keep updated after each phase or structural change.

## Current Phase
- **Phase 0 (Engineering Foundation):** Complete.
- **Phase 1 (Core Application & Persistent Data Layer):** Complete.
- **Phase 1.1 (Independent Security Audit & Hardening):** Complete.
- **Phase 2 (Intelligence & Orchestration Engine):** Complete.
- **Phase 2.1 (Orchestration Security & Reliability Audit):** Complete.
- **Phase 3A (Human Approval & Controlled Execution):** Complete.
- **Phase 3B (PostgreSQL Integration & Concurrency Validation):** Complete.
- **Phase 4A (Google Gemini API Integration & Safe Agent Reasoning):** Complete & verified with mocked `google-genai` transport (2026-12-11). See `docs/PHASE_4A_GEMINI_INTEGRATION.md`.
- **Next:** Human review & optional live Gemini smoke test (`PAIOS_RUN_LIVE_GEMINI_TESTS=1`), then Phase 4B / local worker.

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
- Backend unit & eval tests: `cd backend; .\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend -v` (**67 passed, 1 skipped**)
- PostgreSQL 16 integration tests: `cd backend; .\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration -v -m postgres` (**13 passed** on `paios_test`)
- Backend lint: `cd backend; .\.venv\Scripts\ruff.exe check app ../tests` (**passed**)
- Backend types: `cd backend; .\.venv\Scripts\mypy.exe app` (**48 source files, 0 errors**)
- Frontend: `cd frontend; npm run typecheck; npm test; npm run build` (**typecheck 0 errors, 5/5 Vitest passed, Vite build succeeded**)

## Known Limitations & Environment Notes
- Live **PostgreSQL 16** (`postgres:16-alpine` via `infrastructure/docker-compose.yml` on `127.0.0.1:15432`) verified with `alembic upgrade head` (`0004_phase3a_approval_ledger (head)`) and all 15 tables present.
- Automated `pytest` suite (`51 passed`) runs against isolated temporary SQLite databases (`PRAGMA foreign_keys=ON`) per test so it never touches dev PostgreSQL data.
- Live LLM provider: Phase 4A integrated `GeminiProvider` (`google-genai==1.75.0`, GA `models.generate_content`, default `gemini-3.5-flash-lite`), live-validated for connectivity, all 5 agent schemas, and a controlled `A0`/`A1` E2E workflow. Local worker and external integrations are not implemented yet.
- Phase 5A (Design-Only): Identity & persistent memory architecture designed in `docs/PHASE_5A_MEMORY_ARCHITECTURE.md`, `docs/MEMORY_DATA_MODEL.md`, `docs/MEMORY_SECURITY_AND_PRIVACY.md`, `docs/MEMORY_RETRIEVAL_DESIGN.md`, `docs/MEMORY_API_DESIGN.md`, and `docs/PHASE_5_ROADMAP.md` (`ADR-009`, `ADR-010`).
- Phase 5E (Memory Management APIs & UI): Implemented `/api/v1/memories` (`summary`, `search`, `list`, `detail`, `PATCH`, `confirm`, `archive`, `restore`, `DELETE`) and read-only `/api/v1/identity`, plus `MemoryPage.tsx` with pending confirmations, category tabs, FTS search, revisioned edits, and `ConfirmDialog` for permanent deletion. 82/82 unit/API tests + 22/22 PG 16 tests + 7/7 Vitest passing.
- Phase 5F (Memory Evaluation, QA & Reliability Hardening): Added `tests/evaluation/memory/` benchmark suite (16 curation/admission cases, 54 retrieval scenarios across SQLite & PG 16, context-injection/Verifier isolation, PG 16 concurrency/immutability, and 1k/5k/10k scale benchmarks), strengthened `CREDENTIAL_ASSIGNMENT` sensitivity regex for `aws_secret`/`*_secret=`, and documented measured results in `docs/PHASE_5F_MEMORY_EVALUATION_AND_HARDENING.md`. 11/11 deterministic eval tests (1 opt-in live Gemini skipped), 83/83 backend unit tests (2 skipped), 22/22 PG 16 integration tests, Ruff, Mypy (65 files), and Vitest (8/8) + Vite build passing.
- Phase 6A (Personal Intelligence Foundation & Hybrid Context): Implemented 4-layer read-only `PersonalContextCoordinator` (`backend/app/services/personal_context.py`, `schemas/personal_context.py`), `GET /api/v1/personal-context`, and `PersonalContextPage.tsx` reusing existing Phase 1–5 models with zero migrations (ADR-011). Remediated audit findings D-01..D-05 (`unclassified` domain, post-trim metadata/UTF-8 byte-budget convergence, frontend `AbortController` + debounce, PG 16 planner resilience). Accepted after final review.
- Phase 6B (Goal Intelligence Engine): Added migration `0009_phase6b_goal_intelligence` (`goals.version`, `goal_milestones` criteria/evidence/weight, `goal_milestone_dependencies`, `goal_proposals`), `goal_intelligence.py`, `goal_progress.py`, `/api/v1/goals/{goal_id}/...` intelligence endpoints, and `GoalsPage.tsx` panel. Verified with 27/27 PG 16 tests, 92/92 backend tests (2 skipped), 11/11 eval tests (1 skipped), Ruff, Mypy (71 files), and 14/14 Vitest + Vite build.

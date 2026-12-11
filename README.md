# Personal AI OS (PAIOS) — Version 1.0

A hybrid local-and-cloud personal operating system that coordinates specialized AI agents to research, plan, execute authorized routine work, verify outcomes, and learn from feedback.

**Status:** Phase 1 — Core Application & Persistent Data Layer complete (PostgreSQL schema/migrations, single-user Argon2id auth, Goals/Projects/Tasks CRUD, Dashboard summary, Audit trail, and React/TS dashboard). Agents, orchestration, and tool execution begin in Phase 2+.  
**Version:** 0.1.0  
**Date:** 2026-12-10

## Project overview

PAIOS converts personal goals into traceable, policy-governed workflows across personal life, career, learning, and projects. It reduces repetitive supervision while keeping human authority over consequential decisions.

## Architecture summary

- **Control plane (`backend/`):** Modular monolith built with Python 3.12, FastAPI, SQLAlchemy 2.x, Alembic, and Argon2id session authentication (`ADR-001`).
- **Dashboard (`frontend/`):** React 19 + strict TypeScript + Vite web application with dark/light themes and 8 views (First-Run Setup, Login, Dashboard, Goals, Projects, Tasks, Activity History, Settings & Profile).
- **Database (`infrastructure/`):** PostgreSQL 16 as the primary system of record (`ADR-003`), managed via Alembic migrations.
- **Security (`docs/SECURITY_POLICY.md`):** Argon2id password hashing, SHA-256 hashed server-side sessions in `user_sessions`, `HttpOnly` + `SameSite=Lax` cookies, `X-CSRF-Token` validation on mutations, login rate limiting, and redacted audit logging.

## Prerequisites

- **Python:** 3.12+
- **Node.js:** 20+ (with `npm`)
- **PostgreSQL:** 16+ (via Docker Desktop `infrastructure/docker-compose.yml` or native Windows PostgreSQL installation)

## Installation & Database Setup

### 1. Backend setup

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

### 2. Frontend setup

```powershell
cd frontend
npm install
```

### 3. Environment setup

Copy `.env.example` to `.env` at the repository root and set a strong local `DATABASE_URL` password:

```powershell
Copy-Item .env.example .env
```

Never commit `.env` or real credentials to version control.

### 4. Start PostgreSQL and run Alembic migrations

Using Docker Compose:

```powershell
docker compose -f infrastructure/docker-compose.yml up -d
```

Or using native Windows PostgreSQL: create database `paios` and user `paios`, set `DATABASE_URL=postgresql+psycopg://paios:<password>@localhost:5432/paios` in `.env`, then run migrations:

```powershell
cd backend
.\.venv\Scripts\python.exe -m alembic upgrade head
```

## First-Run Account Bootstrap

PAIOS uses a single-user owner model with **no public registration**. Create the initial owner account either:

1. **Via controlled local CLI** (recommended for production/headless):
   ```powershell
   cd backend
   .\.venv\Scripts\python.exe -m app.cli bootstrap --email you@example.com --display-name "Your Name"
   ```
2. **Via First-Run Setup UI:** Start the backend and frontend and open `http://127.0.0.1:5173`. When `users` has 0 rows and `BOOTSTRAP_ENABLED=true`, the First-Run Setup page creates the owner account once and rejects any subsequent bootstrap attempts (`409 Conflict`).

## How to run the application

### Backend

```powershell
cd backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

### Frontend

```powershell
cd frontend
npm run dev
```

Open `http://127.0.0.1:5173`.

## How to run tests and checks

### Backend (pytest, ruff, mypy)

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest -v
.\.venv\Scripts\ruff.exe check app ../tests/backend
.\.venv\Scripts\mypy.exe app
```

### Frontend (TypeScript, Vitest, Vite build)

```powershell
cd frontend
npm run typecheck
npm test
npm run build
```

## Current implementation status

See [docs/IMPLEMENTATION_STATUS.md](docs/IMPLEMENTATION_STATUS.md) for completed Phase 1 deliverables, verification results, known limitations, and next steps.

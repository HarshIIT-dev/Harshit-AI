# PAIOS Phase 1.1 — Independent Engineering Audit and Hardening Report

**Audit Date:** 2026-12-10  
**Scope:** Phase 1 authentication, bootstrap, authorization/data isolation, audit integrity, login rate limiting, PostgreSQL compatibility, and frontend API security.

---

## 1. Findings and Severity

| ID | Severity | Finding | Status |
| --- | --- | --- | --- |
| **AUD-01** | **High** | **Web bootstrap enabled by default (`bootstrap_enabled: bool = True`):** If deployed to `pilot` or `production` without overriding `BOOTSTRAP_ENABLED=false`, an unauthenticated remote user could initialize the owner account before the administrator. | **Fixed** |
| **AUD-02** | **High** | **Silent rollback of `auth.login_failed` audit events:** `get_db()` rolls back on any raised exception (`HTTPException(401)`), so `record_audit_event(..., event_type="auth.login_failed")` inside `login()` was rolled back and never persisted. | **Fixed** |
| **AUD-03** | **Medium-High** | **In-memory login rate limiter:** Failed login counters were lost on backend restart and not shared across multiple worker processes. | **Fixed** |
| **AUD-04** | **Medium** | **Frontend 401 session expiration handling:** Expired/revoked sessions during active navigation showed an inline error banner instead of clearing CSRF state and transitioning to the Login view. | **Fixed** |
| **AUD-05** | **Medium** | **Missing session rotation on re-login:** Logging in while holding an existing `paios_session` cookie issued a new session without revoking the previously presented session. | **Fixed** |
| **AUD-06** | **Low** | **Bootstrap race condition:** Concurrent `POST /api/v1/auth/bootstrap` requests could hit a DB uniqueness error instead of cleanly returning `409 Conflict`. | **Fixed** |

---

## 2. Evidence, Affected Files, and Fixes Implemented

### AUD-01: Bootstrap Default & Production Guard
- **Files:** `backend/app/core/config.py`, `.env.example`
- **Fix:**
  - Changed `Settings.bootstrap_enabled` default to `False`.
  - Added environment validation in `Settings.validate_environment_security`:
    - `app_env == "production"` with `bootstrap_enabled=True` raises `ValidationError` (production must use local CLI `python -m app.cli bootstrap`).
    - `app_env == "pilot"` with `bootstrap_enabled=True` requires `BOOTSTRAP_SECRET`.
  - Enabled `BOOTSTRAP_ENABLED=true` explicitly in `.env.example` for local development only.

### AUD-02 & AUD-03: Persistent Audit of Failed Logins & Database-Backed Rate Limiter
- **Files:** `backend/app/core/security.py`, `backend/app/api/v1/auth.py`
- **Fix:**
  - Replaced in-memory `LoginRateLimiter` with `DatabaseLoginRateLimiter`, which queries `audit_events` (`event_type == "auth.login_failed"`, `entity_type == "login_attempt"`, `entity_id == client_ip`) within the sliding window since the most recent successful `auth.login` for that IP.
  - Committed `auth.login_failed` explicitly (`db.commit()`) before raising `HTTPException(401)` so failed login attempts are durably recorded and rate limiting survives process restarts and multi-worker deployments without introducing Redis.

### AUD-04: Frontend Session Expiration Handling
- **Files:** `frontend/src/api/client.ts`, `frontend/src/App.tsx`
- **Fix:** Added `setUnauthorizedHandler()` in `client.ts` so any `401` response on a protected endpoint clears `inMemoryCsrfToken` and transitions `App.tsx` back to `LoginPage`.

### AUD-05 & AUD-06: Session Rotation & Bootstrap Race Handling
- **Files:** `backend/app/core/security.py`, `backend/app/api/v1/auth.py`
- **Fix:**
  - Added `revoke_session_cookie_if_present()` during `login()` to revoke any prior active session referenced by the incoming cookie.
  - Wrapped `db.flush()` in `bootstrap_owner()` to catch `IntegrityError` and return `409 Conflict`.

---

## 3. Verification of Existing Controls

- **Password hashing:** Argon2id via `argon2-cffi` (`PasswordHasher()`).
- **Session & CSRF tokens:** Generated with `secrets.token_urlsafe(32)`, stored in `user_sessions` only as SHA-256 hex digests (`session_token_hash`, `csrf_token_hash`).
- **Cookie flags:** `paios_session` is `HttpOnly`, `SameSite=Lax`, `Secure=True` by default in `pilot`/`production`.
- **CSRF enforcement:** `SessionCookieAuthBackend` requires `X-CSRF-Token` matching `session.csrf_token_hash` via `hmac.compare_digest` on all non-safe HTTP methods (`POST`, `PATCH`, `PUT`, `DELETE`).
- **Authorization & data isolation:** Every `GET`, `PATCH`, `DELETE` on `/goals`, `/projects`, and `/tasks` filters by `user_id == user.id`, and `_verify_links` / `_verify_goal_ownership` reject cross-user `goal_id`/`project_id` associations with `404`.
- **Audit metadata safety:** `record_audit_event` runs values through `redact_value()`, and no passwords, session tokens, CSRF tokens, or API keys are recorded.

---

## 4. Tests Added

- **`tests/backend/test_security_audit.py`:**
  - `test_bootstrap_disabled_by_default_and_forbidden_in_production`
  - `test_bootstrap_endpoint_blocks_when_disabled`
  - `test_cross_user_data_isolation_and_link_checks` (cross-user `GET`/`PATCH`/`DELETE` and foreign-key linking on goals, projects, tasks)
  - `test_db_backed_rate_limiter_persists_across_app_restart` (verifies `auth.login_failed` persistence and `429` enforcement across app restart)
  - `test_login_rotates_existing_session_and_revokes_previous`
- **`frontend/src/test/App.test.tsx`:**
  - Added test verifying `401` on a protected API call transitions the authenticated UI to `LoginPage`.

---

## 5. PostgreSQL Verification Status

- **Static inspection:** `backend/app/db/models.py` and `backend/alembic/versions/0001_initial_phase1_schema.py` use PostgreSQL-compatible `Uuid(as_uuid=True)`, `DateTime(timezone=True)`, `JSON().with_variant(JSONB(), "postgresql")`, explicit `CheckConstraint`s, `ForeignKeyConstraint`s, and composite indexes.
- **Live PostgreSQL status:** **NOT verified against a live PostgreSQL instance.** Docker Desktop daemon (`//./pipe/docker_engine`) is not running and no native Windows PostgreSQL server is installed in this environment. All automated DB/migration tests ran against isolated temporary SQLite databases (`PRAGMA foreign_keys=ON`).

### Native Windows PostgreSQL Setup Alternative
1. Install PostgreSQL 16 for Windows (with `pgAdmin` / `psql`).
2. Create role `paios` and database `paios`.
3. Set `DATABASE_URL=postgresql+psycopg://paios:<password>@localhost:5432/paios` in `.env`.
4. Run `.\.venv\Scripts\python.exe -m alembic upgrade head` from `backend/`.

---

## 6. Remaining Risks & Production Readiness Assessment

- **Production Readiness:** **Not production-ready** until:
  1. Alembic migrations and the full test suite are executed against a live **PostgreSQL 16** instance.
  2. TLS termination (HTTPS) is configured in front of FastAPI (`APP_ENV=production`, `cookie_secure=True`).
  3. Reverse-proxy `X-Forwarded-For` handling is explicitly configured if running behind a proxy (currently rate limiting keys on `request.client.host`).
  4. Rate-limit cleanup/retention policy is defined for `audit_events` over long-running deployments.

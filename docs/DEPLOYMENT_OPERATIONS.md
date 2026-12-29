# Deployment and Operations

## 1. Environments
- `dev`: local development with mock model/tools.
- `test`: automated unit tests (isolated SQLite) and PostgreSQL 16 integration/concurrency tests against dedicated `paios_test` database (`pytest -c pyproject.toml ../tests/integration -v -m postgres`).
- `pilot`: single-user controlled deployment, low-risk capabilities only.
- `prod`: only after release gates and recovery drills pass.

## 2. Local development
Recommended components:
- Python virtual environment for backend and local worker.
- Node.js toolchain for frontend.
- PostgreSQL via Docker Compose or native installation.
- Optional Redis only when queue requirements justify it.
- `.env` for non-secret local configuration; secrets in OS credential storage or secret manager.
Do not assume WSL is installed or operational. Native Windows execution should be supported for the local worker.

## 3. Cloud deployment
Use private networking where available, TLS, managed database, encrypted object storage, managed secrets, restricted service accounts, outbound egress controls and centralized monitoring. Exact cloud provider is deferred.

## 4. Configuration
Separate configuration from code:
- model provider and model identifier
- API endpoint and timeouts
- database URL
- queue settings
- local workspace allowlist
- tool enablement and scopes
- workflow budgets
- retention settings
- feature flags

Never commit `.env`, credentials, tokens, private keys or production data.

## 5. Observability
Structured logs include correlation ID, workflow ID, agent role, tool name, duration, status and redacted error class. Do not log raw secrets, full private documents or unnecessary prompt contents. Metrics include queue depth, workflow outcomes, model latency/cost, tool failures and approval wait time.

## 6. Backup, export, and recovery
- Automated encrypted database backups:
  - PostgreSQL logical backup (`pg_dump --format=custom --no-owner --file=paios.dump`) and verified restore (`pg_restore --clean --if-exists --dbname=paios_restore paios.dump`).
- Owner-scoped, secret-free JSON export:
  - API: `GET /api/v1/system/export` (authenticated owner, audited as `system.data_exported`).
  - CLI: `python -m app.cli export --email owner@example.com --output backups/paios-export.json` (in `backend/`).
- Documented retention and deletion policy.
- Restore drill before production and periodically thereafter.
- Verify audit-log integrity and artifact checksums.

## 7. Operational controls
- Global pause switch.
- Disable individual agent/tool.
- Revoke local worker.
- Revoke connector credentials.
- Cancel workflow.
- Reduce budgets and concurrency.
- Roll back application and database migrations where supported.

## 8. Incident severity
SEV-1: unauthorized external action, credential compromise, sensitive data exposure. Disable affected capability immediately.
SEV-2: repeated workflow corruption, data loss, broad service outage.
SEV-3: isolated task failure or degraded integration.
Every incident receives a postmortem and regression test.

# Phase 6E.2 — Persistent report jobs

Planning and execution reports can be queued for a separate local worker.
The API captures the source snapshot when a job is created. Later source
changes do not alter that job's report.

## Run locally

From `backend`, apply the migration and start the worker in a separate terminal.

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m app.workers.report_worker
```

The worker uses the configured `DATABASE_URL`. `--once` processes at most one
job and exits. `--poll-interval 2` controls the idle polling interval in seconds.
Stop the worker with Ctrl+C.

## Dashboard and API

Use **Queue report** on a planning proposal or execution batch. The dashboard
polls the job and offers **Download ready report** when it completes. Jobs
remain queued while the worker is stopped.

- `POST /api/v1/report-jobs` accepts `kind` and `source_id`.
- `GET /api/v1/report-jobs` lists owner-scoped report jobs (with optional `kind`, `status`, `source_id`, and `limit` filters).
- `GET /api/v1/report-jobs/{job_id}` returns the job state and completed report.

The on-demand report endpoints remain available. The **Report job history**
panel on the Planning page lists queued, completed, and failed jobs, polls
while jobs are queued, and offers **Download report** once completed.

## Processing

The worker renders each captured snapshot in a database transaction. If the
process stops before commit, the job remains queued for a later attempt.
PostgreSQL workers skip jobs already locked by another worker.

## Verification

Focused tests cover job processing, rollback, invalid snapshots, API snapshots,
dashboard polling, migration round trips, and a separate worker process against
the dedicated PostgreSQL test database.

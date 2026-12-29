# PAIOS project handoff

## Purpose

PAIOS is a personal AI operating system for managing goals, projects, tasks,
personal context, memory, planning, and user-directed workflows. It uses a
Python/FastAPI modular monolith, SQLAlchemy and Alembic, PostgreSQL 16, and a
React/TypeScript/Vite dashboard. The model provider defaults to mock and can
use Gemini when configured.

## Milestones

| Phase | Delivered |
| --- | --- |
| 0–1 | Application foundation, database, owner account, dashboard and core records |
| 2–3 | Agent orchestration, workflow lifecycle, approvals, execution and PostgreSQL integration |
| 4A | Gemini provider and structured agent responses |
| 5A–F | Identity and persistent memory design, persistence, curation, retrieval, management UI and evaluation |
| 6A | Personal context coordination |
| 6B | Goal intelligence, milestones, progress and proposals |
| 6C | Domain intelligence across personal domains |
| 6D.1 | Deterministic planning and scheduling |
| 6D.2 | Planning proposal lifecycle, review, approval and freshness handling |
| 6D.3 Stage 1 | Execution database foundation and subsequent test corrections |
| 6D.3 Stage 2 | Execution preparation, bounded execution, recovery and reconciliation services, through Stage 2.3 |
| 6D.3 Stage 3 | Execution history and controls, uncertain-outcome resolution, and milestone evidence reconciliation integrated |
| 6E.1 | Deterministic planning report generator, local CLI, API and dashboard download |
| 6E.2 | Persistent report jobs, local worker process and dashboard polling |

The earlier conversations describe repeated reviews and corrections before
acceptance of milestones. Phase 6D.3 Stage 2.3 is documented as complete in
its remediation report. No independent acceptance of Stage 3 is recorded.

## Current code map

- `backend/app/api/v1/` contains HTTP routes.
- `backend/app/db/models.py` and `backend/alembic/versions/` define persistence.
- `backend/app/orchestration/` contains workflow and agent coordination.
- `backend/app/services/` contains memory, context, goal, domain and planning logic.
- `backend/app/services/planning_execution_*.py` contains execution services.
- `frontend/src/pages/` contains the dashboard views.
- `frontend/src/api/` contains typed HTTP clients and contracts.
- `tests/backend/`, `tests/integration/`, and `tests/evaluation/` cover backend,
  PostgreSQL and evaluation scenarios. Frontend tests live in `frontend/src/test/`.

## Current integration state

The migration head is `0018_report_jobs`.
Phase 6E.1 adds planning reports. The generator runs in process via the API or
locally via stdin/stdout. Execution batch reports are also available through
the API and Planning history download. Phase 6E.2 adds a separately run local
worker using the shared database queue. See `docs/PHASE_6E_2_REPORT_JOBS.md`.
Stage 3 includes history and controls for preparation, bounded execution,
cancellation, retries, approval decisions, uncertain-outcome resolution and
verified-evidence reconciliation. The design's preview endpoint and broader
end-to-end validation remain outstanding.

Focused verification passed 18 backend tests, 9 PostgreSQL execution integration
tests, Ruff, Mypy, TypeScript, 25 frontend tests and the Vite build. Earlier
reported results are in the
phase reports and are not fresh verification of the current tree.

## References

Start with `README.md`, `memory.md`, `docs/IMPLEMENTATION_STATUS.md`, and the
`docs/PHASE_6D_3_*` reports. Some older status summaries describe earlier
stages. Compare them with current code and the latest implementation reports.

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
| 6D.3 Stage 3 | Initial read-only execution history API and Planning page panel |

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

The migration head observed in the repository is `0017_phase6d3_execution`.
The Stage 3 history slice adds list/detail GET endpoints and displays recent
batches for approved proposals. It does not start execution. Preparation,
run controls, cancellation, retries, resolution and reconciliation UI/API
integration remain outstanding.

Focused verification for the history slice passed 15 backend tests, Ruff,
Mypy, TypeScript, 22 frontend tests and the Vite build. PostgreSQL integration
tests were not rerun for this slice. Earlier reported results are in the
phase reports and are not fresh verification of the current tree.

## References

Start with `README.md`, `memory.md`, `docs/IMPLEMENTATION_STATUS.md`, and the
`docs/PHASE_6D_3_*` reports. Some older status summaries describe earlier
stages. Compare them with current code and the latest implementation reports.

# PAIOS — Phase 6D.2: Planning Lifecycle, Review & Approval

**Date:** 2026-12-15  
**Migration Head:** `0014_phase6d2_lifecycle`  
**Status:** Implemented & Verified (awaiting independent audit and explicit human acceptance before Phase 6D.3)  
**Scope:** Persistent planning proposals, explicit lifecycle state machine, bounded review adjustments, freshness/staleness detection, historical immutability, `/api/v1/planning/*` APIs, and `PlanningPage.tsx`. Strictly **no** Phase 6D.3 AI advisory, task execution, background scheduling, or external integrations.

---

## 1. Architecture & Reused Components

- **Reused Phase 6D.1 Core:** `build_planning_context()` (`planning_context.py`), `schedule_plan()` (`planning_scheduler.py`), `SCORING_MODEL_VERSION` (`planning_scoring.py`), and `PlanningCapacitySettings`/`PlanningPlan`/`PlanningPlanItem` (`models.py`).
- **Reused Platform Infrastructure:** `get_current_user` (`core/security.py`), CSRF validation, `record_audit_event()` (`services/audit.py`), and isolated post-rollback persistence (`persist_terminal_planning_state()`).
- **Separation from Phase 3A:** Planning approvals authorize **only** the `APPROVED` `PlanningPlan` snapshot (`execution_authorized=False` in audit metadata). `ApprovalRequest` remains strictly for Phase 3A/6E controlled tool execution.

---

## 2. Lifecycle Transition Matrix ([planning_lifecycle.py](file:///d:/Harshit%20AI/backend/app/services/planning_lifecycle.py))

| Current State | Allowed Target States | Notes |
| :--- | :--- | :--- |
| `DRAFT` | `READY_FOR_REVIEW`, `SUPERSEDED`, `EXPIRED`, `STALE` | Persisted before review |
| `READY_FOR_REVIEW` | `APPROVED`, `REJECTED`, `SUPERSEDED`, `EXPIRED`, `STALE` | Idempotent `approve`/`reject` on matching `expected_version` |
| `APPROVED` | `SUPERSEDED` | Only when a newer revision is approved; all snapshot fields immutable |
| `REJECTED`, `SUPERSEDED`, `EXPIRED`, `STALE` | *(none — terminal)* | Fail closed on any mutation or reopening attempt |

---

## 3. Persistence, Staleness & Concurrency Strategy

- **Migration `0014_phase6d2_lifecycle` ([0014_phase6d2_lifecycle.py](file:///d:/Harshit%20AI/backend/alembic/versions/0014_phase6d2_lifecycle.py)):**
  - Added `scoring_model_version`, `capacity_snapshot_json`, `metadata_json`, `stale_reason`, `decision_by_user_id`, `stale_at`, `superseded_at`, and `'STALE'` status check on `planning_plans`; added `task_title` on `planning_plan_items` so historical plans remain readable even if tasks are later renamed or deleted.
- **Staleness & Concurrency (`planning_service.py`):**
  - `approve_planning_proposal()` acquires `SELECT ... FOR UPDATE` on `planning_plans`, verifies `expected_version`, then recomputes `build_planning_context()` against live `Task`, `Goal`, `GoalMilestone`, `Project`, and `PlanningCapacitySettings` rows to compare `source_state_hash` and `SCORING_MODEL_VERSION`.
  - If expired or stale, raises `PlanningTerminalTransitionError`, the route rolls back, and `persist_terminal_planning_state()` records `EXPIRED` or `STALE` in an isolated transaction (`session_factory`) + audit event, returning `409 Conflict`.
- **PostgreSQL Historical Immutability:**
  - `trg_planning_plans_immutable` (`BEFORE UPDATE ON planning_plans`) permits **only** `APPROVED -> SUPERSEDED` with all snapshot/hash/decision fields unchanged, rejecting all other updates on `APPROVED` and terminal states (`23514`).
  - `trg_planning_plan_items_immutable` (`BEFORE INSERT OR UPDATE OR DELETE ON planning_plan_items`) + `trg_planning_plans_cascade_delete_ctx` blocks direct item mutations/deletes on `APPROVED`/terminal plans while preserving `ON DELETE CASCADE` when the parent plan is deleted.

---

## 4. APIs & Frontend (`api/v1/planning.py`, `PlanningPage.tsx`)

- **Endpoints (`/api/v1/planning/*`):**
  - `GET /capacity`, `PATCH /capacity`
  - `POST /proposals`, `GET /proposals`, `GET /proposals/{proposal_id}`
  - `POST /proposals/{proposal_id}/refresh`
  - `PATCH /proposals/{proposal_id}/adjust` (`exclude` or `move_date` with `expected_version`, blocked/missing-effort/day-off/capacity checks, and provenance in `metadata_json["adjustments"]`)
  - `POST /proposals/{proposal_id}/approve`, `POST /proposals/{proposal_id}/reject`
- **Frontend ([PlanningPage.tsx](file:///d:/Harshit%20AI/frontend/src/pages/PlanningPage.tsx)):**
  - Added **Planning** navigation tab (`Layout.tsx`, `App.tsx`) with capacity configuration, proposal generation, proposal list, stale/missing-info banners, bucketed schedule with explanations, bounded `Exclude` review action, read-only historical view for `APPROVED` plans, and `ConfirmDialog` explicitly stating plan-only approval (no task execution).

---

## 5. Verification Results

| Check | Command | Result | Exit Code |
| :--- | :--- | :--- | :---: |
| Ruff lint | `.\.venv\Scripts\ruff.exe check app ../tests/backend ../tests/integration ../tests/evaluation` | `All checks passed!` | `0` |
| Mypy typecheck | `.\.venv\Scripts\mypy.exe app ../tests/evaluation` | `Success: no issues found in 83 source files` | `0` |
| Phase 6D unit/API tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend/test_phase6d1_planning.py ../tests/backend/test_phase6d1_1_remediation.py ../tests/backend/test_phase6d2_lifecycle.py -v` | `12 passed, 2 warnings in 3.94s` | `0` |
| PG 16 Phase 6D.2 tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration/test_pg_phase6d2_lifecycle.py -v` | `3 passed, 4 warnings in 26.59s` | `0` |
| Full PG 16 integration | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration -q` | `45 passed in 5m31s` | `0` |
| Full backend suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend -q` | `109 passed, 2 skipped` (opt-in live Gemini) in `2m17s` | `0` |
| Memory eval suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/evaluation/memory -q` | `11 passed, 1 skipped` (opt-in live Gemini) in `57s` | `0` |
| Frontend checks | `npm run typecheck; npm test -- --run; npm run build` | `tsc` clean; `6 files / 20 passed` (`4.23s`); `vite build` `dist/assets/index-cM_TMU1c.js` (`1.24s`) | `0` |

---

## 6. Post-Audit Hardening Updates (Phases 6D.2.1 – 6D.2.3)

- **Phase 6D.2.1 (`0015_phase6d2_1_remediation`):** Added `planning_input_fences` + `AFTER` triggers on all 7 planning-input tables, `uq_planning_plans_one_approved_per_scope` (`NULLS NOT DISTINCT`), and unspoofable historical immutability triggers (`trg_planning_plans_immutable`, `trg_planning_plan_items_immutable`). See [PHASE_6D_2_1_REMEDIATION.md](PHASE_6D_2_1_REMEDIATION.md) and [PHASE_6D_2_1_INDEPENDENT_AUDIT.md](PHASE_6D_2_1_INDEPENDENT_AUDIT.md).
- **Phase 6D.2.2 (`0016_phase6d2_2_id_immutability`):** Added `NEW.id = OLD.id` to `enforce_planning_plan_immutability()` during `APPROVED -> SUPERSEDED` (`6D21-OBS-01`). See [PHASE_6D_2_2_REMEDIATION.md](PHASE_6D_2_2_REMEDIATION.md).
- **Phase 6D.2.3 (`planning_service.py`):** Added an explicit `db.flush()` after marking prior `APPROVED` plans `SUPERSEDED` (only when `priors` is non-empty) and before staging the replacement plan `APPROVED`, preventing SQLAlchemy PK-ordered UOW flushes from violating `uq_planning_plans_one_approved_per_scope` when `replacement.id < prior.id`. Verified with 53/53 PG16 integration tests (`test_pg_phase6d2_3_remediation.py`). See [PHASE_6D_2_3_REMEDIATION.md](PHASE_6D_2_3_REMEDIATION.md).

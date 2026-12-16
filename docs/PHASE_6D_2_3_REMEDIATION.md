# PAIOS — Phase 6D.2.3: Deterministic Approval Supersession Ordering

**Date:** 2026-12-16  
**Migration Head:** `0016_phase6d2_2_id_immutability` (no schema change required)  
**Scope:** Deterministic Unit of Work flush ordering during `APPROVED -> SUPERSEDED` replacement inside `approve_planning_proposal()` ([planning_service.py](file:///d:/Harshit%20AI/backend/app/services/planning_service.py#L662-L699)).

---

## 1. Root Cause Analysis

In `approve_planning_proposal()`:
1. Prior `APPROVED` plan(s) matching the same `(user_id, horizon, start_date, end_date, scope_domain, scope_goal_id)` scope were marked `status = "SUPERSEDED"`.
2. In the same SQLAlchemy session, before any `db.flush()`, the replacement `plan` was marked `status = "APPROVED"`.
3. SQLAlchemy's Unit of Work sorts `UPDATE` statements on the same table (`planning_plans`) by primary key (`id`).
4. Whenever `replacement.id < prior.id`, SQLAlchemy flushed `UPDATE planning_plans SET status = 'APPROVED'` for the replacement **before** flushing `UPDATE planning_plans SET status = 'SUPERSEDED'` for the prior plan.
5. PostgreSQL immediately evaluated the partial unique index `uq_planning_plans_one_approved_per_scope` (`WHERE status = 'APPROVED'`) and raised `UniqueViolation` (`IntegrityError`), causing `approve_planning_proposal()` to fail with `PlanningConflictError("Concurrent approval scope conflict.")`.

---

## 2. Implemented Correction

In `approve_planning_proposal()` ([planning_service.py](file:///d:/Harshit%20AI/backend/app/services/planning_service.py#L675-L693)):
1. Preserved the established lock order (`_lock_input_fence()` -> `_lock_plan()` -> `prior_stmt.with_for_update()`) and all freshness/version/transition validations.
2. Materialized `priors = list(db.scalars(prior_stmt).all())`, validated `APPROVED -> SUPERSEDED` for each, updated `prior.status = "SUPERSEDED"` and `prior.superseded_at = now`, linked `plan.supersedes_plan_id = prior.id`, and recorded `planning_plan.superseded` audit events.
3. Added a conditional `db.flush()` (`if priors: db.flush()`) **inside the same database transaction** (no commit) before setting `plan.status = "APPROVED"`. When `priors` is empty, no extra flush is executed.
4. Set `plan.status = "APPROVED"` and flushed the replacement transition inside the existing `try ... except IntegrityError` block, followed by `planning_plan.approved` audit logging and atomic `db.commit()` by the route/caller. If any step fails, the entire transaction rolls back, preserving the prior `APPROVED` plan.

---

## 3. PostgreSQL 16 Regression Tests

Added [test_pg_phase6d2_3_remediation.py](file:///d:/Harshit%20AI/tests/integration/test_pg_phase6d2_3_remediation.py) covering:
- `test_pg_phase6d23_supersession_succeeds_for_both_pk_orderings[True]` (`replacement.id < prior.id`) and `[False]` (`replacement.id > prior.id`): verifies `prior` becomes `SUPERSEDED`, `replacement` becomes `APPROVED` with `supersedes_plan_id == prior.id`, exactly one `APPROVED` plan remains in scope, idempotent re-approval preserves `APPROVED`, and `DELETE` immutability triggers (`SQLSTATE 23514`) remain enforced on both rows.
- `test_pg_phase6d23_failed_replacement_rolls_back_and_concurrent_replacements`: verifies that a failure after supersession flush rolls back **both** transitions (preserving `prior` as `APPROVED` and `replacement` as `READY_FOR_REVIEW`), and that concurrent replacement attempts (`threading.Barrier(2)`) leave exactly one `APPROVED` plan and `prior` as `SUPERSEDED`.

---

## 4. Verification Results

All checks ran against the final code:

| Check | Command | Result | Exit Code |
| --- | --- | --- | :---: |
| Phase 6D.2.3 PG16 | `backend\.venv\Scripts\python.exe -m pytest -c backend/pyproject.toml tests/integration/test_pg_phase6d2_3_remediation.py -v` | **3 passed** (`22.34s`) | `0` |
| Full PG16 Integration (incl. 6D.2, 6D.2.1, 6D.2.2, 6D.2.3) | `backend\.venv\Scripts\python.exe -m pytest -c backend/pyproject.toml tests/integration -v` | **53 passed** (`377.93s`) | `0` |
| Full Backend Unit/API | `backend\.venv\Scripts\python.exe -m pytest -c backend/pyproject.toml tests/backend -v` | **109 passed, 2 skipped** (`111.52s`; 2 optional live Gemini tests skipped without `PAIOS_RUN_LIVE_GEMINI_TESTS=1`) | `0` |
| Memory Evaluation Suite | `backend\.venv\Scripts\python.exe -m pytest -c backend/pyproject.toml tests/evaluation/memory -v` | **11 passed, 1 skipped** (`51.82s`; 1 optional live Gemini curation test skipped) | `0` |
| Ruff (`backend/app` + 6D.2.3 tests) | `backend\.venv\Scripts\ruff.exe check --config backend/pyproject.toml backend/app tests/integration/test_pg_phase6d2_3_remediation.py` | **Passed** (`All checks passed!`) | `0` |
| Mypy (`backend/app`) | `backend\.venv\Scripts\mypy.exe --config-file backend/pyproject.toml backend/app` | **Passed** (`Success: no issues found in 75 source files`) | `0` |
| Frontend (`typecheck`, `test`, `build`) | `npm run typecheck; npm test; npm run build` | **Passed** (`tsc` clean; 6 files / 20 tests passed in `4.41s`; `vite build` `1.24s`) | `0` |

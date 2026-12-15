# PAIOS Phase 6D.2.1 — Planning Concurrency and Historical Integrity Remediation

**Date:** 2026-12-15  
**Scope:** Remediation of `6D2-M01`, `6D2-M02`, `6D2-L01`, and `6D2-L02` from [PHASE_6D_2_INDEPENDENT_AUDIT.md](PHASE_6D_2_INDEPENDENT_AUDIT.md)  
**Migration Head Before:** `0014_phase6d2_lifecycle` -> **After:** `0015_phase6d2_1_remediation`  
**Status:** Implemented & Verified (awaiting independent Phase 6D.2.1 audit and explicit human acceptance before Phase 6D.3)

---

## 1. Remediations Implemented

### `6D2-M01` — Per-Owner `planning_input_fences` Serialization
- **Root Cause:** Under PostgreSQL `READ COMMITTED`, `approve_planning_proposal()` locked `planning_plans` (`FOR UPDATE`) and read source tables without `FOR SHARE`, allowing concurrent source mutations to commit before `approve` committed.
- **Remediation ([0015_phase6d2_1_remediation.py](file:///d:/Harshit%20AI/backend/alembic/versions/0015_phase6d2_1_remediation.py), [planning_service.py](file:///d:/Harshit%20AI/backend/app/services/planning_service.py)):**
  - Added `planning_input_fences` (`user_id` PK/FK, `input_version`, `updated_at`) and `AFTER INSERT OR UPDATE OR DELETE` trigger `bump_planning_input_fence()` across all **7** planning-input tables: `tasks`, `task_goal_links`, `goal_milestone_dependencies`, `goals`, `goal_milestones`, `projects`, `planning_capacity_settings`.
  - `approve_planning_proposal()`, `refresh_planning_proposal_freshness()`, and `adjust_planning_proposal()` acquire `_lock_input_fence()` (`SELECT ... FROM planning_input_fences WHERE user_id = :uid FOR UPDATE`) **before** `_lock_plan()` and `_check_freshness()`, establishing a strict deadlock-free lock order (`planning_input_fences -> planning_plans`) and blocking concurrent source mutations until approval commits or rolls back.

### `6D2-M02` — Concurrent Approval/Supersession & Partial Unique Index
- **Remediation:**
  1. `_lock_input_fence()` serializes concurrent approvals for the same owner without blocking different owners.
  2. Added PostgreSQL 16 partial unique index `uq_planning_plans_one_approved_per_scope` on `(user_id, horizon, start_date, end_date, scope_domain, scope_goal_id) NULLS NOT DISTINCT WHERE status = 'APPROVED'`, ensuring at most one `APPROVED` plan per scope/window even with `NULL` `scope_domain`/`scope_goal_id`.

### `6D2-L01` — Unspoofable Historical Deletion Protection
- **Remediation:** Removed the `paios.deleting_plan_id` GUC and `mark_planning_plan_deleting()` entirely. Updated `enforce_planning_plan_immutability()` (`BEFORE UPDATE OR DELETE ON planning_plans`) and `enforce_planning_plan_items_immutability()` (`BEFORE INSERT OR UPDATE OR DELETE ON planning_plan_items`) to unconditionally reject `DELETE` on `APPROVED`, `REJECTED`, `SUPERSEDED`, `EXPIRED`, and `STALE` plans/items (`SQLSTATE 23514`).

### `6D2-L02` — Complete `APPROVED -> SUPERSEDED` Column Allowlist
- **Remediation:** Expanded `enforce_planning_plan_immutability()` to verify all 25 non-supersession columns (including `metadata_json`, `ai_advisory_json`, `supersedes_plan_id`, `expires_at`, `rejection_reason`, `stale_reason`, `rejected_at`, `stale_at`, `created_at`) remain unchanged during `APPROVED -> SUPERSEDED`.

---

## 2. Verification Results

| Check | Command | Result | Exit Code |
| :--- | :--- | :--- | :---: |
| Ruff lint | `.\.venv\Scripts\ruff.exe check app ../tests/backend ../tests/integration ../tests/evaluation` | `All checks passed!` | `0` |
| Mypy typecheck | `.\.venv\Scripts\mypy.exe app ../tests/evaluation` | `Success: no issues found in 83 source files` | `0` |
| Phase 6D unit/API tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend/test_phase6d1_planning.py ../tests/backend/test_phase6d1_1_remediation.py ../tests/backend/test_phase6d2_lifecycle.py -v` | `12 passed, 2 warnings in 3.93s` | `0` |
| PG 16 Phase 6D.2 + 6D.2.1 tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration/test_pg_phase6d2_lifecycle.py ../tests/integration/test_pg_phase6d2_1_remediation.py -v` | `6 passed, 6 warnings in 51.28s` | `0` |
| Full PG 16 integration | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration -q` | `48 passed in 5m52s` | `0` |
| Full backend suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend -q` | `109 passed, 2 skipped` (opt-in live Gemini) in `1m57s` | `0` |
| Memory eval suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/evaluation/memory -q` | `11 passed, 1 skipped` (opt-in live Gemini) in `56s` | `0` |
| Frontend checks | `npm run typecheck; npm test -- --run; npm run build` | `tsc` clean; `6 files / 20 passed` (`4.09s`); `vite build` `dist/assets/index-cM_TMU1c.js` (`1.25s`) | `0` |

**Known Limitations:** SQLite unit-test mode relies on `planning_service.py` for locking/immutability rather than PostgreSQL triggers; blocking `DELETE` on historical `planning_plans` means an owner account with `APPROVED` plans cannot be cascade-deleted via raw `DELETE FROM users` without first clearing/truncating historical plans.

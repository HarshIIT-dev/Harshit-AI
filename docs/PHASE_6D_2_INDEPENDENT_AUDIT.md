# PAIOS Phase 6D.2 — Independent Security, Lifecycle, Concurrency & Migration Audit

**Audit Date:** 2026-12-15  
**Scope:** Audit-only independent verification of Phase 6D.2 (Planning Lifecycle, Review & Approval)  
**Verdict:** **PASS WITH CONDITIONS** *(0 Critical, 0 High, 2 Medium [`6D2-M01`, `6D2-M02`], 3 Low [`6D2-L01`–`6D2-L03`])*  
**Acceptance Recommendation:** **Do not accept Phase 6D.2 yet** — remediate `6D2-M01` (stale-source check-then-approve TOCTOU race) and `6D2-M02` (concurrent supersession phantom race / partial unique index) before formal acceptance or starting Phase 6D.3.

---

## 1. Executive Summary

Phase 6D.2 cleanly implements owner-scoped planning proposals, explicit lifecycle transitions (`DRAFT`, `READY_FOR_REVIEW`, `APPROVED`, `REJECTED`, `SUPERSEDED`, `EXPIRED`, `STALE`), strict execution separation (`execution_authorized=False`, `0` `ExecutionRecord`s), reversible migration `0014_phase6d2_lifecycle`, and PostgreSQL immutability triggers blocking ORM/bulk/raw SQL updates on `APPROVED` and terminal proposals.

However, independent PostgreSQL 16 concurrency and trigger analysis identified **two Medium concurrency/integrity gaps (`6D2-M01`, `6D2-M02`)** under `READ COMMITTED` and **three Low hardening observations (`6D2-L01`–`6D2-L03`)**.

---

## 2. Findings

### Medium

#### `6D2-M01` — Check-Then-Approve Stale-Source TOCTOU Race Under `READ COMMITTED`
- **Location:** [planning_service.py](file:///d:/Harshit%20AI/backend/app/services/planning_service.py#L465-L530) (`approve_planning_proposal()`, `_check_freshness()`)
- **Reproduction Scenario (`audit_6d2_probe.py`):**
  1. Tx A calls `approve_planning_proposal()` -> locks `planning_plans` (`FOR UPDATE`), calls `_check_freshness()` -> `build_planning_context()` reads `Task.estimated_effort_hours = 2.0` (`source_state_hash` matches).
  2. Before Tx A commits, Tx B executes `UPDATE tasks SET estimated_effort_hours = 4.0 WHERE id = :tid; COMMIT;`. (Tx B does not touch `planning_plans`, so it does not block.)
  3. Tx A calls `COMMIT` -> commits `status = 'APPROVED'`.
- **Actual Behavior:** `stale_race_succeeded = True` — `PlanningPlan` commits as `APPROVED` with `source_state_hash` for `2.0h` while the committed `Task` row already has `4.0h`.
- **Expected Behavior:** Concurrent source-data mutations before `approve` commits must either serialize against approval or be detected before `APPROVED` commits.
- **Impact:** Under concurrent task/goal/capacity edits, a stale plan can be committed as `APPROVED`.
- **Recommended Remediation (not implemented):** Lock source rows with `FOR SHARE` during approval freshness verification (or serialize per-user planning approvals + source mutations / `REPEATABLE READ` + re-check) rather than relying solely on `planning_plans FOR UPDATE`.

#### `6D2-M02` — Concurrent Supersession Phantom Race (No Partial Unique Index for One `APPROVED` Plan per Scope/Window)
- **Location:** [models.py](file:///d:/Harshit%20AI/backend/app/db/models.py#L1311-L1350), [planning_service.py](file:///d:/Harshit%20AI/backend/app/services/planning_service.py#L497-L516)
- **Actual vs. Expected Behavior:** `approve_planning_proposal()` queries `prior_stmt` (`SELECT ... WHERE status = 'APPROVED' FOR UPDATE`). Under PostgreSQL `READ COMMITTED`, `FOR UPDATE` only locks existing committed `APPROVED` rows; if two concurrent transactions approve two `READY_FOR_REVIEW` proposals (`P1`, `P2`) for the exact same `(user_id, horizon, start_date, end_date, scope)` before either commits, both can see `0` prior `APPROVED` rows and both can commit `APPROVED`.
- **Recommended Remediation (not implemented):** Add a PostgreSQL partial unique index enforcing at most one `APPROVED` plan per `(user_id, horizon, start_date, end_date, COALESCE(scope_domain, ''), COALESCE(scope_goal_id, '00000000-0000-0000-0000-000000000000'))` and/or acquire an owner-level `users FOR UPDATE` lock during `approve_planning_proposal()`.

### Low

#### `6D2-L01` — Direct SQL `DELETE FROM planning_plans WHERE status = 'APPROVED'` & `set_config` GUC Spoof
- **Location:** [0014_phase6d2_lifecycle.py](file:///d:/Harshit%20AI/backend/alembic/versions/0014_phase6d2_lifecycle.py#L124-L165)
- **Actual vs. Expected Behavior:** No API endpoint exposes `DELETE /api/v1/planning/proposals/{id}`, so owners cannot delete via API. However, in raw SQL, `mark_planning_plan_deleting()` allows `DELETE FROM planning_plans WHERE status = 'APPROVED'` (`approved_deleted=True`), and any SQL caller can set `paios.deleting_plan_id` via `set_config(...)` to bypass `trg_planning_plan_items_immutable` on `DELETE`.
- **Recommended Remediation (not implemented):** Block direct `DELETE` on `APPROVED`/terminal `planning_plans` unless triggered by parent `users` cascade delete.

#### `6D2-L02` — `APPROVED -> SUPERSEDED` Trigger Omits `metadata_json` and Non-Decision Columns
- **Location:** [0014_phase6d2_lifecycle.py](file:///d:/Harshit%20AI/backend/alembic/versions/0014_phase6d2_lifecycle.py#L94-L115)
- **Actual vs. Expected Behavior:** `enforce_planning_plan_immutability()` checks 14 snapshot/decision columns on `APPROVED -> SUPERSEDED`, but omits `metadata_json`, `supersedes_plan_id`, `expires_at`, `rejection_reason`, `stale_reason`, `rejected_at`, and `stale_at`.
- **Recommended Remediation (not implemented):** Include `metadata_json::text = OLD.metadata_json::text` and remaining immutable columns in the `APPROVED -> SUPERSEDED` guard.

#### `6D2-L03` — Frontend UI Exposes `Exclude` Only (`move_date` API-Only)
- **Location:** [PlanningPage.tsx](file:///d:/Harshit%20AI/frontend/src/pages/PlanningPage.tsx#L305-L315)
- **Behavior:** Documented UI scope limitation; `PATCH /api/v1/planning/proposals/{id}/adjust` supports both `exclude` and `move_date` with full capacity/day-off/blocked validation.

---

## 3. Lifecycle, Execution Separation & Migration Reversibility

- **Lifecycle Matrix:** Verified in `planning_lifecycle.py` (`DRAFT`, `READY_FOR_REVIEW`, `APPROVED`, `REJECTED`, `SUPERSEDED`, `EXPIRED`, `STALE`). Idempotent `approve`/`reject` verified without duplicate `AuditEvent`s.
- **Execution Separation:** Confirmed `approve_planning_proposal()` sets `execution_authorized=False` in `AuditEvent` metadata, creates `0` `ExecutionRecord`s, and never touches Phase 3A `ApprovalRequest`s.
- **Migration `0014` Reversibility (`verify_0014_reversibility.py`, disposable DB `paios_mig_0014_audit`):**
  - `0013 -> 0014 -> 0013 -> 0014` completed with exact catalog equivalence (`MIG_0014_REV_OK cols_added= 8`, exit `0`).

---

## 4. Regression & Audit Verification Results

| Check | Command | Result | Exit Code |
| :--- | :--- | :--- | :---: |
| 1. Disposable PG 16 `0014` Reversibility | `verify_0014_reversibility.py` (`paios_mig_0014_audit`) | `MIG_0014_REV_OK` (exact `0013`/`0014` equivalence) | `0` |
| 2. PG 16 Stale-Race & Immutability Probe | `audit_6d2_probe.py` (`paios_test`, cleaned up) | Reproduced `6D2-M01` (`stale_race_succeeded=True`) & `6D2-L01` (`approved_deleted=True`) | `0` |
| 3. Ruff lint | `.\.venv\Scripts\ruff.exe check app ../tests/backend ../tests/integration ../tests/evaluation` | `All checks passed!` | `0` |
| 4. Mypy typecheck | `.\.venv\Scripts\mypy.exe app ../tests/evaluation` | `Success: no issues found in 83 source files` | `0` |
| 5. Phase 6D unit/API tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend/test_phase6d1_planning.py ../tests/backend/test_phase6d1_1_remediation.py ../tests/backend/test_phase6d2_lifecycle.py -v` | `12 passed, 2 warnings in 4.28s` | `0` |
| 6. PG 16 Phase 6D.2 tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration/test_pg_phase6d2_lifecycle.py -v` | `3 passed, 4 warnings in 26.88s` | `0` |
| 7. Frontend checks | `npm run typecheck; npm test -- --run; npm run build` | `tsc` clean; `6 files / 20 passed` (`4.36s`); `vite build` `dist/assets/index-cM_TMU1c.js` (`1.56s`) | `0` |

*Note: Full `tests/integration` (`45 passed`, 5m31s), full `tests/backend` (`109 passed, 2 skipped`, 2m17s), and `tests/evaluation/memory` (`11 passed, 1 skipped`, 57s) were executed at Phase 6D.2 completion on the identical codebase.*

---

## 5. Final Verdict

**PASS WITH CONDITIONS** — Remediate `6D2-M01` and `6D2-M02` (in Phase 6D.2.1) before formal acceptance or starting Phase 6D.3.

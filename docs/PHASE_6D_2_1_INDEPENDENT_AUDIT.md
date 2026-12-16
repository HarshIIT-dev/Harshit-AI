# PAIOS Phase 6D.2.1 — Independent Concurrency, Integrity & Security Audit

**Audit Verdict:** **PASS**  
**Audited Migration Head:** `0015_phase6d2_1_remediation`  
**Audit Scope:** Independent verification of Phase 6D.2.1 remediation (`6D2-M01`, `6D2-M02`, `6D2-L01`, `6D2-L02`) against PostgreSQL 16, SQLAlchemy services, migration reversibility, and full regression suites.  
**Audit Rules:** Strict audit-only review; zero modifications to application code, models, migrations, or tests.

---

## 1. Executive Summary

All four findings from the Phase 6D.2 independent audit (`6D2-M01`, `6D2-M02`, `6D2-L01`, `6D2-L02`) are genuinely resolved at migration head `0015_phase6d2_1_remediation`:

1. **`6D2-M01` (Stale-Source Approval TOCTOU Race under `READ COMMITTED`) — RESOLVED:**  
   `planning_input_fences` + `bump_planning_input_fence()` triggers on all 7 source tables (`tasks`, `task_goal_links`, `goal_milestone_dependencies`, `goals`, `goal_milestones`, `projects`, `planning_capacity_settings`) + `_lock_input_fence()` (`SELECT ... FOR UPDATE`) before `_lock_plan()` and `_check_freshness()` in `planning_service.py` serialize source mutations against proposal approval. Verified with 10 barrier-synchronized PG16 concurrency probes and 2 mutator-holds-fence-first races (`TERMINAL:STALE` enforced).
2. **`6D2-M02` (Concurrent Approval / Supersession Phantom Race) — RESOLVED:**  
   PostgreSQL 16 partial unique index `uq_planning_plans_one_approved_per_scope` (`NULLS NOT DISTINCT WHERE status = 'APPROVED'`) enforces single-active-approved-plan uniqueness per `(user_id, horizon, start_date, end_date, scope_domain, scope_goal_id)`, including `NULL` scope pairs. Verified under PG16 catalog inspection, direct SQL duplicate insert rejection (`UniqueViolation`), supersession, distinct scopes, rollback preservation, and idempotent re-approval.
3. **`6D2-L01` (Approved-Plan Deletion & Spoofable Cascade-Delete Context) — RESOLVED:**  
   `mark_planning_plan_deleting` trigger/function and `paios.allow_plan_delete` GUC bypass are completely removed. `enforce_planning_plan_immutability()` (`BEFORE DELETE OR UPDATE ON planning_plans`) unconditionally rejects `DELETE` on `APPROVED`, `REJECTED`, `SUPERSEDED`, `EXPIRED`, and `STALE` records (`SQLSTATE 23514`), even if `set_config('paios.allow_plan_delete', 'true', true)` is set.
4. **`6D2-L02` (Incomplete Historical Immutability During Supersession) — RESOLVED:**  
   `enforce_planning_plan_immutability()` blocks tampering with snapshot/audit/decision columns during `APPROVED -> SUPERSEDED` (`SQLSTATE 23514`), and `enforce_planning_plan_items_immutability()` (`BEFORE INSERT OR UPDATE OR DELETE ON planning_plan_items`) blocks all item mutations on `APPROVED`, `REJECTED`, `SUPERSEDED`, `EXPIRED`, and `STALE` plans (`SQLSTATE 23514`).

Three minor non-blocking observations (`6D21-OBS-01` through `6D21-OBS-03`) are recorded for future hygiene.

---

## 2. Migration `0015` Reversibility & PostgreSQL 16 Catalog Verification

### 2.1 Disposable Database Reversibility (`0014 -> 0015 -> 0014 -> 0015`)
Executed in isolated disposable PostgreSQL 16 database `paios_mig_0015_audit` (created and dropped cleanly, leaving `paios` and `paios_test` untouched):

- `0014_phase6d2_lifecycle` -> `0015_phase6d2_1_remediation` -> `0014_phase6d2_lifecycle` -> `0015_phase6d2_1_remediation` exited `0` (`MIG_0015_REV_OK`).
- Catalog snapshots at `0014` before downgrade and after downgrade matched identically, and snapshots at `0015` before downgrade and after re-upgrade matched identically.

### 2.2 PostgreSQL 16 Catalog Inspection (`paios_test`)
- **Partial Unique Index:**  
  `uq_planning_plans_one_approved_per_scope`:  
  `CREATE UNIQUE INDEX uq_planning_plans_one_approved_per_scope ON public.planning_plans USING btree (user_id, horizon, start_date, end_date, scope_domain, scope_goal_id) NULLS NOT DISTINCT WHERE ((status)::text = 'APPROVED'::text)`
- **Triggers (13 non-internal triggers verified in `pg_trigger`):**
  - 7 fence-bump triggers (`AFTER INSERT OR DELETE OR UPDATE FOR EACH ROW EXECUTE FUNCTION bump_planning_input_fence()`):
    - `trg_tasks_bump_planning_fence` on `tasks`
    - `trg_task_goal_links_bump_planning_fence` on `task_goal_links`
    - `trg_goal_milestone_dependencies_bump_planning_fence` on `goal_milestone_dependencies`
    - `trg_goals_bump_planning_fence` on `goals`
    - `trg_goal_milestones_bump_planning_fence` on `goal_milestones`
    - `trg_projects_bump_planning_fence` on `projects`
    - `trg_planning_capacity_settings_bump_planning_fence` on `planning_capacity_settings`
  - 2 planning immutability triggers:
    - `trg_planning_plans_immutable` (`BEFORE DELETE OR UPDATE ON public.planning_plans FOR EACH ROW EXECUTE FUNCTION enforce_planning_plan_immutability()`)
    - `trg_planning_plan_items_immutable` (`BEFORE INSERT OR DELETE OR UPDATE ON public.planning_plan_items FOR EACH ROW EXECUTE FUNCTION enforce_planning_plan_items_immutability()`)
  - 4 pre-existing Phase 5B/6D.1.2 triggers (`trg_memory_revisions_immutable`, `trg_projects_goal_milestone_integrity`, `trg_task_goal_links_milestone_integrity`, `trg_tasks_milestone_goal_match`).
- **Removed Artifacts Confirmed Absent:** `mark_planning_plan_deleting` is absent from both `pg_trigger` and `pg_proc`.

---

## 3. Source-Input Fence & Lock-Ordering Verification

### 3.1 Lock Order
In `backend/app/services/planning_service.py`:
- `_lock_input_fence()` upserts `planning_input_fences` (`ON CONFLICT (user_id) DO NOTHING`) and acquires `SELECT input_version ... FOR UPDATE` **before** `_lock_plan()` (`SELECT ... FROM planning_plans FOR UPDATE`) and `_check_freshness()` in:
  - `refresh_planning_proposal_freshness()`
  - `adjust_planning_proposal()`
  - `approve_planning_proposal()`
  - `persist_terminal_planning_state()`
- Source mutation transactions acquire `planning_input_fences` via `AFTER INSERT OR UPDATE OR DELETE` row triggers (`bump_planning_input_fence()`), strictly avoiding lock-order inversion against `planning_plans`.

### 3.2 PostgreSQL 16 Barrier & Serialization Probes
Executed against PostgreSQL 16 (`127.0.0.1:15432`):
1. **10 Barrier-Synchronized Races** (`task_create`, `task_update`, `task_delete`, `task_goal_link_insert`, `task_goal_link_delete`, `milestone_update`, `goal_update`, `project_update`, `capacity_update` — plus `milestone_dep_insert` in the follow-up probe): all maintained the strict invariant (`APPROVED` only with pre-mutation `source_state_hash`, or `TERMINAL:STALE`).
2. **Mutator-Holds-Fence-First Races (`milestone_dep_insert_mutator_first`, `task_update_mutator_first`):**
   - Mutator flushed its source change (triggering `bump_planning_input_fence()` and holding the `planning_input_fences` row lock for 150ms before committing).
   - Approver entered `approve_planning_proposal()`, blocked on `_lock_input_fence()` until mutator committed, then read the committed `READ COMMITTED` snapshot and raised `PlanningTerminalTransitionError(target_status='STALE')` (`{'mut': 'COMMITTED', 'app': 'TERMINAL:STALE'}`).

---

## 4. Unique Partial Index & Historical Immutability Probes

### 4.1 `uq_planning_plans_one_approved_per_scope` Scenarios (PG16)
- `no_prior_approved`: `APPROVED`
- `duplicate_approval_idempotent`: `APPROVED` (same `expected_version`)
- `supersede_null_scope`: prior `NULL`/`NULL` scope plan transitioned to `SUPERSEDED`; new plan `APPROVED` with `supersedes_plan_id` linked
- `distinct_scopes_all_approved`: distinct owner, horizon, date, `NULL` vs non-`NULL` `scope_domain`, and `NULL` vs non-`NULL` `scope_goal_id` all coexisted as `APPROVED`
- `direct_sql_duplicate_null_scope`: raw SQL `INSERT` of a second `APPROVED` plan with `(NULL, NULL)` scope blocked with `UniqueViolation`
- `failed_approval_preserves_prior`: version-conflict rollback preserved the prior `APPROVED` plan

### 4.2 Historical Immutability Probes (PG16)
- `orm_delete_APPROVED`: blocked (`SQLSTATE 23514`)
- `orm_delete_SUPERSEDED`: blocked (`SQLSTATE 23514`)
- `raw_delete_with_set_config` (`set_config('paios.allow_plan_delete', 'true', true)` + `DELETE`): blocked (`SQLSTATE 23514`)
- `raw_item_delete_approved`: blocked (`SQLSTATE 23514`)
- `tamper_hash_during_supersede` (`UPDATE planning_plans SET status = 'SUPERSEDED', source_state_hash = 'tampered'`): blocked (`SQLSTATE 23514`)

---

## 5. Observations (Non-Blocking)

- **`6D21-OBS-01` (Low, Non-Blocking): `planning_plans.id` omitted from `APPROVED -> SUPERSEDED` column check in `enforce_planning_plan_immutability()`**  
  `planning_plans` has 29 columns; `enforce_planning_plan_immutability()` verifies 25 immutable columns on `APPROVED -> SUPERSEDED`, intentionally leaving `status`, `superseded_at`, and `updated_at` mutable, while omitting `NEW.id = OLD.id`. For plans with items, the FK `planning_plan_items.plan_id -> planning_plans.id` prevents `id` changes; however, on a 0-item `APPROVED` plan, our PG16 probe confirmed `UPDATE planning_plans SET status = 'SUPERSEDED', id = :new_id` succeeded. Adding `AND NEW.id = OLD.id` in a future migration is recommended.
- **`6D21-OBS-02` (Informational): `ON DELETE CASCADE` on `planning_plans.user_id` blocked by immutability trigger**  
  Because `enforce_planning_plan_immutability()` unconditionally rejects `DELETE` on historical `planning_plans` (`SQLSTATE 23514`), `DELETE FROM users` fails with `23514` if the user owns any `APPROVED`, `REJECTED`, `SUPERSEDED`, `EXPIRED`, or `STALE` plan (observed during PG16 probe cleanup). This reinforces historical immutability; future account-deletion flows will need explicit retention/anonymization handling.
- **`6D21-OBS-03` (Informational): Ruff scope**  
  `ruff check --config backend/pyproject.toml backend/app` passes with 0 issues. Running Ruff across `backend` and `tests` reports 43 pre-existing issues in `backend/alembic/` and test files (including import sorting and `BLE001` in `tests/integration/test_pg_phase6d2_1_remediation.py`).

---

## 6. Verification & Regression Suite Results

All checks were executed after final repository inspection with a clean working tree (`git status --short` empty):

| Check | Command | Result |
| --- | --- | --- |
| Ruff (`backend/app`) | `backend\.venv\Scripts\ruff.exe check --config backend/pyproject.toml backend/app` | **Passed** (`All checks passed!`, exit `0`) |
| Ruff (`backend tests`) | `backend\.venv\Scripts\ruff.exe check --config backend/pyproject.toml backend tests` | **43 pre-existing errors** in `backend/alembic/` and `tests/` (exit `1`) |
| Mypy | `backend\.venv\Scripts\mypy.exe --config-file backend/pyproject.toml backend/app` | **Passed** (`Success: no issues found in 75 source files`, exit `0`) |
| Phase 6D Backend Unit/API | `pytest -c backend/pyproject.toml tests/backend/test_phase6d1_planning.py tests/backend/test_phase6d1_1_remediation.py tests/backend/test_phase6d2_lifecycle.py -v` | **12 passed** (`3.90s`, exit `0`) |
| PG16 Phase 6D.2 + 6D.2.1 | `pytest -c backend/pyproject.toml tests/integration/test_pg_phase6d2_lifecycle.py tests/integration/test_pg_phase6d2_1_remediation.py -v` | **6 passed** (`51.43s`, exit `0`) |
| Full PG16 Integration | `pytest -c backend/pyproject.toml tests/integration -v` | **48 passed** (`345.20s`, exit `0`) |
| Full Backend Suite | `pytest -c backend/pyproject.toml tests/backend -v` | **109 passed, 2 skipped** (`120.68s`, exit `0`; 2 live Gemini tests skipped without `PAIOS_RUN_LIVE_GEMINI_TESTS=1`) |
| Memory Evaluation Suite | `pytest -c backend/pyproject.toml tests/evaluation/memory -v` | **11 passed, 1 skipped** (`51.28s`, exit `0`; 1 live Gemini curation test skipped) |
| Frontend Typecheck | `npm run typecheck` (`tsc -b --noEmit`) | **Passed** (exit `0`) |
| Frontend Unit Tests | `npm test` (`vitest run`) | **6 files, 20 passed** (`4.12s`, exit `0`) |
| Frontend Production Build | `npm run build` (`tsc -b && vite build`) | **Passed** (`46 modules`, `1.28s`, exit `0`) |

---

## 7. Final Recommendation

Phase 6D.2.1 is **recommended for acceptance** (`PASS`). The PostgreSQL 16 fencing, single-approved-scope partial unique index, and historical immutability triggers genuinely close `6D2-M01`, `6D2-M02`, `6D2-L01`, and `6D2-L02`.

---

## 8. Phase 6D.2.2 Remediation Update (`6D21-OBS-01`)

- **Status of `6D21-OBS-01`:** **RESOLVED** (pending independent review) via reversible migration `0016_phase6d2_2_id_immutability` ([0016_phase6d2_2_plan_id_immutability.py](file:///d:/Harshit%20AI/backend/alembic/versions/0016_phase6d2_2_plan_id_immutability.py)), which adds `AND NEW.id = OLD.id` to `enforce_planning_plan_immutability()` during `APPROVED -> SUPERSEDED`.
- **Evidence:** [test_pg_phase6d2_2_remediation.py](file:///d:/Harshit%20AI/tests/integration/test_pg_phase6d2_2_remediation.py) (`2 passed`) and full PostgreSQL 16 integration suite (`50 passed`, `362.57s`) confirm that `planning_plans.id` cannot be modified on either zero-item or item-bearing `APPROVED` plans (`SQLSTATE 23514`), migration `0016` is cleanly reversible (`0016 <-> 0015`), and legitimate supersession preserving `id` succeeds. See [PHASE_6D_2_2_REMEDIATION.md](file:///d:/Harshit%20AI/docs/PHASE_6D_2_2_REMEDIATION.md).

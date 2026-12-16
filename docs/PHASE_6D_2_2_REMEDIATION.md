# PAIOS — Phase 6D.2.2: Historical Plan Identity Integrity Remediation

**Scope:** Targeted remediation for observation `6D21-OBS-01` from [PHASE_6D_2_1_INDEPENDENT_AUDIT.md](file:///d:/Harshit%20AI/docs/PHASE_6D_2_1_INDEPENDENT_AUDIT.md).  
**Migration Head:** `0016_phase6d2_2_id_immutability` (`backend/alembic/versions/0016_phase6d2_2_plan_id_immutability.py`)

---

## 1. Root Cause & Schema Analysis

`planning_plans` defines 29 columns. During `APPROVED -> SUPERSEDED`, only `status`, `superseded_at`, and `updated_at` are legitimately mutable. In migration `0015_phase6d2_1_remediation`, `enforce_planning_plan_immutability()` checked 25 immutable columns on `APPROVED -> SUPERSEDED`, omitting `NEW.id = OLD.id`.

- When a plan had child items (`planning_plan_items`), the foreign key `planning_plan_items.plan_id -> planning_plans.id` (`ON DELETE CASCADE`, without `ON UPDATE CASCADE`) blocked `id` updates incidentally.
- When an `APPROVED` plan had zero child items, `UPDATE planning_plans SET status = 'SUPERSEDED', id = :new_id` succeeded without error.

---

## 2. Implemented Correction

### Migration `0016_phase6d2_2_id_immutability`
Because `0015_phase6d2_1_remediation` had already been applied and audited, a new reversible migration (`0016_phase6d2_2_id_immutability`, `down_revision = "0015_phase6d2_1_remediation"`) was created rather than modifying `0015`:

- **`upgrade()`:** Guards non-PostgreSQL dialects (`if op.get_bind().dialect.name != "postgresql": return`) and executes `CREATE OR REPLACE FUNCTION enforce_planning_plan_immutability()` adding `AND NEW.id = OLD.id` to the `APPROVED -> SUPERSEDED` allowlist.
- **`downgrade()`:** Guards non-PostgreSQL dialects and restores the exact Phase 6D.2.1 `enforce_planning_plan_immutability()` function body.
- No session-variable / GUC bypass was added. Existing `trg_planning_plans_immutable` (`BEFORE UPDATE OR DELETE ON planning_plans`) and `planning_plan_items` foreign-key semantics remain unchanged.

### Adversarial PostgreSQL 16 Tests
Added [test_pg_phase6d2_2_remediation.py](file:///d:/Harshit%20AI/tests/integration/test_pg_phase6d2_2_remediation.py):
1. `test_pg_phase6d22_migration_0016_upgrade_downgrade_reupgrade`: verifies `NEW.id = OLD.id` in `pg_proc` at `0016`, its removal on downgrade to `0015`, and restoration on re-upgrade to `head`.
2. `test_pg_phase6d22_approved_plan_id_immutability_zero_and_with_items`: proves on PostgreSQL 16 that:
   - A zero-item `APPROVED` plan cannot change `id` during `APPROVED -> SUPERSEDED` via direct SQL or ORM bulk `update()` (`SQLSTATE 23514`), nor via `id`-only SQL `UPDATE` (`SQLSTATE 23514`), leaving the original `APPROVED` row intact.
   - An item-bearing `APPROVED` plan cannot change `id` during `APPROVED -> SUPERSEDED` via direct SQL (`SQLSTATE 23514`), leaving the original `APPROVED` row intact.
   - Legitimate supersession preserving `id` succeeds for both zero-item and item-bearing plans.

Also updated [test_pg_migrations_and_core.py](file:///d:/Harshit%20AI/tests/integration/test_pg_migrations_and_core.py) line 30 to expect the new head revision `0016_phase6d2_2_id_immutability`.

---

## 3. Regression Verification

All checks ran against the final repository state (`0016_phase6d2_2_id_immutability`):

| Check | Command | Result |
| --- | --- | --- |
| Ruff (`backend/app` + Phase 6D.2.2 files) | `backend\.venv\Scripts\ruff.exe check --config backend/pyproject.toml backend/app backend/alembic/versions/0016_phase6d2_2_plan_id_immutability.py tests/integration/test_pg_phase6d2_2_remediation.py` | **Passed** (`All checks passed!`, exit `0`) |
| Mypy | `backend\.venv\Scripts\mypy.exe --config-file backend/pyproject.toml backend/app` | **Passed** (`Success: no issues found in 75 source files`, exit `0`) |
| Phase 6D.2.2 PG16 | `pytest -c backend/pyproject.toml tests/integration/test_pg_phase6d2_2_remediation.py -v` | **2 passed** (`18.63s`, exit `0`) |
| Full PG16 Integration (incl. 6D.2, 6D.2.1, 6D.2.2) | `pytest -c backend/pyproject.toml tests/integration -v` | **50 passed** (`362.57s`, exit `0`) |
| Full Backend Unit/API | `pytest -c backend/pyproject.toml tests/backend -v` | **109 passed, 2 skipped** (`111.75s`, exit `0`; 2 live Gemini tests skipped without `PAIOS_RUN_LIVE_GEMINI_TESTS=1`) |
| Memory Evaluation Suite | `pytest -c backend/pyproject.toml tests/evaluation/memory -v` | **11 passed, 1 skipped** (`52.90s`, exit `0`; 1 live Gemini curation test skipped) |
| Frontend Typecheck | `npm run typecheck` (`tsc -b --noEmit`) | **Passed** (exit `0`) |
| Frontend Tests | `npm test` (`vitest run`) | **6 files, 20 passed** (`7.31s`, exit `0`) |
| Frontend Build | `npm run build` (`tsc -b && vite build`) | **Passed** (`46 modules`, `1.50s`, exit `0`) |

---

## 4. Remaining Observations & Unresolved Risks

- **SQLAlchemy UOW flush ordering in `approve_planning_proposal()` (pre-existing Phase 6D.2 behavior, out of Phase 6D.2.2 scope):** When `approve_planning_proposal()` supersedes a prior `APPROVED` plan (`prior`) and approves `plan` in the same `db.flush()` without an intermediate `db.flush()` after supersession, SQLAlchemy sorts `UPDATE` statements on `planning_plans` by primary key (`id`). If `plan.id < prior.id`, `plan.status = 'APPROVED'` flushes before `prior.status = 'SUPERSEDED'`, triggering `uq_planning_plans_one_approved_per_scope` (`PlanningConflictError("Concurrent approval scope conflict.")`). Left untouched per Phase 6D.2.2 strict scope boundary.
- **Pre-existing non-app Ruff lint items (`6D21-OBS-03`) and `ON DELETE CASCADE` user-delete block (`6D21-OBS-02`):** Unchanged and documented in `PHASE_6D_2_1_INDEPENDENT_AUDIT.md`.

# PAIOS — Phase 6D.1.2: Referential Integrity and Cascade Remediation

**Date:** 2026-12-15  
**Scope:** Remediation of `6D11-H01` and `6D11-L01` from [PHASE_6D_1_1_INDEPENDENT_AUDIT.md](PHASE_6D_1_1_INDEPENDENT_AUDIT.md)  
**Migration Head Before:** `0012_phase6d1_1_remediation` -> **After:** `0013_phase6d1_2_cascade`  
**PostgreSQL Version:** `PostgreSQL 16.16 on x86_64-pc-linux-musl`  
**Status:** Implemented & Verified (awaiting independent review and explicit human acceptance before Phase 6D.2)

---

## 1. Root Cause & Canonical Association Rule

- **Canonical Rule:** A `Task` row with `milestone_id IS NOT NULL` is valid if and only if `milestone.goal_id` belongs to `{Task.goal_id, Project.goal_id (via Task.project_id), TaskGoalLink.goal_id}` (all owner-scoped by `user_id`). Both `validate_task_associations()` and PostgreSQL 16 enforce this exact rule.
- **Root Cause (`6D11-H01`):** Migration `0012` used an immediate `BEFORE INSERT OR UPDATE` trigger on `tasks`, which rejected legitimate `DELETE FROM goals` operations when PostgreSQL applied `tasks.goal_id ON DELETE SET NULL` before cascading `goal_milestones ON DELETE CASCADE`.
- **Root Cause (`6D11-L01`):** Migration `0012` lacked a trigger on `projects` (`UPDATE OF goal_id` / `DELETE`).

---

## 2. Chosen PostgreSQL Trigger & Concurrency Strategy (`0013_phase6d1_2_cascade`)

- Created [0013_phase6d1_2_cascade_integrity.py](file:///d:/Harshit%20AI/backend/alembic/versions/0013_phase6d1_2_cascade_integrity.py) (`revision = "0013_phase6d1_2_cascade"`):
  - Replaces immediate `0012` triggers with **`DEFERRABLE INITIALLY DEFERRED` `CONSTRAINT TRIGGER`s**:
    1. `trg_tasks_milestone_goal_match` on `tasks` (`AFTER INSERT OR UPDATE OF milestone_id, goal_id, project_id`)
    2. `trg_task_goal_links_milestone_integrity` on `task_goal_links` (`AFTER INSERT OR UPDATE OF goal_id, task_id OR DELETE`)
    3. `trg_projects_goal_milestone_integrity` on `projects` (`AFTER UPDATE OF goal_id OR DELETE`)
  - Shared validator `validate_task_milestone_invariant(p_task_id UUID)` acquires `FOR SHARE` row locks on `tasks`, `projects`, and `task_goal_links` so concurrent transactions cannot commit an inconsistent state under PostgreSQL `READ COMMITTED` MVCC.
  - Because validation runs at transaction commit (`COMMIT` / `SET CONSTRAINTS ALL IMMEDIATE`), `ON DELETE SET NULL` and `ON DELETE CASCADE` finish before the invariant is checked, so legitimate `DELETE FROM goals` succeeds while invalid associations still fail with SQLSTATE `23514`.
- **Limitation:** SQLite unit-test mode does not support PostgreSQL PL/pgSQL constraint triggers and continues relying on `validate_task_associations()` + `build_planning_context()` fail-closed blocking.

---

## 3. Verification Results

| Check | Command | Result | Exit Code |
| :--- | :--- | :--- | :---: |
| 1. Ruff lint | `.\.venv\Scripts\ruff.exe check app ../tests/backend ../tests/integration ../tests/evaluation` | `All checks passed!` | `0` |
| 2. Mypy typecheck | `.\.venv\Scripts\mypy.exe app ../tests/evaluation` | `Success: no issues found in 80 source files` | `0` |
| 3. Phase 6D.1 + 6D.1.1 unit tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend/test_phase6d1_planning.py ../tests/backend/test_phase6d1_1_remediation.py -v` | `10 passed, 1 warning in 1.71s` | `0` |
| 4. PG 16 6D.1 + 6D.1.1 + 6D.1.2 tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration/test_pg_phase6d1_planning.py ../tests/integration/test_pg_phase6d1_1_remediation.py ../tests/integration/test_pg_phase6d1_2_cascade_integrity.py -v` | `8 passed, 8 warnings in 58.61s` | `0` |
| 5. Full PG 16 integration | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration -q` | `42 passed in 5m04s` | `0` |
| 6. Full backend suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend -q` | `107 passed, 2 skipped` (opt-in live Gemini) in `1m51s` | `0` |
| 7. Memory eval suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/evaluation/memory -q` | `11 passed, 1 skipped` (opt-in live Gemini) in `1m01s` | `0` |
| 8. Frontend checks | Not required (no shared frontend/API contracts modified) | N/A | — |

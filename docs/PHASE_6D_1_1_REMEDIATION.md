# PAIOS Phase 6D.1.1 — Scheduling Priority and Integrity Remediation

**Date:** 2026-12-15  
**Scope:** Remediation of `6D1-M01`, `6D1-L01`, `6D1-L02`, and `6D1-L03` from [PHASE_6D_1_INDEPENDENT_AUDIT.md](PHASE_6D_1_INDEPENDENT_AUDIT.md)  
**Migration Head Before:** `0011_phase6d_planning` -> **After:** `0012_phase6d1_1_remediation`  
**PostgreSQL Version:** `PostgreSQL 16.16 on x86_64-pc-linux-musl`  
**Status:** Implemented & Verified (awaiting independent review and explicit human acceptance before Phase 6D.2)

---

## 1. Remediations Implemented

### `6D1-M01` — Priority-Tier Scheduling (Preventing Priority Inversion)
- **Root Cause:** Previously, Pass 1 in `schedule_plan()` deferred any task pushing its domain over `max_domain_share_ratio` (`0.60`), allowing lower-priority `optional`/`should_do` tasks in other domains to consume capacity before Pass 2 re-evaluated `must_do` tasks.
- **Remediation ([planning_scheduler.py](file:///d:/Harshit%20AI/backend/app/services/planning_scheduler.py#L199-L238)):** Replaced the global two-pass loop with deterministic **priority-tier scheduling** (`must_do` -> `should_do` -> `optional`):
  - `must_do` tasks are scheduled strictly in priority order so lower-bucket tasks can never displace critical/hard-deadline work.
  - Within `should_do` and `optional`, Pass A applies the `0.60` soft domain-share preference within that tier, and Pass B immediately fills remaining unused capacity with that tier's soft-deferred tasks before moving to the next lower tier.
- **Policy:** Hard constraints first -> priority tier -> soft domain balance -> full utilization of available capacity.

### `6D1-L01` — Database-Level Task-Goal-Milestone Integrity
- **Root Cause:** `fk_tasks_milestone_user` enforced same-owner `(milestone_id, user_id)` integrity, leaving same-user cross-goal `milestone_id` checks only at the service layer.
- **Remediation ([0012_phase6d1_1_remediation.py](file:///d:/Harshit%20AI/backend/alembic/versions/0012_phase6d1_1_remediation.py)):** Added PostgreSQL triggers `trg_tasks_milestone_goal_match` (on `tasks` `BEFORE INSERT OR UPDATE OF milestone_id, goal_id, project_id`) and `trg_task_goal_links_milestone_integrity` (on `task_goal_links` `AFTER DELETE OR UPDATE`), raising SQLSTATE `23514` (`IntegrityError`) if a non-NULL `milestone_id` does not belong to `tasks.goal_id`, `projects.goal_id`, or `task_goal_links.goal_id`.
- **Limitation:** SQLite unit-test mode relies on `validate_task_associations()` + `build_planning_context()` fail-closed blocking; PostgreSQL 16 enforces the invariant at the DB trigger layer across ORM, bulk SQL, and raw SQL.

### `6D1-L02` — Preparatory-Task Eligibility (`task_role`)
- **Root Cause:** `parallel_prep_allowed=True` alone could bypass an open prerequisite milestone without distinguishing preparatory work from dependent milestone execution.
- **Remediation ([models.py](file:///d:/Harshit%20AI/backend/app/db/models.py#L202-L207), [planning_scoring.py](file:///d:/Harshit%20AI/backend/app/services/planning_scoring.py#L49-L72)):** Added `tasks.task_role` (`'milestone_execution'` | `'preparatory'`, default `'milestone_execution'`, check constraint `task_role_valid`). Open prerequisites are bypassed only when **both** `parallel_prep_allowed=True` **and** `task_role == 'preparatory'`. Blocked milestones, DAG cycles, and cross-goal links remain unconditionally blocked.

### `6D1-L03` — Complete Canonical `source_state_hash`
- **Remediation ([planning_context.py](file:///d:/Harshit%20AI/backend/app/services/planning_context.py#L166-L255)):** Added `_iso_utc()` normalization and included `Goal.title`, `Goal.updated_at`, `Project.name`, `Task.title`, `Task.description`, `Task.task_role`, `Task.created_at`, `GoalMilestone.title`, `GoalMilestone.weight`, and `GoalMilestone.evidence_status` in `_compute_source_state_hash()`, while continuing to exclude volatile `MemoryAccessLog` and `AuditEvent` records.

---

## 2. Verification Results

| Check | Command | Result | Exit Code |
| :--- | :--- | :--- | :---: |
| 1. Ruff lint | `.\.venv\Scripts\ruff.exe check app ../tests/backend ../tests/integration ../tests/evaluation` | `All checks passed!` | `0` |
| 2. Mypy typecheck | `.\.venv\Scripts\mypy.exe app ../tests/evaluation` | `Success: no issues found in 80 source files` | `0` |
| 3. Phase 6D.1 + 6D.1.1 unit tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend/test_phase6d1_planning.py ../tests/backend/test_phase6d1_1_remediation.py -v` | `10 passed, 1 warning in 1.81s` | `0` |
| 4. PG 16 Phase 6D.1 + 6D.1.1 tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration/test_pg_phase6d1_planning.py ../tests/integration/test_pg_phase6d1_1_remediation.py -v` | `4 passed, 6 warnings in 32.33s` | `0` |
| 5. Full PG 16 integration | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration -q` | `38 passed in 4m39s` | `0` |
| 6. Full backend suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend -q` | `107 passed, 2 skipped` (opt-in live Gemini) in `2m23s` | `0` |
| 7. Memory eval suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/evaluation/memory -q` | `11 passed, 1 skipped` (opt-in live Gemini) in `1m01s` | `0` |
| 8. Frontend checks | Not required (no shared frontend/API contracts modified) | N/A | — |

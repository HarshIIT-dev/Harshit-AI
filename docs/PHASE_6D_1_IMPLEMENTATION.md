# PAIOS — Phase 6D.1: Planning Foundation & Deterministic Scheduling

**Date:** 2026-12-15  
**Status:** Implemented & Verified (awaiting independent review and explicit human acceptance before Phase 6D.2)  
**Scope:** Migration `0011_phase6d_planning`, SQLAlchemy models, `schemas/planning.py`, `planning_context.py`, `planning_scoring.py`, `planning_scheduler.py`, unit tests, and PostgreSQL 16 integration tests. Strictly no Gemini advisory, planning APIs, plan approval/revision endpoints, UI, or task execution.

---

## 1. Schema & Migration (`0011_phase6d_planning`)

- **Extended `tasks` ([models.py](file:///d:/Harshit%20AI/backend/app/db/models.py#L180-L243)):**
  - Added `milestone_id` (composite owner FK `fk_tasks_milestone_user` -> `goal_milestones(id, user_id)` with PostgreSQL `ON DELETE SET NULL (milestone_id)`), `estimated_effort_hours` (`> 0.0 AND <= 500.0` or `NULL`), `is_hard_deadline`, `parallel_prep_allowed`, and `uq_tasks_id_user`.
- **Added `task_goal_links`:** Multi-goal owner-scoped association table with composite FKs `fk_task_goal_links_task_user` and `fk_task_goal_links_goal_user`, `UniqueConstraint("task_id", "goal_id")`, and `contribution_weight` (`0.0 < w <= 1.0`).
- **Added `planning_capacity_settings`:** One row per user (`user_id` unique) storing `timezone`, `weekday_capacity_hours`, `weekend_capacity_hours`, `weekly_capacity_hours`, `buffer_ratio` (`0.0..0.5`), `max_domain_share_ratio` (`0.25..1.0`, default `0.60`), `existing_commitments_hours_per_day`, `day_off_dates_json`, and `version`.
- **Added `planning_plans` & `planning_plan_items`:** Persistent plan snapshot tables with composite owner FKs and check constraints ready for Phase 6D.2 lifecycle/approval.

---

## 2. Core Services Implemented

- **[planning.py](file:///d:/Harshit%20AI/backend/app/schemas/planning.py):** Strict `extra="forbid"` schemas, `validate_effort_hours()` (rejects `<=0`, `>500`, `NaN`, `inf`), `CapacitySettingsInput`, `ScoreBreakdown`, `PlanItemExplanation`, `MissingInformationEntry`, and `DeterministicPlanResult`.
- **[planning_context.py](file:///d:/Harshit%20AI/backend/app/services/planning_context.py):**
  - Read-only `build_planning_context()` reusing Phase 6A `build_personal_context(..., include_memories=False)` and Phase 6B `compute_goal_health()` / `get_milestone_dependency_graph()`.
  - `validate_task_associations()` verifies goal/project/milestone ownership and rejects cross-goal milestone links.
  - Computes canonical `source_state_hash` (SHA-256 over goals/versions, projects, tasks/deadlines/effort, `task_goal_links`, milestones, dependencies, and capacity settings—excluding volatile access logs).
  - Never invents working hours (`capacity_configured=False` + `CAPACITY_NOT_CONFIGURED` when unset).
- **[planning_scoring.py](file:///d:/Harshit%20AI/backend/app/services/planning_scoring.py):**
  - Hard eligibility & dependency gate (`evaluate_task_eligibility`) kept strictly separate from scoring.
  - Versioned 7-factor normalized `[0..1]` scoring (`SCORING_MODEL_VERSION = "6d.1.v1"`): `deadline_urgency (0.25)`, `goal_importance (0.20)`, `task_importance (0.15)`, `blocking_impact (0.15)`, `goal_health_and_neglect (0.10)`, `domain_and_alignment (0.10)`, `effort_fit (0.05)`.
  - Deterministic tie-breaking and `build_candidate_explanation()`.
- **[planning_scheduler.py](file:///d:/Harshit%20AI/backend/app/services/planning_scheduler.py):**
  - Greedy topological scheduler respecting daily/weekly capacity, commitments, buffer ratio, `day_off_dates`, blocked milestones, and `parallel_prep_allowed`.
  - Tasks with `estimated_effort_hours is None` remain unscheduled in `missing_information`.
  - Two-pass cross-domain allocation: Pass 1 honors `max_domain_share_ratio` (`0.60`) soft preference; Pass 2 fills remaining capacity so capacity is never left unused solely for domain balance.

---

## 3. Verification Results (Sequential Runs)

| Check | Command | Result | Exit Code |
| :--- | :--- | :--- | :---: |
| 1. Ruff lint | `.\.venv\Scripts\ruff.exe check app ../tests/backend ../tests/integration ../tests/evaluation` | `All checks passed!` | `0` |
| 2. Mypy typecheck | `.\.venv\Scripts\mypy.exe app ../tests/evaluation` | `Success: no issues found in 80 source files` | `0` |
| 3. Phase 6D.1 unit tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend/test_phase6d1_planning.py -v` | `6 passed in 1.60s` | `0` |
| 4. PG 16 Phase 6D.1 tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration/test_pg_phase6d1_planning.py -v` | `2 passed in 18.98s` | `0` |
| 5. Full PG 16 integration | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration -q` | `36 passed in 4m25s` | `0` |
| 6. Full backend suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend -q` | `103 passed, 2 skipped` (opt-in live Gemini) in `2m19s` | `0` |
| 7. Memory eval suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/evaluation/memory -q` | `11 passed, 1 skipped` (opt-in live Gemini) in `1m01s` | `0` |
| 8. Frontend checks | Not required (no shared frontend/API types modified) | N/A | — |

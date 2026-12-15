# PAIOS Phase 6D.1.1 — Independent Remediation Verification Audit

**Audit Date:** 2026-12-15  
**Git Commit Audited:** `425f299` *(plus Phase 6D.1 / 6D.1.1 working-tree changes)*  
**Scope:** Audit-only independent verification of Phase 6D.1 and Phase 6D.1.1  
**Verdict:** **PASS WITH CONDITIONS** *(0 Critical, 1 High [`6D11-H01`], 0 Medium, 1 Low [`6D11-L01`])*  
**Acceptance Recommendation:** **Do not accept Phase 6D.1 yet** — remediate `6D11-H01` (`DELETE FROM goals` blocked by `trg_tasks_milestone_goal_match`) before formal acceptance or starting Phase 6D.2.

---

## 1. Executive Summary

Independent verification confirms that **`6D1-M01`**, **`6D1-L02`**, and **`6D1-L03`** are cleanly resolved: priority-tier scheduling (`must_do` -> `should_do` -> `optional`) eliminates priority inversion, `tasks.task_role` + `parallel_prep_allowed` gates preparatory tasks safely, and `_compute_source_state_hash()` covers all relevant scheduling inputs while ignoring volatile logs.

However, independent PostgreSQL 16 cascade testing of **`6D1-L01`** (`0012_phase6d1_1_remediation.py`) uncovered **one High regression (`6D11-H01`)**: `trg_tasks_milestone_goal_match` is an immediate `BEFORE INSERT OR UPDATE` trigger on `tasks`, which **blocks `DELETE FROM goals` (`DELETE /api/v1/goals/{goal_id}`)** with SQLSTATE `23514` whenever any task references both that goal and one of its milestones.

---

## 2. Scope & Files Inspected

- [0012_phase6d1_1_remediation.py](file:///d:/Harshit%20AI/backend/alembic/versions/0012_phase6d1_1_remediation.py)
- [models.py](file:///d:/Harshit%20AI/backend/app/db/models.py) (`Task`, `TaskGoalLink`, `PlanningCapacitySettings`, `PlanningPlan`, `PlanningPlanItem`)
- [planning.py](file:///d:/Harshit%20AI/backend/app/schemas/planning.py)
- [planning_context.py](file:///d:/Harshit%20AI/backend/app/services/planning_context.py)
- [planning_scoring.py](file:///d:/Harshit%20AI/backend/app/services/planning_scoring.py)
- [planning_scheduler.py](file:///d:/Harshit%20AI/backend/app/services/planning_scheduler.py)
- [test_phase6d1_1_remediation.py](file:///d:/Harshit%20AI/tests/backend/test_phase6d1_1_remediation.py) and [test_pg_phase6d1_1_remediation.py](file:///d:/Harshit%20AI/tests/integration/test_pg_phase6d1_1_remediation.py)

---

## 3. Findings

### High

#### `6D11-H01` — `trg_tasks_milestone_goal_match` Breaks `DELETE FROM goals` Cascade
- **Location:** [0012_phase6d1_1_remediation.py](file:///d:/Harshit%20AI/backend/alembic/versions/0012_phase6d1_1_remediation.py#L42-L93) (`enforce_task_milestone_goal_match()`, `trg_tasks_milestone_goal_match`)
- **Reproduction Scenario:** Create Goal `g_k`, Milestone `m_k` (`goal_id=g_k`), and Task `t_k` (`goal_id=g_k, milestone_id=m_k`). Execute `DELETE FROM goals WHERE id = :gid` on PostgreSQL 16.
- **Actual Behavior:** PostgreSQL applies `tasks.goal_id ON DELETE SET NULL` (`UPDATE tasks SET goal_id = NULL`) **before** cascading `goal_milestones ON DELETE CASCADE`. Because `trg_tasks_milestone_goal_match` is an immediate `BEFORE UPDATE` trigger, it sees `NEW.goal_id = NULL` while `m_k` still exists in `goal_milestones`, and raises SQLSTATE `23514` (`IntegrityError: Task milestone_id (...) must belong to a goal associated with the task`).
- **Expected Behavior:** Deleting a goal must succeed cleanly, cascading `goal_milestones` (which sets `tasks.milestone_id = NULL` via `ON DELETE SET NULL (milestone_id)`) and setting `tasks.goal_id = NULL`.
- **Impact:** Breaks existing Phase 1 `DELETE /api/v1/goals/{goal_id}` functionality whenever a goal has tasks linked to its milestones.
- **Recommended Remediation (not implemented):** Replace the immediate `BEFORE` trigger with a `CONSTRAINT TRIGGER ... AFTER INSERT OR UPDATE ... DEFERRABLE INITIALLY DEFERRED` (or `AFTER` cascade-aware check) so PostgreSQL validates the invariant at transaction commit after all FK cascades complete.

### Low

#### `6D11-L01` — `projects.goal_id` Update Not Covered by DB Trigger
- **Location:** [0012_phase6d1_1_remediation.py](file:///d:/Harshit%20AI/backend/alembic/versions/0012_phase6d1_1_remediation.py#L85-L157)
- **Reproduction & Behavior:** `UPDATE projects SET goal_id = NULL` succeeds in PostgreSQL (`Proj_goal_clear_allowed_by_db=True`) even when a task has `project_id = p.id` and `milestone_id = m.id` solely via `project.goal_id`. `build_planning_context()` still fails closed (`INVALID_CROSS_GOAL_MILESTONE` -> `blocked`).
- **Recommended Remediation (not implemented):** Add a deferred constraint trigger on `projects` (`AFTER UPDATE OF goal_id`) if full DB-level coverage of project-inherited goal links is desired.

---

## 4. Priority Scheduling Analysis (`M01`)

- **Hard Policy vs Preference:** `must_do -> should_do -> optional` is a **hard tier ordering**; `must_do` tasks are scheduled strictly in priority order before any `should_do`/`optional` task can consume capacity. Soft `0.60` domain balancing operates only within `should_do` and `optional` tiers (Pass A soft-balance, Pass B immediate utilization fill).
- **Verified Behaviors:**
  - Original 10h fixture: Career `must_do` tasks (`8h`, 80%) scheduled; `5h` low `optional` Projects task deferred.
  - Lower-priority task fitting remaining slack (`2h`) when higher-priority task (`6h`) exceeds capacity: intentional, deterministic, and non-displacing.
  - Sparse domains, multi-goal deduplication, daily/weekly caps, and repeated determinism all verified.

---

## 5. Trigger Integrity & Cascade Matrix (`L01`)

| Scenario | Result on PG 16 | Notes |
| :--- | :---: | :--- |
| A. Valid primary-goal milestone | **PASS** | `A_valid_primary=True` |
| B. Valid secondary-goal milestone (`task_goal_links`) | **PASS** | `B_valid_secondary=True` |
| C. Same-user unrelated-goal milestone | **PASS** | Rejected (`23514` / `IntegrityError`) |
| D. Cross-user milestone | **PASS** | Rejected (`fk_tasks_milestone_user`) |
| E. Change `Task.goal_id` leaving incompatible milestone | **PASS** | Rejected (`23514`) |
| F. Change `Task.milestone_id` to incompatible milestone | **PASS** | Rejected (`23514`) |
| H. Delete secondary `task_goal_link` while milestone uses it | **PASS** | Rejected (`23514`) |
| I. Clear `Task.goal_id` while milestone remains | **PASS** | Rejected (`23514`) |
| J. Delete referenced milestone | **PASS** | `tasks.milestone_id` set to `NULL` |
| K. Delete associated goal | **FAIL (`6D11-H01`)** | Blocked by immediate `BEFORE UPDATE` trigger |
| L. Cascade-delete task with secondary links | **PASS** | `task_goal_links` cascaded cleanly |
| M. Rollback consistency after errors | **PASS** | Zero partial commits |

---

## 6. Preparatory-Task Semantic Analysis (`L02`)

- `evaluate_task_eligibility()` blocks `MILESTONE_BLOCKED`, `CIRCULAR_DEPENDENCY`, `INVALID_CROSS_GOAL_MILESTONE`, legacy defaults (`task_role="milestone_execution", parallel_prep_allowed=False`), and execution tasks marked `parallel_prep_allowed=True` (`UNMET_PREREQUISITE_MILESTONE_EXECUTION_CANNOT_BYPASS_DEPENDENCY`).
- Only `task_role="preparatory"` AND `parallel_prep_allowed=True` passes an open prerequisite (`cyc_blocked=blocked`).
- **Residual Limitation:** `task_role` is a user-supplied/validated enum; the backend cannot semantically inspect natural-language task descriptions to prove a user-labeled `"preparatory"` task has zero real-world dependency on the prerequisite.

---

## 7. Source-State Hash Dependency Matrix (`L03`)

| Input Field | Used By | In Hash? | Mutation Probe |
| :--- | :--- | :---: | :---: |
| `Task.title`, `description`, `status`, `priority`, `due_date`, `is_hard_deadline`, `estimated_effort_hours`, `parallel_prep_allowed`, `task_role`, `created_at` | Context / Scoring / Explanation | **Yes** | Changed hash (`True`) |
| `TaskGoalLink` (`task_id`, `goal_id`, `contribution_weight`) | Scoring / Attribution | **Yes** | Changed hash (`True`) |
| `Goal.title`, `version`, `status`, `priority`, `target_date`, `category`, `updated_at` | Scoring / Neglect / Attribution | **Yes** | Changed hash (`True`) |
| `GoalMilestone.title`, `status`, `weight`, `evidence_status`, `target_date`, `GoalMilestoneDependency` | Eligibility / Blocking | **Yes** | Changed hash (`True`) |
| `Project.name`, `goal_id`, `status`, `priority` | Attribution / Filtering | **Yes** | Changed hash (`True`) |
| `PlanningCapacitySettings` (all capacity, buffer, commitments, days off) | Scheduling | **Yes** | Changed hash (`True`) |
| `AuditEvent` / `MemoryAccessLog` volatile rows | Audit / Memory | **No** | Hash unchanged (`True`) |

---

## 8. Migration, Concurrency & Test Results

- **Migration `0012_phase6d1_1_remediation`:** Upgrade `0011 -> 0012`, downgrade `0012 -> 0011`, and re-upgrade `0011 -> 0012` verified on PostgreSQL 16.
- **Tests & Probes Executed:**
  - Adversarial PG 16 probes (`audit_6d11_probe.py`, `audit_6d11_m01_l02.py`): exit `0` — reproduced `6D11-H01` (`K_delete_goal_ok=FAILED_INTEGRITY`).
  - Ruff (`.\.venv\Scripts\ruff.exe check app ../tests/backend ../tests/integration ../tests/evaluation`): `All checks passed!`, exit `0`.
  - Mypy (`.\.venv\Scripts\mypy.exe app ../tests/evaluation`): `Success: no issues found in 80 source files`, exit `0`.
  - Unit tests (`test_phase6d1_planning.py` + `test_phase6d1_1_remediation.py`): `10 passed, 1 warning in 1.84s`, exit `0`.
  - PG 16 integration (`test_pg_phase6d1_planning.py` + `test_pg_phase6d1_1_remediation.py`): `4 passed, 6 warnings in 32.34s`, exit `0`.

---

## 9. Final Verdict

**PASS WITH CONDITIONS** — Remediate `6D11-H01` (deferred constraint trigger so `DELETE FROM goals` cascades cleanly) and add a `DELETE FROM goals` regression test before accepting Phase 6D.1 or starting Phase 6D.2.

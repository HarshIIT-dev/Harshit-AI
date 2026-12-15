# PAIOS Phase 6D.1 — Independent Engineering, Security & Scheduling Audit

**Audit Date:** 2026-12-15  
**Scope:** Audit-only independent review of Phase 6D.1 (Planning Foundation and Deterministic Scheduling)  
**Git Commit Audited:** `425f299` *(plus uncommitted Phase 6D.1 working-tree changes)*  
**Verdict:** **PASS WITH CONDITIONS** *(0 Critical, 0 High, 1 Medium, 3 Low)*  
**Acceptance Recommendation:** **Not yet ready for final acceptance** — remediate `6D1-M01` (Pass-1 soft-cap displacement of `must_do` / high-priority tasks) before accepting Phase 6D.1 or starting Phase 6D.2.

---

## 1. Executive Summary

Phase 6D.1 establishes a clean, deterministic, read-only planning foundation with strong PostgreSQL 16 composite owner foreign keys, strict effort-estimate bounds (`NaN`/`Infinity`/`<=0`/`>500` rejected at both Pydantic and PostgreSQL check-constraint layers), unconfigured-capacity fail-closed behavior (`capacity_configured=False`), and deterministic 7-factor scoring.

However, independent adversarial probing on PostgreSQL 16 reproduced **one Medium scheduling defect (`6D1-M01`)** where Pass 1 of the two-pass cross-domain balancer allows a low-priority `optional` task in Domain B to consume remaining capacity and displace a `critical` hard-deadline `must_do` task in Domain A. Three **Low** architectural/edge-case observations (`6D1-L01`–`6D1-L03`) are also documented.

---

## 2. Files and Functions Inspected

- [models.py](file:///d:/Harshit%20AI/backend/app/db/models.py): `Task`, `TaskGoalLink`, `PlanningCapacitySettings`, `PlanningPlan`, `PlanningPlanItem`
- [0011_phase6d_planning.py](file:///d:/Harshit%20AI/backend/alembic/versions/0011_phase6d_planning.py): `upgrade()`, `downgrade()`
- [planning.py](file:///d:/Harshit%20AI/backend/app/schemas/planning.py): `validate_effort_hours()`, `CapacitySettingsInput`, `ScoreBreakdown`, `DeterministicPlanResult`
- [planning_context.py](file:///d:/Harshit%20AI/backend/app/services/planning_context.py): `validate_task_associations()`, `_compute_source_state_hash()`, `build_planning_context()`
- [planning_scoring.py](file:///d:/Harshit%20AI/backend/app/services/planning_scoring.py): `evaluate_task_eligibility()`, `score_planning_candidates()`, `build_candidate_explanation()`
- [planning_scheduler.py](file:///d:/Harshit%20AI/backend/app/services/planning_scheduler.py): `_build_day_windows()`, `_initial_target_bucket()`, `schedule_plan()`
- [tasks.py](file:///d:/Harshit%20AI/backend/app/api/v1/tasks.py): `create_task()`, `update_task()`
- [test_phase6d1_planning.py](file:///d:/Harshit%20AI/tests/backend/test_phase6d1_planning.py) and [test_pg_phase6d1_planning.py](file:///d:/Harshit%20AI/tests/integration/test_pg_phase6d1_planning.py)

---

## 3. Findings with Evidence & Severity

### Critical / High
- None.

### Medium

#### `6D1-M01` — Low-Priority Task Can Displace High-Priority `must_do` Task Under Soft Cross-Domain Balancing
- **Location:** [planning_scheduler.py](file:///d:/Harshit%20AI/backend/app/services/planning_scheduler.py#L208-L225) (`schedule_plan()`)
- **Reproduction Scenario:**
  - `total_net = 10.0h` (single day, `buffer_ratio = 0.0`, `max_domain_share_ratio = 0.60` -> `6.0h` soft target).
  - Career (`g_a1`): two `critical`, `is_hard_deadline=True` tasks (`4.0h` each, `must_do`).
  - Projects (`g_a2`): one `low` priority task (`5.0h`, `optional`).
- **Actual Behavior:** In Pass 1, Career Task 1 (`4.0h`) is scheduled (`40%`). Career Task 2 (`4.0h`) projects `80% > 60%` and is placed in `soft_deferred`. Pass 1 then continues and schedules the `low` priority Projects task (`5.0h`, `50% <= 60%`), leaving `1.0h` remaining. In Pass 2, Career Task 2 (`4.0h`) cannot fit in `1.0h` and becomes **`deferred`**, while the `low` priority `optional` task is scheduled (`AUDIT_6D1_PROBE_OK ... disp_bug=True hi2_bucket=deferred lo_bucket=optional`).
- **Expected Behavior:** A `low`/`optional` task must not silently displace a substantially higher-priority `critical`/`must_do` task solely because of a soft domain-balancing preference.
- **Impact:** Violates user intent and deadline/priority ordering in multi-domain plans when soft-deferred `must_do` work is crowded out by low-priority Pass-1 filler.
- **Recommended Remediation (not implemented):** Restrict Pass-1 soft deferral so `must_do` (or hard-deadline) tasks are not displaced by lower-bucket (`optional` / `should_do`) tasks, or reserve capacity for deferred `must_do` tasks before admitting lower-priority domains in Pass 1.

### Low

#### `6D1-L01` — `Task.milestone_id` Goal-Match Enforced at Service Layer, Not DB Trigger
- **Location:** [models.py](file:///d:/Harshit%20AI/backend/app/db/models.py#L218-L224), [0011_phase6d_planning.py](file:///d:/Harshit%20AI/backend/alembic/versions/0011_phase6d_planning.py#L64-L74), [planning_context.py](file:///d:/Harshit%20AI/backend/app/services/planning_context.py#L120-L157)
- **Reproduction & Behavior:** `fk_tasks_milestone_user` enforces `(milestone_id, user_id) -> goal_milestones(id, user_id)` (same-owner), not that `milestone.goal_id` matches `tasks.goal_id`, `projects.goal_id`, or `task_goal_links.goal_id`. Service-layer `validate_task_associations()` rejects cross-goal links (`unrelated_rejected_svc=True`), and `build_planning_context()` fails closed (`INVALID_CROSS_GOAL_MILESTONE` -> `blocked`), but raw SQL/ORM writes bypassing `validate_task_associations()` can persist an invalid same-user cross-goal `milestone_id`.
- **Recommended Remediation:** Ensure Phase 6D.2 task create/update APIs call `validate_task_associations()`, and optionally enforce a PostgreSQL trigger if DB-level cross-goal rejection is desired.

#### `6D1-L02` — `parallel_prep_allowed` Lacks Preparatory-Role Guard
- **Location:** [models.py](file:///d:/Harshit%20AI/backend/app/db/models.py#L199-L201), [planning_scoring.py](file:///d:/Harshit%20AI/backend/app/services/planning_scoring.py#L42-L56)
- **Actual vs. Expected Behavior:** `evaluate_task_eligibility()` correctly blocks `MILESTONE_BLOCKED` and `CIRCULAR_DEPENDENCY` even when `parallel_prep_allowed=True`. However, when an upstream prerequisite milestone is incomplete (`pending`/`in_progress`), `parallel_prep_allowed=True` allows the task through as `is_parallel_prep=True` without verifying a separate `task_kind='preparatory'` attribute.
- **Recommended Remediation:** Add an explicit `task_kind` / `is_preparatory` distinction or UI confirmation warning before setting `parallel_prep_allowed=True` in Phase 6D.2.

#### `6D1-L03` — `Goal.updated_at` and Titles Omitted from `source_state_hash`
- **Location:** [planning_context.py](file:///d:/Harshit%20AI/backend/app/services/planning_context.py#L170-L243)
- **Actual vs. Expected Behavior:** `_compute_source_state_hash()` hashes `Goal.version`, `priority`, `status`, `target_date`, `category`, tasks, links, milestones, dependencies, and capacity settings, but omits `Goal.updated_at` (used for `days_since_activity` -> `goal_health_and_neglect` and `neglected_goals`) and entity titles (used in `explanation`).
- **Recommended Remediation:** Include `g.updated_at.isoformat()` (or `days_since_activity`) in `_compute_source_state_hash()`.

---

## 4. Explicit Answers to Critical Audit Areas (A–I)

- **A. Ownership & Task-Goal-Milestone Integrity:** Cross-user `TaskGoalLink`, duplicate `TaskGoalLink`, and cross-user `Task.milestone_id` are all rejected by PostgreSQL 16 composite FKs/unique constraints. Multi-goal tasks are deduplicated and counted once (`sum == 1`). Same-user cross-goal `milestone_id` is rejected by `validate_task_associations()` and fails closed in `build_planning_context()`, though not blocked by a DB trigger (`6D1-L01`).
- **B. `parallel_prep_allowed` & Dependency Safety:** `MILESTONE_BLOCKED`, `CIRCULAR_DEPENDENCY`, and `INVALID_CROSS_GOAL_MILESTONE` always block regardless of priority score or `parallel_prep_allowed`. Open prerequisites are bypassed only when `parallel_prep_allowed=True` (`6D1-L02`).
- **C. Effort-Estimate Validation:** `NULL` remains `NULL` and stays unscheduled in `missing_information`. `NaN`, `Infinity`, `-Infinity`, `0`, `-1`, and `500.1` are rejected by both `validate_effort_hours()` and PostgreSQL check constraint `task_effort_positive_bounded`.
- **D. Capacity & Scheduling Arithmetic:** Verified `net_capacity = max(0, base_hours * (1 - buffer_ratio) - existing_commitments)`, zero-capacity days (`net=0.0`, `scheduled=0.0`, `overcommitted=True`), weekly caps, `day_off_dates`, and `capacity_configured=False` when unconfigured (no invented defaults).
- **E. Soft Cross-Domain Balancing:** Confirmed `>60%` domain share is permitted when capacity would otherwise go unused (`exceeded_soft_cap_for_utilization=True`) and Pass 2 never violates capacity/dependency limits, **but** Pass 1 can displace a `must_do` task in favor of a lower-priority task (`6D1-M01`).
- **F. Scoring & Prioritization:** All 7 weights sum to `1.0` (`0.25+0.20+0.15+0.15+0.10+0.10+0.05 = 1.00`), versioned as `"6d.1.v1"`, normalized `[0..1]`, deterministic tie-breaking, and explanations match computed factor contributions.
- **G. Source-State Hash:** Changes on task/goal/milestone/dependency/capacity mutations and stays stable across repeated runs and volatile metadata; omits `Goal.updated_at` (`6D1-L03`).
- **H. Read-Only & Transaction Safety:** Verified zero mutations to `AuditEvent` (`audit_before == audit_after`) and `MemoryAccessLog` (`memlog_before == memlog_after`), zero LLM calls, and strict owner isolation on PostgreSQL 16.
- **I. Migration & Regression Safety:** Migration `0011_phase6d_planning` cleanly upgrades from `0010_phase6b1_audit_remediation`, downgrades to `0010`, and re-upgrades on PostgreSQL 16.

---

## 5. Tests & Probes Executed During This Audit

| Check | Command | Result | Exit Code |
| :--- | :--- | :--- | :---: |
| 1. 15-Scenario Adversarial PG 16 Probe | `backend\.venv\Scripts\python.exe "...\scratch\audit_6d1_probe.py"` (`paios_test`, rolled back) | All 15 probes executed; reproduced `disp_bug=True` (`6D1-M01`) | `0` |
| 2. Ruff lint | `.\.venv\Scripts\ruff.exe check app ../tests/backend ../tests/integration ../tests/evaluation` | `All checks passed!` | `0` |
| 3. Mypy typecheck | `.\.venv\Scripts\mypy.exe app ../tests/evaluation` | `Success: no issues found in 80 source files` | `0` |
| 4. Phase 6D.1 unit tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend/test_phase6d1_planning.py -v` | `6 passed, 1 warning in 1.09s` | `0` |
| 5. PG 16 Phase 6D.1 integration | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration/test_pg_phase6d1_planning.py -v` | `2 passed, 4 warnings in 18.28s` | `0` |

---

## 6. Residual Risks & Final Verdict

- **Verdict:** **PASS WITH CONDITIONS**
- **Recommendation:** Remediate `6D1-M01` (preventing lower-priority Pass-1 tasks from displacing soft-deferred `must_do` tasks) and add a regression test before formal human acceptance and before starting Phase 6D.2.

# PAIOS — Phase 6D.0: Deterministic Planning & Prioritization Algorithm

**Status:** Design Only (Phase 6D.0)

---

## 1. Eligibility & Dependency Readiness Gate (Hard Constraints)

Before scoring or scheduling, every active/pending `Task` (and unlinked actionable `GoalMilestone` if surfaced) passes a deterministic gate:

1. **Owner & Active Scope:** `user_id == current_user.id`; `status IN ('pending', 'in_progress')`. Tasks under `archived`/`completed` goals or projects are excluded unless explicitly overridden.
2. **Dependency Readiness (Reuses Phase 6B):**
   - If `task.milestone_id` is set, inspect `get_milestone_dependency_graph(db, user_id, goal_id)`:
     - **Circular Dependency Detected:** `BLOCKED` (`reason="CIRCULAR_DEPENDENCY"`).
     - **Unmet Prerequisite Milestone** (`prereq.status != 'completed'`):
       - If `task.parallel_prep_allowed` is `False` -> **`BLOCKED`** (`reason="UNMET_PREREQUISITE_MILESTONE"`, lists prerequisite IDs/titles).
       - If `task.parallel_prep_allowed` is `True` -> eligible with `dependency_readiness = 0.5` and explicit `"parallel_prep"` notice.
     - **Milestone Status `'blocked'`:** **`BLOCKED`** (`reason="MILESTONE_BLOCKED"`).
     - **All Prerequisites Complete:** `dependency_readiness = 1.0`.
3. **Hard vs. Soft Constraints:**
   - **Hard Constraints (never overridden by priority score):** Owner isolation, blocked-dependency gate, daily/weekly capacity ceiling (after buffer), `day_off_dates_json`, and existing fixed commitments.
   - **Soft Preferences (influence score/tie-breaking):** Preferred domain focus, energy/quiet-hour alignment, cross-domain balance cap (`max_domain_share_ratio`), and user-pinned items.

---

## 2. Normalized Priority Scoring Model (`0.0 – 100.0`)

Every eligible (and blocked, for diagnostic visibility) item receives a deterministic score from **7 normalized factors**, each strictly bounded to `[0.0, 1.0]`:

| Factor | Weight | Range & Deterministic Definition | Missing-Data Rule |
| :--- | :---: | :--- | :--- |
| `deadline_urgency` ($U$) | **0.25** | Overdue (`days < 0`) = `1.0`; `0d` = `0.95`; `1–2d` = `0.85`; `3–7d` = `0.65`; `8–14d` = `0.40`; `>14d` = `0.15`. Hard deadline (`is_hard_deadline=True` or milestone/assessment deadline) adds `+0.10` clamped to `1.0`. | No due date & no milestone/goal target date -> `0.10` + `missing_information` entry. |
| `goal_importance` ($G$) | **0.20** | Mapped from linked `Goal.priority`: `critical=1.0`, `high=0.75`, `medium=0.50`, `low=0.25`. Multi-goal tasks take `max(linked_goals)` + `0.10` multi-goal bonus (clamped `1.0`). | Unlinked task -> `0.25` (baseline). |
| `task_importance` ($T$) | **0.15** | Mapped from `Task.priority`: `critical=1.0`, `high=0.75`, `medium=0.50`, `low=0.25`. | Always present (DB NOT NULL). |
| `blocking_impact` ($B$) | **0.15** | `min(1.0, downstream_unblocked_count / 3.0)` from `GoalMilestoneDependency` reverse edges (how many downstream milestones/tasks this unblocks). | No downstream dependents -> `0.0`. |
| `goal_health_and_neglect` ($N$) | **0.10** | Uses `compute_goal_health()` + days since last progress/task completion on active goal: `at_risk`/`behind` or `>14 days` inactive = `1.0`; `7–14 days` = `0.60`; `on_track` = `0.25`. | Unlinked task -> `0.0`. |
| `domain_and_alignment` ($A$) | **0.10** | `1.0` if matches requested `scope_goal_id` or `scope_domain`; `0.60` if classified primary domain in `cross_domain`; `0.20` if `unclassified`. | `unclassified` -> `0.20`. |
| `effort_fit` ($E$) | **0.05** | Prefers right-sized executable chunks when remaining daily capacity is tight: `1.0` if `est <= remaining_cap * 0.5`; `0.60` if `est <= remaining_cap`; `0.20` if `est > remaining_cap`. | `est is None` -> `0.50` neutral + `MISSING_EFFORT_ESTIMATE` flag. |

$$\text{PriorityScore} = 100 \times \left(0.25U + 0.20G + 0.15T + 0.15B + 0.10N + 0.10A + 0.05E\right)$$

**Deterministic Tie-Breaking:** `(priority_score DESC, is_hard_deadline DESC, effective_due_date ASC NULLS LAST, created_at ASC, str(task_id) ASC)`.

**Conflict Resolution:**
- If `Task.priority = "low"` but `is_hard_deadline = True` and due today (`U = 1.0`), urgency raises it for review, **but** a `BLOCKED` dependency gate still prevents scheduling regardless of score.
- If a task has conflicting `goal_id` and `project_id` domains (Phase 6C rule), it is classified `unclassified` (`A = 0.20`) and excluded from single-domain plans.

---

## 3. Deterministic Bucket Definitions

| Bucket | Deterministic Rule |
| :--- | :--- |
| **`blocked`** | Fails Dependency Readiness Gate (unmet prerequisite milestone without `parallel_prep_allowed`, blocked milestone, or DAG cycle). **Never scheduled**, even if score is `90+`. |
| **`must_do`** | Not blocked AND fits within net capacity AND (`is_hard_deadline` with `days_to_due <= 1` OR `overdue` OR `priority_score >= 75.0` within top critical slots). |
| **`should_do`** | Not blocked AND fits within net capacity AND `50.0 <= priority_score < 75.0` (or `>= 75.0` overflow into next available day in weekly plan). |
| **`optional`** | Not blocked AND fits within remaining slack capacity AND `priority_score < 50.0`. |
| **`deferred`** | Not blocked, but cannot fit within net capacity (or exceeds cross-domain soft cap while higher-priority domains need space). |

---

## 4. Capacity, Daily, and Weekly Scheduling

1. **Net Daily Capacity:**
   $$\text{NetCapacity}(d) = \max\left(0,\; \text{BaseHours}(d) \times (1 - \text{buffer\_ratio}) - \text{ExistingCommitments}(d)\right)$$
   - If `planning_capacity_settings` is unconfigured (`BaseHours(d) is None`), **do not invent working hours**: set `capacity_configured = false`, rank all items deterministically, and mark capacity allocation as `unbounded_estimate_warning` requiring user configuration.
   - Tasks with `estimated_effort_hours is None` cannot be reliably subtracted from capacity; they are flagged `MISSING_EFFORT_ESTIMATE` and optionally counted with an explicit conservative placeholder only if user opts in, otherwise placed in `missing_information` and not silently packed.
2. **Daily Plan (`daily`):** Greedy topological pass over ranked non-blocked items for `plan_date`, tracking cumulative scheduled hours against `NetCapacity(d)`, flagging `overcommitted = True` if `must_do` demand alone exceeds `NetCapacity(d)` (recommending specific lowest-impact `must_do`/`should_do` items to postpone).
3. **Weekly Plan (`weekly`):** 7-day bin-packing (`d_0 .. d_6`):
   - Reserves `buffer_ratio` per day and respects `day_off_dates_json`.
   - Places hard-deadline tasks on or before their deadline day (earliest feasible day if prerequisites exist).
   - Enforces `max_domain_share_ratio` across the week when `horizon == 'cross_domain'` unless only one domain has eligible work.
   - Surfaces **neglected goals** (active goals with `0` scheduled hours in the week and `>7 days` without progress).

---

## 5. Explainability & Plan Revision

- **Deterministic Explanation (`explanation_json`):** Every item records:
  1. `top_factors`: top 2–3 contributing factors with exact numeric contributions.
  2. `deadline_and_dependency_note`: exact due/target date, hard vs soft, and prerequisite status.
  3. `comparison_note`: why it outranked or ranked below adjacent items (e.g., `"+18.5 pts over Task B due to hard deadline in 1d and unblocking 2 milestones"`).
  4. `postponement_impact`: downstream milestones delayed or deadline breach risk if deferred.
  5. `assumptions`: missing estimates, unconfigured capacity, or `parallel_prep_allowed`.
  - **Zero fabricated confidence values:** `PriorityScore` is a transparent deterministic weighted sum, never presented as an AI probability.
- **Plan Revision:** When tasks/deadlines/priorities/availability change:
  - Compare `current_source_state_hash` vs `plan.source_state_hash`. If different, mark `is_stale = True` on read.
  - Generating a revision creates a **new** `PlanningPlan` (`plan_version + 1`, `supersedes_plan_id = old_id`, status `READY_FOR_REVIEW`), preserving `is_user_pinned` choices where still valid (not blocked/completed) and **never** silently mutating an `APPROVED` plan in place. When the new revision is approved, the prior `APPROVED` plan for the same `(user_id, horizon, start_date, end_date, scope)` atomically transitions to `SUPERSEDED` under `FOR UPDATE` row lock.

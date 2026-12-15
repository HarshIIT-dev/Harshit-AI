# PAIOS — Phase 6D.0: Data Model Design

**Status:** Design Only (Phase 6D.0 — no migrations created)  
**Baseline:** Alembic head `0010_phase6b1_audit_remediation`

---

## 1. Inspection of Existing Schema Gaps

Inspection of [models.py](file:///d:/Harshit%20AI/backend/app/db/models.py) confirms:

1. **`Task` (`tasks`):** Has `id`, `user_id`, `project_id`, `goal_id`, `title`, `description`, `status`, `priority`, `due_date`, `completed_at`.
   - **Gaps:** No `estimated_effort_hours`, no `milestone_id` link to `goal_milestones`, no `is_hard_deadline` flag (to distinguish hard deadlines from preferred target dates), and no `parallel_prep_allowed` flag for dependency-aware scheduling.
   - **Multi-Goal Support:** `Task` currently supports at most one direct `goal_id` plus one indirect `project.goal_id`. For v1, we add an optional `task_goal_links` association table (with composite `(task_id, user_id)` and `(goal_id, user_id)` FKs) **or** support primary `Task.goal_id` + `Task.project.goal_id` first and add `task_goal_links` in the Phase 6D migration so tasks genuinely contributing to multiple goals are represented cleanly without duplicating `tasks`.
2. **`GoalMilestone` (`goal_milestones`):** Already has `estimated_effort_hours: float | None`, `target_date: date | None`, `weight`, `status` (including `'blocked'`), `evidence_status`, and `GoalMilestoneDependency`. Sufficient as-is.
3. **`User` & `IdentityProfile`:** `IdentityProfile.constraints_json` allowlists `max_hours_per_week`, `quiet_hours`, `energy_budget`, `study_hours_per_week`, but lacks structured daily availability, buffer percentage, and recurring/fixed commitment blocks. We must **not** invent working hours silently.
4. **`ApprovalRequest` (`approval_requests`):** Strictly bound to `workflow_id`, `plan_step_id`, `capability`, `risk_class`, and `payload_hash` for Phase 3A/6E tool execution. Must **not** be overloaded for planning-only approvals.

---

## 2. Proposed Additive Schema Changes (Future Migration `0011_phase6d_planning`)

### 2.1 Additive Columns on `tasks` (All Nullable or Safe Defaults)

| Column | Type | Default / Nullable | Purpose |
| :--- | :--- | :--- | :--- |
| `milestone_id` | `Uuid(as_uuid=True)` | `NULL` (Composite FK `(milestone_id, user_id) -> goal_milestones(id, user_id)` `ON DELETE SET NULL`) | Links a task directly to a Phase 6B milestone for dependency-aware scheduling. |
| `estimated_effort_hours` | `Float` | `NULL` (`Check >= 0.0 AND <= 500.0`) | Explicit effort estimate; `NULL` triggers missing-estimate handling rather than silent invention. |
| `is_hard_deadline` | `Boolean` | `False` (`server_default="false"`) | Distinguishes hard deadlines (e.g., exam/interview) from preferred target dates. |
| `parallel_prep_allowed` | `Boolean` | `False` (`server_default="false"`) | Allows preparatory work before prerequisite milestone completion. |

*(Optional for multi-goal tasks)* **`task_goal_links`**: `(id, user_id, task_id, goal_id, contribution_weight, created_at)` with composite owner FKs `fk_task_goal_links_task_user` and `fk_task_goal_links_goal_user` and `UniqueConstraint("task_id", "goal_id")`.

### 2.2 New Table: `planning_capacity_settings`

One active row per user (`user_id` unique) storing explicit user-configured availability (never invented):

| Column | Type | Constraints | Purpose |
| :--- | :--- | :--- | :--- |
| `id` | `Uuid` | PK | Primary key |
| `user_id` | `Uuid` | FK `users.id` `ON DELETE CASCADE`, `UNIQUE` | Owner isolation |
| `timezone` | `String(64)` | NOT NULL, default `'UTC'` | Local day boundary for daily/weekly windows |
| `weekday_capacity_hours` | `Float` | `NULL` (`>= 0.0 AND <= 16.0`) | Available planning hours Mon–Fri (`NULL` = unconfigured) |
| `weekend_capacity_hours` | `Float` | `NULL` (`>= 0.0 AND <= 16.0`) | Available planning hours Sat–Sun (`NULL` = unconfigured) |
| `weekly_capacity_hours` | `Float` | `NULL` (`>= 0.0 AND <= 112.0`) | Explicit weekly cap |
| `buffer_ratio` | `Float` | NOT NULL, default `0.15` (`>= 0.0 AND <= 0.5`) | Protected buffer reserve (e.g., 15%) |
| `max_domain_share_ratio` | `Float` | NOT NULL, default `0.60` (`>= 0.25 AND <= 1.0`) | Soft cross-domain cap preventing one domain from consuming all time |
| `existing_commitments_hours_per_day` | `JSONType` | NOT NULL, default `{}` | Map of `YYYY-MM-DD` or weekday (`mon`..`sun`) -> committed hours |
| `day_off_dates_json` | `JSONType` | NOT NULL, default `[]` | Explicit non-working dates |
| `version` | `Integer` | NOT NULL, default `1` (`>= 1`) | Optimistic concurrency |
| `created_at` / `updated_at` | `DateTime(tz)` | NOT NULL | UTC timestamps |

### 2.3 New Table: `planning_plans`

Persistent plan snapshot with explicit lifecycle and staleness detection (modeled on `GoalProposal`):

| Column | Type | Constraints | Purpose |
| :--- | :--- | :--- | :--- |
| `id` | `Uuid` | PK | Plan ID |
| `user_id` | `Uuid` | FK `users.id` `ON DELETE CASCADE` | Owner isolation (`UniqueConstraint("id", "user_id")`) |
| `horizon` | `String(32)` | `IN ('daily', 'weekly', 'goal', 'domain', 'cross_domain')` | Planning horizon |
| `scope_domain` | `String(32)` | `NULL` (`IN ('career', 'learning', 'projects', 'personal')`) | Set when `horizon='domain'` |
| `scope_goal_id` | `Uuid` | `NULL`, composite FK `(scope_goal_id, user_id) -> goals(id, user_id)` `ON DELETE SET NULL` | Set when `horizon='goal'` |
| `start_date` / `end_date` | `Date` | NOT NULL (`end_date >= start_date`) | Plan window |
| `status` | `String(32)` | `IN ('DRAFT', 'READY_FOR_REVIEW', 'APPROVED', 'REJECTED', 'SUPERSEDED', 'EXPIRED')` | Lifecycle state |
| `plan_version` | `Integer` | NOT NULL, default `1` (`>= 1`) | Optimistic concurrency version |
| `supersedes_plan_id` | `Uuid` | `NULL`, self-FK `ON DELETE SET NULL` | Revision lineage |
| `source_state_hash` | `String(64)` | NOT NULL | SHA-256 of input tasks/goals/milestones/capacity for stale detection |
| `capacity_summary_json` | `JSONType` | NOT NULL, default `{}` | Available, committed, buffer, scheduled, remaining hours, overcommitment flag |
| `cross_domain_summary_json` | `JSONType` | NOT NULL, default `{}` | Hours & item counts per domain + neglected goals |
| `ai_advisory_json` | `JSONType` | `NULL` | Optional untrusted Gemini trade-offs/suggestions (`provenance_type='ai_inferred'`) |
| `missing_information_json` | `JSONType` | NOT NULL, default `[]` | Explicit gaps (missing estimates, unconfigured capacity, missing deadlines) |
| `approval_note` / `rejection_reason` | `Text` | `NULL` | Human decision rationale |
| `expires_at` | `DateTime(tz)` | NOT NULL | Window-bound expiration |
| `approved_at` / `rejected_at` | `DateTime(tz)` | `NULL` | Resolution timestamps |
| `created_at` / `updated_at` | `DateTime(tz)` | NOT NULL | UTC timestamps |

### 2.4 New Table: `planning_plan_items`

Normalized per-task/milestone allocation rows belonging to a `PlanningPlan`:

| Column | Type | Constraints | Purpose |
| :--- | :--- | :--- | :--- |
| `id` | `Uuid` | PK | Item ID |
| `plan_id` | `Uuid` | NOT NULL | Parent plan |
| `user_id` | `Uuid` | NOT NULL, composite FK `(plan_id, user_id) -> planning_plans(id, user_id)` `ON DELETE CASCADE` | Owner isolation |
| `task_id` | `Uuid` | `NULL`, composite FK `(task_id, user_id) -> tasks(id, user_id)` `ON DELETE SET NULL` | Target task |
| `milestone_id` | `Uuid` | `NULL`, composite FK `(milestone_id, user_id) -> goal_milestones(id, user_id)` `ON DELETE SET NULL` | Target milestone (if milestone-level) |
| `goal_id` | `Uuid` | `NULL` | Primary attributed goal |
| `domain` | `String(32)` | NOT NULL (`career`/`learning`/`projects`/`personal`/`unclassified`) | Deterministic Phase 6C domain |
| `scheduled_date` | `Date` | `NULL` | Assigned day (`NULL` if `deferred`/`blocked`/`optional` unscheduled) |
| `bucket` | `String(32)` | `IN ('must_do', 'should_do', 'optional', 'deferred', 'blocked')` | Deterministic action bucket |
| `rank_position` | `Integer` | NOT NULL (`>= 1`) | Deterministic total order |
| `priority_score` | `Float` | NOT NULL (`>= 0.0 AND <= 100.0`) | Deterministic composite score |
| `estimated_hours` | `Float` | `NULL` | Task/milestone estimate (`NULL` if unknown) |
| `is_user_pinned` | `Boolean` | NOT NULL, default `False` | Preserved across revisions when user explicitly pinned/approved |
| `score_breakdown_json` | `JSONType` | NOT NULL | Exact normalized factor values (`0..1`) & weights |
| `explanation_json` | `JSONType` | NOT NULL | Deterministic why-ranked, rank-comparison, postponement-impact, assumptions |
| `blocker_reasons_json` | `JSONType` | NOT NULL, default `[]` | Unmet dependencies, circular DAG, missing prerequisites |
| `created_at` | `DateTime(tz)` | NOT NULL | UTC timestamp |

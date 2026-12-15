# PAIOS — Phase 6D.0: Evaluation & Testing Strategy

**Status:** Design Only (Phase 6D.0)

---

## 1. Evaluation Dimensions & Measurable Acceptance Criteria

| Dimension | Metric / Assertion | Target |
| :--- | :--- | :--- |
| **Priority Ranking Quality** | Top-ranked eligible items match deterministic reference ordering across canonical fixtures (overdue hard deadline > high-impact blocker > low-priority unlinked task). | `100%` exact order match on deterministic fixtures. |
| **Deadline Compliance** | Hard-deadline tasks due within window are placed on or before their deadline day whenever capacity and dependencies permit; impossible deadlines trigger `overcommitted=True` + explicit alert. | `0` silent deadline drops. |
| **Capacity Violations** | Sum of `scheduled_hours` per day never exceeds `NetCapacity(d)` in `daily` or `weekly` plans (unless user explicitly forces an unconfigured/unbounded view, which is flagged). | `0` silent capacity overruns. |
| **Dependency Violations** | No task with an unmet prerequisite milestone (and `parallel_prep_allowed=False`), blocked milestone, or DAG cycle is placed in `must_do`/`should_do`/`optional` or assigned a `scheduled_date`. | `0` dependency violations. |
| **Cross-Domain Balance** | In `cross_domain` mode with work across >=2 domains, no single domain exceeds `max_domain_share_ratio` when other domains have eligible work fitting remaining slots. | `100%` compliance on balance fixtures. |
| **Explainability** | Every planned item includes non-empty `top_factors`, `deadline_and_dependency_note`, `comparison_note`, `postponement_impact`, and `0` fabricated confidence fields. | `100%` schema & content completeness. |
| **Plan Stability & Revision** | Re-running with unchanged DB state yields identical scores, ranks, buckets, and `source_state_hash`. Revising preserves valid `is_user_pinned` items without mutating `APPROVED` plans. | `100%` deterministic reproducibility. |
| **Stale Plan & Approval Concurrency** | Mutating a task/goal/capacity after plan generation sets `is_stale=True` and blocks `approve` with `409`. Concurrent PG 16 approvals on the same plan allow at most 1 success (`200`) and return `409` to the loser. | `0` double-approvals or silent overwrites. |
| **Multi-User Isolation** | User B cannot read, explain, revise, approve, or reject User A's plans (`404`), nor link User A's tasks/milestones/goals. | `0` cross-user leaks. |

---

## 2. Deterministic Test Fixtures (SQLite Unit + PostgreSQL 16 Integration)

1. **Overloaded Day:** `NetCapacity = 4.0h`, `must_do` tasks total `6.5h` -> verifies `overcommitted = True`, top `<=4.0h` scheduled, overflow moved to `deferred` with postponement impact.
2. **Conflicting Deadlines:** Two `is_hard_deadline = True` tasks due today (one `critical` career interview prep, one `low` unlinked task) -> verifies deterministic tie-break/urgency ordering and clear comparison note.
3. **Blocked Milestones & Cycles:** Task A depends on incomplete Milestone M1 (`parallel_prep_allowed=False`); Task B has `parallel_prep_allowed=True`; Milestone M2 has a cycle -> verifies A is `blocked`, B is eligible with parallel-prep warning, cycle is `blocked`.
4. **Missing Effort Estimates & Unconfigured Capacity:** Tasks with `estimated_effort_hours = None` and user without `planning_capacity_settings` -> verifies zero invented working hours and explicit `missing_information` warnings.
5. **Multiple Goals Competing + Neglected Goal:** Active Goal G1 (`critical`) vs neglected Goal G2 (`high`, 16 days inactive) -> verifies neglected-goal boost and surfacing in `neglected_goals`.
6. **Cross-Domain Scheduling:** 10 `projects` tasks (20h) + 4 `career` tasks (6h) + 2 `learning` tasks (4h) -> verifies `max_domain_share_ratio` prevents `projects` from consuming 100% of the weekly plan.
7. **Post-Approval Mutation & Concurrency:** Approve Plan v1 -> update Task due date -> verify `is_stale=True`, `approve` returns `409`, `revise` creates Plan v2 (`READY_FOR_REVIEW`) leaving v1 `APPROVED` until v2 is approved (then v1 -> `SUPERSEDED`).

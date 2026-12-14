# PAIOS Phase 6B — Independent Security, Correctness & Reliability Audit

**Audit Date:** 2026-12-14  
**Scope:** Phase 6B (Goal Intelligence Engine) — read-only independent audit  
**Verdict:** **PASS** (0 Critical / High / Medium findings; 5 Low non-blocking observations)

---

## 1. Executive Verdict

The Phase 6B Goal Intelligence Engine implementation is **approved for human acceptance review (`PASS`)**.

- **Ownership & tenant isolation:** Every Goal Intelligence API route enforces authenticated `get_current_user` ownership, and PostgreSQL 16 enforces composite foreign keys (`fk_goal_dep_milestone_owner`, `fk_goal_dep_prereq_owner`, `fk_goal_proposals_goal_user`) preventing cross-user and cross-goal references at the database layer.
- **Proposal lifecycle & concurrency:** `approve_and_apply_proposal` executes inside a single transaction using PostgreSQL `SELECT ... FOR UPDATE` row locking on both `Goal` and `GoalProposal`, optimistic version checks (`proposal_version`, `goal_version_at_creation`), expiry checks, and DAG re-validation before inserting `GoalMilestone` and `GoalMilestoneDependency` rows. Four-way concurrent approval tests against PostgreSQL 16 confirm exactly 1 winner and 3 `409 Conflict` rejections.
- **Untrusted AI handling & determinism:** Gemini/mock proposals are strictly validated with Pydantic (`extra="forbid"`), bounded (`MAX_PROPOSED_MILESTONES = 12`, `MAX_MILESTONE_NESTING_DEPTH = 2`), checked with Kahn's topological sort (`validate_dependency_dag`), and never auto-applied. Goal progress and health (`COMPLETED > OVERDUE > BLOCKED > AT_RISK > NEEDS_INFORMATION > HEALTHY`) are computed deterministically from persisted database state.
- **Verification:** All 7 sequential verification suites (Ruff, Mypy, Phase 6B unit tests, PostgreSQL 16 integration suite, full backend unit suite, memory evaluation suite, and frontend typecheck/Vitest/Vite build) exited with code `0` and zero failures.

---

## 2. Files Inspected

- `backend/app/services/goal_intelligence.py`
- `backend/app/services/goal_progress.py`
- `backend/app/schemas/goal_intelligence.py`
- `backend/app/api/v1/goals.py`
- `backend/alembic/versions/0009_phase6b_goal_intelligence.py`
- `frontend/src/pages/GoalsPage.tsx`
- `tests/integration/test_pg_phase6b_goal_intelligence.py`

---

## 3. Proposal Lifecycle & Transactional Correctness

- **State & Version Guards (`backend/app/services/goal_intelligence.py:318-460`):**
  - `approve_and_apply_proposal` locks `Goal` and `GoalProposal` via `with_for_update()` on PostgreSQL.
  - Rejects mismatched `expected_proposal_version`, any status other than `READY_FOR_REVIEW`, expired proposals (`expires_at <= now`), and stale goal state (`goal.version != proposal_row.goal_version_at_creation`) with `GoalProposalConflictError` (mapped to HTTP `409`).
  - Re-validates the dependency graph via `validate_dependency_dag` prior to inserting `GoalMilestone` and `GoalMilestoneDependency` records.
  - Marks the proposal `APPLIED`, increments `proposal_version`, recomputes deterministic `goal.progress`, and logs `goal_proposal.applied` in the same transaction.
- **Rejection (`backend/app/services/goal_intelligence.py:463-505`):**
  - Validates ownership, `expected_proposal_version`, and `READY_FOR_REVIEW` status, transitions to `REJECTED`, increments `proposal_version`, and logs `goal_proposal.rejected`.

---

## 4. Security, Ownership Isolation & Untrusted AI Boundaries

- **Strict Schemas (`backend/app/schemas/goal_intelligence.py:37-100`):**
  - `StrictGoalModel` sets `ConfigDict(extra="forbid")`.
  - `SuccessCriterion` enforces type-specific invariants (`numeric`/`count` require `target_value > 0` and non-empty `unit`; `date` requires `target_date`; `evidence` requires `required_evidence`).
  - `ProposedMilestone` bounds `position` (`0..100`), `weight` (`0.0..100.0`), `success_criteria` (`1..5`), `evidence_requirements` (`<=5`), `estimated_effort_hours` (`>0..2000`), and `depends_on` (`<=10`).
- **Evidence Gating (`backend/app/services/goal_intelligence.py:415-417, 508-622`):**
  - Applied milestones with `evidence_requirements` or an `evidence` criterion initialize with `evidence_status="awaiting_evidence"` and `provenance_type="user_confirmed"`.
  - `update_milestone_status` blocks marking a milestone `completed` while `evidence_status == "awaiting_evidence"` or while any prerequisite in `GoalMilestoneDependency` has `status != "completed"`. Completing a milestone promotes `ready_for_review` to `verified`.

---

## 5. Dependency Graph, Progress & Health Determinism

- **DAG Validation (`backend/app/services/goal_progress.py:28-77`):**
  - `validate_dependency_dag` rejects duplicate milestone IDs, unknown nodes, self-dependencies, duplicate edges, and cycles via Kahn's algorithm.
- **Progress Formula (`backend/app/services/goal_progress.py:158-265`):**
  - Goals with zero non-skipped milestones or zero total positive weight return `measurable=False`, `progress_state="not_yet_measurable"`, `completion_percentage=None`.
  - Weighted completion: `completed=1.0 * weight`, `in_progress (ready_for_review|verified)=0.5 * weight`, `in_progress (unverified)=0.25 * weight`, `pending|blocked=0.0 * weight`.
- **Health Precedence (`backend/app/services/goal_progress.py:268-402`):**
  - Strictly ordered: `COMPLETED > OVERDUE > BLOCKED > AT_RISK > NEEDS_INFORMATION > HEALTHY`, returning explicit `underlying_facts` and `affected_milestone_ids`.

---

## 6. Migration & PostgreSQL 16 Schema Review

- **Migration `0009_phase6b_goal_intelligence.py`:**
  - Adds `goals.version` (`server_default="1"`, check `goal_version_positive`: `version >= 1`).
  - Extends `goal_milestones` with `parent_milestone_id`, `weight >= 0.0`, `success_criteria_json`, `evidence_status` check constraint, `evidence_json`, `estimated_effort_hours`, `provenance_type`, and composite unique constraints `uq_goal_milestones_id_user` and `uq_goal_milestones_id_goal_user`.
  - Creates `goal_milestone_dependencies` with `goal_milestone_no_self_dep`, `uq_goal_milestone_dep_pair`, and composite FKs `fk_goal_dep_milestone_owner` and `fk_goal_dep_prereq_owner`.
  - Creates `goal_proposals` with status/version check constraints and `fk_goal_proposals_goal_user`.
  - `downgrade()` cleanly reverts all tables, indexes, constraints, and columns to `0008_phase5d_memory_fts` (verified against PostgreSQL 16 in `test_pg_phase6b_migration_downgrade_and_reupgrade`).

---

## 7. Findings Summary (Non-Blocking Low Observations)

| ID | Severity | Location | Finding |
| :--- | :--- | :--- | :--- |
| **6B-L01** | **Low** | `backend/app/services/goal_intelligence.py:360-365`<br>`backend/app/api/v1/goals.py:282-284` | `approve_and_apply_proposal` sets `proposal_row.status = "EXPIRED"` and flushes before raising `GoalProposalConflictError`, but `approve_proposal_endpoint` calls `db.rollback()`, reverting the DB `status` column back to `READY_FOR_REVIEW`. Mitigated because `_to_proposal_response` computes expiry dynamically and `approve_and_apply_proposal` re-checks `expires_at <= now`. |
| **6B-L02** | **Low** | `backend/app/services/goal_intelligence.py:463-505, 551-622` | `reject_goal_proposal` and `update_milestone_status` do not acquire PostgreSQL `with_for_update()` row locks (unlike `approve_and_apply_proposal`), and `update_milestone_status` does not explicitly reject transitions when the parent `Goal.status == "archived"`. |
| **6B-L03** | **Low** | `backend/app/services/goal_intelligence.py:508-548` | `submit_milestone_evidence` does not block submitting new evidence on milestones already in `completed` or `skipped` status (or on `archived` goals). |
| **6B-L04** | **Low** | `backend/alembic/versions/0009_phase6b_goal_intelligence.py:45` | `goal_milestones.parent_milestone_id` has no database-level self-referential foreign key constraint; parent-child integrity relies on application validation during proposal creation/application. |
| **6B-L05** | **Low** | `frontend/src/pages/GoalsPage.tsx:337-345` | The Goal CRUD form still exposes a manual `progress` range slider (`id="goal-progress"`), which calls `PATCH /api/v1/goals/{id}` (incrementing `goal.version` and marking `READY_FOR_REVIEW` proposals stale) and can temporarily diverge from `compute_goal_progress` until the next milestone update. |

---

## 8. Verification Evidence (Sequential Execution)

| Suite | Command | Result | Exit Code |
| :--- | :--- | :--- | :--- |
| Ruff lint | `.\.venv\Scripts\ruff.exe check app ../tests/backend ../tests/integration ../tests/evaluation` | `All checks passed!` | `0` |
| Mypy typecheck | `.\.venv\Scripts\mypy.exe app ../tests/evaluation` | `Success: no issues found in 71 source files` | `0` |
| Phase 6B unit tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend/test_phase6b_goal_intelligence.py -v` | `3 passed` (1.64s) | `0` |
| PostgreSQL 16 integration | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration -q` | `27 passed` (3m24s) | `0` |
| Full backend unit suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend -q` | `92 passed, 2 skipped` (live Gemini opt-in tests) (1m26s) | `0` |
| Memory evaluation suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/evaluation/memory -q` | `11 passed, 1 skipped` (live Gemini curation test) (53s) | `0` |
| Frontend checks | `npm run typecheck; npm test -- --run; npm run build` | `tsc` clean; `4 test files, 14 tests passed`; Vite build `dist/index.html` + bundle succeeded | `0` |

---

## 9. Remaining Risks & Prioritized Recommendations

1. **P2 (Optional cleanup — 6B-L01):** Persist `EXPIRED` status in a separate state transition or commit before returning `409` if auditability of DB-level `EXPIRED` rows is desired.
2. **P2 (Optional hardening — 6B-L02/L03):** Add `with_for_update()` on PostgreSQL to `reject_goal_proposal` and `update_milestone_status`, and guard `submit_milestone_evidence` / `update_milestone_status` against `archived` goals or `skipped` milestones.
3. **P3 (Optional UX polish — 6B-L05):** Disable or hide the manual `progress` slider on `GoalsPage` when `goalProgress?.measurable` is `true` so users do not inadvertently bump `goal.version` and stale-out pending proposals.
4. **P3 (Optional schema hardening — 6B-L04):** Consider adding a nullable composite self-FK on `(parent_milestone_id, goal_id, user_id)` in a future migration if nested milestones are edited outside proposals.

# PAIOS Phase 6B.1 — Independent Audit Remediation

**Date:** 2026-12-14  
**Scope:** Remediation of all five LOW-severity findings (`6B-L01` through `6B-L05`) from [PHASE_6B_INDEPENDENT_AUDIT.md](PHASE_6B_INDEPENDENT_AUDIT.md)  
**Status:** Implemented & Verified (awaiting human review before Phase 6C)

---

## 1. Summary of Findings Remediated

| Finding | Summary | Resolution |
| :--- | :--- | :--- |
| **6B-L01** | Proposal expiry transition rolled back on `409 Conflict` | Expiry transition (`status="EXPIRED"`, `proposal_version += 1`, `goal_proposal.expired` audit event) is committed before raising `GoalProposalConflictError` (before any milestone writes occur); repeated approvals of an `EXPIRED` proposal consistently return `409` `"Goal proposal has expired."`. |
| **6B-L02** | `reject_goal_proposal` and `update_milestone_status` lacked PostgreSQL row locks & archived-goal checks | Added PostgreSQL `SELECT ... FOR UPDATE` row locking on `Goal`, `GoalProposal`, `GoalMilestone`, and prerequisite `GoalMilestone` rows; rejected mutations on `archived` goals (`409`); added optional `expected_goal_version` optimistic concurrency to `MilestoneStatusUpdateRequest`. |
| **6B-L03** | `submit_milestone_evidence` allowed evidence on `completed` / `skipped` milestones | Defined explicit append-only evidence lifecycle: allowed on `pending`, `in_progress`, and `blocked` (never auto-completes); rejected (`409`) on `completed`, `skipped`, or `archived` goals; protected by PostgreSQL `with_for_update()`. |
| **6B-L04** | `goal_milestones.parent_milestone_id` lacked DB-level FK/check constraints | Added Alembic migration `0010_phase6b1_audit_remediation` with pre-flight integrity checks, `goal_milestone_no_self_parent` check constraint, and `fk_goal_milestones_parent_owner` composite FK `(parent_milestone_id, goal_id, user_id) -> goal_milestones(id, goal_id, user_id)` (`ON DELETE CASCADE`). |
| **6B-L05** | Conflicting manual `progress` slider vs deterministic `compute_goal_progress` | Established `compute_goal_progress()` as the single authoritative source of truth across `/goals`, `/dashboard/summary`, and `/personal-context`; manual `progress` on `POST`/`PATCH` is ignored; removed `id="goal-progress"` slider from `GoalsPage.tsx`; unmeasurable goals render `"Not yet measurable"`. |

---

## 2. Detailed Remediation & Design Decisions

### 2.1 6B-L01 — Proposal Expiry Persistence & Transaction Boundary
- **Root Cause:** `approve_and_apply_proposal()` set `proposal_row.status = "EXPIRED"` and flushed before raising `GoalProposalConflictError`, while `approve_proposal_endpoint()` executed `db.rollback()`, reverting `status` back to `READY_FOR_REVIEW`.
- **Fix (`backend/app/services/goal_intelligence.py`):**
  - Before any milestone or dependency writes occur, if `proposal_row.status == "EXPIRED"`, immediately raise `GoalProposalConflictError("Goal proposal has expired.")` (consistent response even if the caller holds the pre-expiry `proposal_version`).
  - If `proposal_row.status == "READY_FOR_REVIEW"` and `_as_utc(proposal_row.expires_at) <= now`, transition `status = "EXPIRED"`, increment `proposal_version`, record `goal_proposal.expired` audit event, call `db.commit()` to persist the expiry transition and release row locks, then raise `GoalProposalConflictError("Goal proposal has expired.")`.

### 2.2 6B-L02 — Rejection & Milestone Concurrency
- **Root Cause:** `reject_goal_proposal()` and `update_milestone_status()` did not acquire PostgreSQL `with_for_update()` locks and did not guard against `archived` goals.
- **Fix (`backend/app/services/goal_intelligence.py`, `backend/app/schemas/goal_intelligence.py`, `backend/app/api/v1/goals.py`):**
  - `reject_goal_proposal()` acquires `with_for_update()` on `Goal` then `GoalProposal` on PostgreSQL, rejects `archived` goals (`409`), enforces `expected_proposal_version` and `READY_FOR_REVIEW` status, and returns `409` on repeated rejection.
  - `update_milestone_status()` acquires `with_for_update()` on `Goal`, `GoalMilestone`, and (when completing) prerequisite `GoalMilestone` rows in consistent `Goal -> GoalMilestone` lock order, rejects `archived` goals (`409`), and validates optional `expected_goal_version` on `MilestoneStatusUpdateRequest`.

### 2.3 6B-L03 — Evidence Lifecycle Semantics
- **Allowed States:** `pending`, `in_progress`, `blocked` milestones on non-archived goals accept append-only evidence entries (`evidence_json` preserves all prior entries). Submitting evidence never auto-completes a milestone.
- **Rejected States (`409 Conflict`):** `completed` milestones (prevents silent post-completion tampering; must be reopened first if changes are needed), `skipped` milestones, and any milestone under an `archived` goal.
- **Concurrency:** `submit_milestone_evidence()` acquires `with_for_update()` on `Goal` and `GoalMilestone` on PostgreSQL so concurrent submissions serialize cleanly with zero lost updates.

### 2.4 6B-L04 — Database Parent-Milestone Integrity (`0010_phase6b1_audit_remediation`)
- **Migration (`backend/alembic/versions/0010_phase6b1_audit_remediation.py`) & Model (`backend/app/db/models.py`):**
  - Pre-flight SQL checks explicitly fail migration if any self-parented or cross-goal/cross-user/orphan `parent_milestone_id` rows exist.
  - Adds `goal_milestone_no_self_parent`: `parent_milestone_id IS NULL OR parent_milestone_id != id`.
  - Adds `fk_goal_milestones_parent_owner`: composite FK `["parent_milestone_id", "goal_id", "user_id"] -> ["goal_milestones.id", "goal_milestones.goal_id", "goal_milestones.user_id"]` with `ondelete="CASCADE"` (compatible with both PostgreSQL 16 `NOT NULL` `goal_id`/`user_id` columns and SQLite).

### 2.5 6B-L05 — Authoritative Progress Semantics
- **Single Source of Truth (`backend/app/services/goal_progress.py`):**
  - `build_goal_response()` computes deterministic progress via `compute_goal_progress()`, returning `measurable`, `progress_state` (`not_yet_measurable` | `in_progress` | `completed`), `completion_percentage` (`None` when unmeasurable), `evidence_completeness`, `dependency_readiness`, and legacy `progress` (`int(round(completion_percentage))` when measurable, else `0`).
  - Applied uniformly in `/api/v1/goals`, `/api/v1/dashboard/summary`, and `build_personal_context()` (`ContextGoalItem`).
  - `POST /api/v1/goals` initializes `progress=0` ignoring client-supplied `progress`; `PATCH /api/v1/goals/{id}` strips `progress` so manual edits can never overwrite calculated progress or bump `goal.version` when only `progress` is sent.
- **Frontend (`GoalsPage.tsx`, `DashboardPage.tsx`, `PersonalContextPage.tsx`, `api/types.ts`, `api/client.ts`):**
  - Removed the manual `id="goal-progress"` slider and stopped sending `progress` in `createGoal` / `updateGoal`.
  - Goal cards and context summaries display `completion_percentage%` when `measurable` is true, and `"Not yet measurable"` otherwise (never silently showing `0%`).

---

## 3. Sequential Verification Evidence

| Check | Command | Result | Exit Code |
| :--- | :--- | :--- | :--- |
| 1. Ruff lint | `.\.venv\Scripts\ruff.exe check app ../tests/backend ../tests/integration ../tests/evaluation` | `All checks passed!` | `0` |
| 2. Mypy typecheck | `.\.venv\Scripts\mypy.exe app ../tests/evaluation` | `Success: no issues found in 71 source files` | `0` |
| 3. Phase 6B unit tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend/test_phase6b_goal_intelligence.py -v` | `4 passed` (4.59s) | `0` |
| 4. PG 16 Phase 6B tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration/test_pg_phase6b_goal_intelligence.py -v` | `6 passed` (42.52s) | `0` |
| 5. Full PG 16 integration | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration -q` | `30 passed` (3m48s) | `0` |
| 6. Full backend suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend -q` | `93 passed, 2 skipped` (opt-in live Gemini) (1m54s) | `0` |
| 7. Memory evaluation suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/evaluation/memory -q` | `11 passed, 1 skipped` (opt-in live Gemini) (58s) | `0` |
| 8. Frontend typecheck | `npm run typecheck` | `tsc -b --noEmit` passed | `0` |
| 9. Frontend tests | `npm test -- --run` | `4 test files, 15 tests passed` (4.89s) | `0` |
| 10. Frontend build | `npm run build` | `tsc -b && vite build` succeeded (`dist/assets/index-BLXwcsU0.js`) | `0` |

---

## 4. Remaining Risks & Limitations

- Legacy `goals.progress` integer column remains in PostgreSQL for schema backward compatibility, though all APIs ignore manual writes and derive responses from `compute_goal_progress()`.
- Deleting a parent `GoalMilestone` cascades to child milestones (`ON DELETE CASCADE`) rather than nullifying `parent_milestone_id`, due to composite `(parent_milestone_id, goal_id, user_id)` foreign key semantics with `NOT NULL` `goal_id`/`user_id`.
- Live Gemini API tests remain opt-in (`2` skipped in `tests/backend`, `1` skipped in `tests/evaluation/memory`).

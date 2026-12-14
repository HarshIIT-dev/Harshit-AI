# PAIOS Phase 6B.2 — Goal Version Integrity & Transaction Isolation

**Date:** 2026-12-14  
**Scope:** Remediation of the two findings from [PHASE_6B_1_FINAL_VERIFICATION.md](PHASE_6B_1_FINAL_VERIFICATION.md) (Goal planning-state version integrity & expiry transaction isolation)  
**Status:** Implemented & Verified (awaiting independent review and human acceptance before Phase 6C)

---

## 1. Original PostgreSQL 16 Reproduction & Root Causes

1. **Goal Version Staleness Defect (High):**
   - `approve_and_apply_proposal()` (`backend/app/services/goal_intelligence.py`) did not advance `goal.version` after applying milestones and dependencies.
   - **Original PG 16 Reproduction:** Two proposals `p1` and `p2` generated from `goal.version == 1` both applied sequentially (`gv_after_p1=1`, `p1_status=APPLIED`, `p2_status=APPLIED`, `ms_cnt=6`).
   - Additionally, `update_milestone_status()`, `submit_milestone_evidence()`, and `create_goal_milestone()` did not advance `goal.version`, and `MilestoneStatusUpdateRequest.expected_goal_version` was optional.
2. **Expiry Transaction Isolation Concern (Medium):**
   - `approve_and_apply_proposal()` called `db.commit()` directly on the caller-supplied SQLAlchemy `Session` when expiry was detected, which could commit unrelated uncommitted changes if a service caller shared `db`.

---

## 2. Authoritative Goal Version Contract

`goal.version` (integer `>= 1`, initialized to `1` on creation) represents the **monotonic version of the goal's planning and execution state**.

- Centralized in [goal_version.py](file:///d:/Harshit%20AI/backend/app/services/goal_version.py):
  - `lock_goal_for_mutation(db, user_id=..., goal_id=...)`: loads owner-scoped `Goal` with `SELECT ... FOR UPDATE` on PostgreSQL.
  - `advance_goal_version(db, goal=..., expected_version=...)`: validates optional `expected_version` (raising `GoalVersionConflictError` -> HTTP `409`) and atomically advances `goal.version` by `+1` once inside the caller's transaction (`db.flush()`).

### Complete Mutation & Version Matrix

| Operation | Location | Advances `goal.version`? | PG Row Lock (`FOR UPDATE`) | Optimistic Concurrency | Invalidates Earlier Proposals? |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **Goal create** | `POST /api/v1/goals` (`goals.py`) | Starts at `1` | N/A | N/A | N/A |
| **Goal update / archive / restore** | `PATCH /api/v1/goals/{id}` (`goals.py`) | **Yes** (`advance_goal_version`, if non-progress fields change) | **Yes** (`lock_goal_for_mutation`) | Optional `expected_version` | **Yes** |
| **Goal delete** | `DELETE /api/v1/goals/{id}` (`goals.py`) | Cascades | No | No | Cascades proposals |
| **Milestone create (service)** | `create_goal_milestone()` (`memory.py`) | **Yes** (`advance_goal_version`) | **Yes** (`lock_goal_for_mutation`) | N/A | **Yes** |
| **Milestone status update** | `PATCH .../milestones/{id}/status` (`goals.py`, `goal_intelligence.py`) | **Yes** (`advance_goal_version`) | **Yes** (`Goal`, `GoalMilestone`, prereqs) | **Required** `expected_goal_version` (`422` if missing, `409` if stale) | **Yes** |
| **Evidence submission** | `POST .../milestones/{id}/evidence` (`goals.py`, `goal_intelligence.py`) | **Yes** (`advance_goal_version`) | **Yes** (`Goal`, `GoalMilestone`) | Optional | **Yes** |
| **Proposal approve & apply** | `POST .../proposals/{id}/approve` (`goals.py`, `goal_intelligence.py`) | **Yes** (`advance_goal_version`, checked against `goal_version_at_creation`) | **Yes** (`Goal`, `GoalProposal`) | **Required** `expected_proposal_version` + `goal_version_at_creation` | **Yes** |
| **Proposal reject** | `POST .../proposals/{id}/reject` (`goals.py`, `goal_intelligence.py`) | No (does not change goal state) | **Yes** (`Goal`, `GoalProposal`) | **Required** `expected_proposal_version` | No |
| **Proposal generate / read-only ops** | `POST/GET .../proposals`, `GET /progress`, `GET /health` | No | No | N/A | No |

---

## 3. Proposal Concurrency & Expiry Transaction Ownership

- **Proposal Application & Rollback:**
  - `approve_and_apply_proposal()` locks `Goal` and `GoalProposal` (`FOR UPDATE` on PostgreSQL), verifies `proposal_version == expected_proposal_version`, `status == "READY_FOR_REVIEW"`, `expires_at > now`, and `goal.version == proposal_row.goal_version_at_creation`.
  - Milestone creation, dependency creation, `proposal_row.status = "APPLIED"`, `goal.progress` recalculation, `advance_goal_version()`, and `goal_proposal.applied` audit event all occur in the **caller's single transaction**. Any failure rolls back all writes together; retries of an `APPLIED` proposal fail with `409` without duplicating milestones or advancing `goal.version`.
- **Expiry Transaction Isolation (Deadlock-Free):**
  - `approve_and_apply_proposal()` **never** calls `db.commit()` or `db.rollback()` on the caller's session.
  - When `_as_utc(proposal_row.expires_at) <= now`, it raises `GoalProposalExpiredError` without modifying `db`.
  - The API caller (`approve_proposal_endpoint()` in `backend/app/api/v1/goals.py`) catches `GoalProposalExpiredError`, calls `db.rollback()` first to release all PostgreSQL `FOR UPDATE` row locks, and then calls `persist_expired_proposal(session_factory=request.app.state.session_factory, ...)` in a **separate isolated session** (idempotent under concurrent workers) before returning HTTP `409`.

---

## 4. Migration Assessment

- **No database migration required.** `goals.version`, `goal_proposals.goal_version_at_creation`, `goal_proposals.proposal_version`, and all Phase 6B.1 composite FKs from `0010_phase6b1_audit_remediation` already exist in the schema.

---

## 5. Sequential Verification Results

| Check | Command | Result | Exit Code |
| :--- | :--- | :--- | :---: |
| 1. Ruff lint | `.\.venv\Scripts\ruff.exe check app ../tests/backend ../tests/integration ../tests/evaluation` | `All checks passed!` | `0` |
| 2. Mypy typecheck | `.\.venv\Scripts\mypy.exe app ../tests/evaluation` | `Success: no issues found in 72 source files` | `0` |
| 3. Phase 6B unit tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend/test_phase6b_goal_intelligence.py -v` | `4 passed` (3.67s) | `0` |
| 4. PG 16 Phase 6B tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration/test_pg_phase6b_goal_intelligence.py -v` | `8 passed` (55.50s) | `0` |
| 5. Full PG 16 integration | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration -q` | `32 passed` (3m56s) | `0` |
| 6. Full backend suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend -q` | `93 passed, 2 skipped` (opt-in live Gemini) (1m30s) | `0` |
| 7. Memory evaluation suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/evaluation/memory -q` | `11 passed, 1 skipped` (opt-in live Gemini) (53s) | `0` |
| 8. Frontend typecheck | `npm run typecheck` | `tsc -b --noEmit` passed | `0` |
| 9. Frontend tests | `npm test -- --run` | `4 test files, 15 passed` (3.58s) | `0` |
| 10. Frontend build | `npm run build` | `tsc -b && vite build` succeeded (`dist/assets/index-CksHmUm5.js`) | `0` |

---

## 6. Remaining Risks & Limitations

- `GoalUpdate.expected_version` (`PATCH /api/v1/goals/{id}`) and `MilestoneEvidenceSubmitRequest` remain optional for backward compatibility with existing CRUD callers, though `PATCH /api/v1/goals/{id}` acquires `FOR UPDATE` and advances `goal.version`.
- Live Gemini API tests remain opt-in (`2` skipped in `tests/backend`, `1` skipped in `tests/evaluation/memory`).

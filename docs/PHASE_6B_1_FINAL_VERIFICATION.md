# PAIOS Phase 6B.1 — Final Independent Verification Report

**Date:** 2026-12-14  
**Scope:** Read-only independent architectural & PostgreSQL 16 reliability verification of Phase 6B and Phase 6B.1 remediation  
**Verdict:** **PASS WITH CONDITIONS** *(Phase 6B must NOT be accepted until the confirmed `goal.version` staleness defect in `approve_and_apply_proposal()` is resolved)*

---

## 1. Executive Verdict

All 5 Phase 6B.1 remediations (`6B-L01` through `6B-L05`) are implemented and pass their regression suites (`4 passed` unit/API, `6 passed` PostgreSQL 16 Phase 6B integration). However, independent inspection and live PostgreSQL 16 testing identified **one confirmed High-severity architectural gap** (two proposals from the same `goal.version` can both apply) and **one Medium-severity transaction-isolation concern** (service-level `db.commit()` in the expiry branch):

1. **Concern 1 — Transaction Isolation & Expiry Persistence (Medium):** Calling `db.commit()` directly on the caller-supplied `db` session inside `approve_and_apply_proposal()` (`backend/app/services/goal_intelligence.py:379`) is safe under HTTP requests (where `get_db()` in `backend/app/db/session.py:38-57` creates a fresh per-request session), and no partial milestones/dependencies can be written because expiry runs before milestone insertion (`lines 366-380`). However, it violates caller transaction isolation if a service caller shares `db` with prior uncommitted writes.
2. **Concern 2 — Goal Version Consistency & Stale Proposals (High — Condition for Acceptance):** `approve_and_apply_proposal()` (`backend/app/services/goal_intelligence.py:454-479`) does **not** increment `goal.version` after applying milestones and updating `goal.progress`. Live PostgreSQL 16 testing confirmed that two proposals `P1` and `P2` generated from `goal.version == 1` can **both** be approved and applied (`gv_after_p1=1`, `p1_status=APPLIED`, `p2_status=APPLIED`, `ms_cnt=6`). Furthermore, `update_milestone_status()` (`lines 609-687`), `submit_milestone_evidence()` (`lines 534-606`), and `create_goal_milestone()` (`backend/app/services/memory.py:226-251`) do not increment `goal.version`, and `expected_goal_version` on `MilestoneStatusUpdateRequest` (`backend/app/schemas/goal_intelligence.py:130-135`) is optional.
3. **Concern 3 — Parent Milestone Deletion Semantics (Low / Trade-off):** `fk_goal_milestones_parent_owner` (`backend/app/db/models.py:669-674`, `backend/alembic/versions/0010_phase6b1_audit_remediation.py:60-66`) uses `ON DELETE CASCADE` on `(parent_milestone_id, goal_id, user_id)`. Live PostgreSQL 16 testing confirmed deleting a parent milestone cascades cleanly to child milestones and `goal_milestone_dependencies` (`g1_ms=0, g1_deps=0`) without affecting other goals (`g2_ms=1`).

---

## 2. Concern 1 — Transaction Isolation & Expiry Persistence

- **Code Path Inspected:** `backend/app/services/goal_intelligence.py:318-386`, `backend/app/api/v1/goals.py:270-296`, `backend/app/db/session.py:38-57`.
- **Findings:**
  - **Partial application safety:** The expiry check (`lines 366-380`) executes *before* any `GoalMilestone` or `GoalMilestoneDependency` rows are created (`lines 410-452`). Therefore, `db.commit()` at `line 379` cannot commit partial milestones or dependencies.
  - **Audit & status consistency:** `proposal_row.status = "EXPIRED"`, `proposal_row.proposal_version += 1`, and `record_audit_event(..., event_type="goal_proposal.expired")` are flushed and committed atomically in the same transaction, and `approve_proposal_endpoint()`'s subsequent `db.rollback()` at `goals.py:296` is a harmless no-op after commit.
  - **PostgreSQL 16 concurrency:** Both `Goal` and `GoalProposal` are locked with `with_for_update()` (`lines 338-340`). Once the first worker commits `EXPIRED` and releases the lock, waiting workers immediately observe `proposal_row.status == "EXPIRED"` (`line 351`) and raise `GoalProposalConflictError("Goal proposal has expired.")`.
  - **Caller session risk:** Because `db.commit()` commits the passed-in `Session`, any unrelated uncommitted ORM objects placed in `db` by a service caller prior to `approve_and_apply_proposal()` would be committed unexpectedly.
- **Recommendation:** Persist expiry using an isolated short-lived session (`sessionmaker(bind=db.get_bind())`) after releasing/without committing the caller's session, or document `approve_and_apply_proposal()` as owning its transaction boundary (HTTP route usage only).

---

## 3. Concern 2 — Goal & Milestone Mutation Matrix

| Mutation | Entry Point / Location | Bumps `goal.version`? | Atomic? | PG Row Lock (`FOR UPDATE`)? | Optimistic Concurrency? | Invalidates Earlier Proposals? |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **Goal create** | `POST /api/v1/goals` (`goals.py:84-118`) | N/A (starts `1`) | Yes | N/A | N/A | N/A |
| **Goal update / archive / restore** | `PATCH /api/v1/goals/{id}` (`goals.py:133-163`) | **Yes** (`line 156`, if non-progress fields change) | Yes | **No** | **No** | **Yes** (when `updates` non-empty) |
| **Goal delete** | `DELETE /api/v1/goals/{id}` (`goals.py:165-184`) | N/A (cascades) | Yes | No | No | N/A (proposals deleted) |
| **Milestone create (service)** | `create_goal_milestone()` (`memory.py:226-251`) | **No** | Yes | **No** | **No** | **No** |
| **Milestone delete** | No standalone endpoint (only `Goal` or parent cascade) | N/A | Yes (DB cascade) | N/A | N/A | N/A |
| **Milestone status update** | `PATCH .../milestones/{id}/status` (`goals.py:435-486`, `goal_intelligence.py:609-687`) | **No** | Yes | **Yes** (`Goal`, `GoalMilestone`, prereqs) | **Optional** (`expected_goal_version` may be `None`) | **No** |
| **Evidence submission** | `POST .../milestones/{id}/evidence` (`goals.py:378-431`, `goal_intelligence.py:534-606`) | **No** | Yes | **Yes** (`Goal`, `GoalMilestone`) | **No** | **No** |
| **Evidence correction** | Not supported separately (append-only `evidence_json`) | N/A | N/A | N/A | N/A | N/A |
| **Dependency create / delete** | Only via `approve_and_apply_proposal()` / DB cascade | N/A | Yes | N/A | N/A | N/A |
| **Weight / parent-child changes** | Only via `approve_and_apply_proposal()` (no edit endpoint) | N/A | Yes | N/A | N/A | N/A |
| **Proposal approve & apply** | `POST .../proposals/{id}/approve` (`goal_intelligence.py:318-480`) | **NO (Defect)** | Yes | **Yes** (`Goal`, `GoalProposal`) | **Yes** (`expected_proposal_version`, `goal_version_at_creation`) | **NO (Defect)** |
| **Proposal reject** | `POST .../proposals/{id}/reject` (`goal_intelligence.py:482-531`) | No (expected) | Yes | **Yes** (`Goal`, `GoalProposal`) | **Yes** (`expected_proposal_version`) | No (expected) |

### Key Finding on Two-Proposal Race & Optional `expected_goal_version`
- **Live PostgreSQL 16 reproduction (`paios_test`):**
  - Two proposals (`p1`, `p2`) were generated against `goal.version == 1`.
  - `approve_and_apply_proposal(p1)` succeeded (`APPLIED`), leaving `goal.version == 1`.
  - `approve_and_apply_proposal(p2)` subsequently succeeded (`APPLIED`), creating `6` total milestones instead of rejecting `p2` as stale.
- **Optional `expected_goal_version`:** Because `MilestoneStatusUpdateRequest.expected_goal_version` (`schemas/goal_intelligence.py:134`) defaults to `None`, callers omitting it bypass optimistic stale-state detection; `with_for_update()` serializes concurrent writes on PostgreSQL but does not prevent a client from acting on stale UI state.
- **Required Fix (Condition for Phase 6B Acceptance):** Increment `goal.version = int(goal.version) + 1` inside `approve_and_apply_proposal()` (and on `update_milestone_status()` / `submit_milestone_evidence()` / `create_goal_milestone()` if milestone/evidence changes should invalidate pending decomposition proposals).

---

## 4. Concern 3 — Parent Milestone Deletion Semantics (`ON DELETE CASCADE`)

- **Constraint Inspected:** `fk_goal_milestones_parent_owner` (`backend/app/db/models.py:669-674`, `backend/alembic/versions/0010_phase6b1_audit_remediation.py:60-66`) on `["parent_milestone_id", "goal_id", "user_id"] -> ["goal_milestones.id", "goal_milestones.goal_id", "goal_milestones.user_id"]` with `ondelete="CASCADE"`, plus `goal_milestone_no_self_parent`.
- **Verified PostgreSQL 16 Behavior:**
  - Deleting parent milestone `p` cascaded cleanly to child milestone `c` and its `GoalMilestoneDependency` edge (`g1_ms=0, g1_deps=0`).
  - Milestones in another goal (`g2_ms=1`) or belonging to another user were unaffected.
  - Because `Goal` deletion cascades via `fk_goal_milestones_goal_user`, parent-child deletion does not block `DELETE /api/v1/goals/{id}`.
- **Architectural Recommendation:** `ON DELETE CASCADE` is safe and consistent when the only deletion path is whole-goal deletion or explicit parent removal. However, if a standalone `DELETE /milestones/{id}` endpoint is introduced in a future phase, **`ON DELETE RESTRICT`** (requiring explicit child reassignment/deletion) or PostgreSQL 15+ column-scoped **`ON DELETE SET NULL (parent_milestone_id)`** (promoting children to top-level milestones) would be safer against accidental subtree data loss.

---

## 5. Verification Commands & Results

| Check | Command | Result | Exit Code |
| :--- | :--- | :--- | :---: |
| PG 16 Two-Proposal Staleness Diagnostic | `.\.venv\Scripts\python.exe -c "..."` against `paios_test` | `gv_after_p1= 1 p1_status= APPLIED p2_status= APPLIED ms_cnt= 6` (defect reproduced) | `0` |
| PG 16 Parent Cascade Diagnostic | `.\.venv\Scripts\python.exe -c "..."` against `paios_test` | `g1_ms= 0 g1_deps= 0 g2_ms= 1` (cascade & isolation verified) | `0` |
| PG 16 Phase 6B Integration Suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration/test_pg_phase6b_goal_intelligence.py -v` | `6 passed` (41.85s) | `0` |
| Phase 6B Unit & API Suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend/test_phase6b_goal_intelligence.py -v` | `4 passed` (4.58s) | `0` |

---

## 6. Conditions Required Before Phase 6B Acceptance

1. **Required (High):** Increment `goal.version` in `approve_and_apply_proposal()` (and decide whether `update_milestone_status()` / `submit_milestone_evidence()` / `create_goal_milestone()` also increment `goal.version`) and add a PostgreSQL 16 test proving that applying `P1` marks `P2` (from the same `goal.version`) stale (`409 Conflict`).
2. **Recommended (Medium):** Isolate the expiry `EXPIRED` commit in `approve_and_apply_proposal()` into an independent session (or explicitly enforce fresh-session precondition) so service callers cannot have unrelated uncommitted writes committed on expiry.
3. **Recommended (Low):** Add `with_for_update()` to `PATCH /api/v1/goals/{goal_id}` on PostgreSQL for symmetry with `approve_and_apply_proposal()`.

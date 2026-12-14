# PAIOS Phase 6B — Goal Intelligence Engine

**Status:** Implemented & Verified (awaiting human review before Phase 6C)  
**Date:** 2026-12-14

---

## 1. Initial Repository Audit & Architecture

- **Reused Components:** `Goal`, `GoalMilestone`, `goals.py` CRUD endpoints, `build_personal_context()` (Phase 6A), `ModelProvider` (`GeminiProvider` / `DeterministicMockProvider`), `ROLE_SYSTEM_PROMPTS` / `build_untrusted_user_prompt()`, `record_audit_event()`, and `GoalsPage.tsx`.
- **Database Migration (`0009_phase6b_goal_intelligence`):**
  - Added `goals.version` (`Integer`, default `1`) incremented on `PATCH /api/v1/goals/{goal_id}` for stale-proposal detection.
  - Extended `goal_milestones` with `parent_milestone_id`, `weight`, `success_criteria_json`, `evidence_status`, `evidence_json`, `estimated_effort_hours`, `provenance_type`, and `'blocked'` status.
  - Added `goal_milestone_dependencies` with composite owner/goal FKs (`(milestone_id, goal_id, user_id)` and `(depends_on_milestone_id, goal_id, user_id)`) and `milestone_id != depends_on_milestone_id`.
  - Added `goal_proposals` with composite `(goal_id, user_id)` FK, `goal_version_at_creation`, `proposal_version`, `status`, `expires_at`, and structured proposal/validation/missing-info JSON.

---

## 2. Proposal Lifecycle & Security Guarantees

`DRAFTED` / `VALIDATING` -> `READY_FOR_REVIEW` -> `APPLIED` (via explicit `POST /proposals/{id}/approve`) or `REJECTED` / `EXPIRED` / `FAILED`.

1. **AI proposes, backend decides:** `goal_intelligence` prompt frames goal & personal context as untrusted data (`build_untrusted_user_prompt()`). All model-proposed `provenance_type` values are clamped to `ai_inferred`.
2. **Bounded validation:** Maximum `12` milestones (`MAX_PROPOSED_MILESTONES`), maximum nesting depth `2` (`MAX_MILESTONE_NESTING_DEPTH`), deterministic Kahn's topological sort (`validate_dependency_dag()`) rejecting self-edges, duplicates, missing IDs, and cycles, plus typed `SuccessCriterion` validation (`boolean`, `numeric`, `count`, `date`, `evidence`).
3. **Human approval & concurrency:** `approve_and_apply_proposal()` locks `Goal` and `GoalProposal` (`SELECT ... FOR UPDATE` on PostgreSQL), verifies `proposal_version == expected_proposal_version`, `expires_at > now`, and `goal.version == proposal.goal_version_at_creation`, revalidates the DAG, creates milestones + edges atomically, and marks the proposal `APPLIED`.

---

## 3. Deterministic Progress & Health Rules

- **Progress (`backend/app/services/goal_progress.py`):**
  - Goals with `0` non-skipped milestones or `0` positive weight return `measurable=False`, `completion_percentage=None`, `progress_state="not_yet_measurable"`.
  - Weighted formula: `completed = 1.0 * weight`, `in_progress` with `ready_for_review`/`verified` evidence = `0.5 * weight`, `in_progress` without ready evidence = `0.25 * weight`, `pending`/`blocked` = `0.0`.
  - Separately reports `completion_percentage`, `evidence_completeness`, and `dependency_readiness`.
- **Health Precedence:** `COMPLETED` > `OVERDUE` > `BLOCKED` > `AT_RISK` > `NEEDS_INFORMATION` > `HEALTHY`, each with factual `underlying_facts` and `affected_milestone_ids`.

---

## 4. API Contracts (`/api/v1/goals/{goal_id}/...`)

- `POST /proposals` — Generate & validate decomposition proposal (`201`).
- `GET /proposals` & `GET /proposals/{proposal_id}` — List / retrieve proposals.
- `POST /proposals/{proposal_id}/approve` & `POST /proposals/{proposal_id}/reject` — Explicit CSRF-protected approval/application or rejection (`409` on stale/conflict/expired).
- `GET /progress`, `GET /health`, `GET /milestones/dependencies` — Deterministic progress, health, and DAG topological order.
- `POST /milestones/{milestone_id}/evidence` & `PATCH /milestones/{milestone_id}/status` — Submit evidence and update status (`409` if prerequisite incomplete or `evidence_status == 'awaiting_evidence'`).

---

## 5. Verification Results (Sequential Runs)

| Check | Result | Exit Code |
| --- | --- | --- |
| `tests/integration` (PostgreSQL 16 `paios_test`) | **27 passed** (incl. `0009` downgrade/re-upgrade, composite FK, 4-way concurrent approval) | `0` |
| `tests/backend` | **92 passed, 2 skipped** (opt-in live Gemini smoke) | `0` |
| `tests/evaluation/memory` | **11 passed, 1 skipped** (opt-in live Gemini curation eval) | `0` |
| `ruff check` | **All checks passed** | `0` |
| `mypy` | **0 issues in 71 source files** | `0` |
| Frontend (`tsc`, `vitest`, `vite build`) | **4 files / 14 tests passed**, build `1.16s` | `0` |

## 6. Known Limitations
- Proposals are additive when applied (never silently overwriting or reopening existing completed milestones); cross-goal milestone dependencies are intentionally disallowed in Phase 6B.

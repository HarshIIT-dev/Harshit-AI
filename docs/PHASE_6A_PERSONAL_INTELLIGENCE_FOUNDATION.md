# PAIOS Phase 6A — Personal Intelligence Foundation & Hybrid Context Architecture

**Status:** Implemented & Verified (awaiting human review before Phase 6B)  
**Date:** 2026-12-14

---

## 1. Repository Audit & Model Reuse Analysis

Before writing Phase 6A code, the existing repository was audited across `docs/`, `backend/app/db/models.py`, `backend/app/services/`, `backend/app/api/v1/`, and `frontend/src/`:

1. **Reused Identity Layer:** `User` (`users`) and `IdentityProfile` (`identity_profiles`) with active snapshot versioning and `get_active_identity_profile()`.
2. **Reused Shared Operational Layer:**
   - `Goal` (`goals`) — already provides `category` (`career`, `learning`, `projects`, `personal`), `status`, `priority`, `progress`, and `target_date`.
   - `GoalMilestone` (`goal_milestones`) — ordered milestones owned via `(goal_id, user_id)` composite FK.
   - `Project` (`projects`), `ProjectContext` (`project_contexts`), and `ProjectDecision` (`project_decisions`).
   - `Task` (`tasks`) — linked optionally to `project_id` and `goal_id`.
3. **Reused Memory Layer:** `MemoryItem`, `MemoryRelationship` (`contradicts`), and Phase 5D `retrieve_relevant_memories()` (PostgreSQL `TSVECTOR` + GIN / SQLite fallback).
4. **Database Migration Decision:** **No database migration required.** Existing Phase 1–5 tables already express all needed domain categories (`Goal.category`), operational links (`goal_id`, `project_id`), and provenance/conflict metadata. Avoiding duplicate tables preserves single-source-of-truth integrity (ADR-011).

---

## 2. Final 4-Layer Architecture

```mermaid
flowchart TD
    UI["Frontend: PersonalContextPage.tsx"] -->|"GET /api/v1/personal-context"| API["API: personal_context.py"]
    API -->|"Authenticated User + Strict Options"| COORD["Layer 4: PersonalContextCoordinator"]
    COORD --> L1["Layer 1: Unified Identity (IdentityProfile / User)"]
    COORD --> L2["Layer 2: Domain Scopes (career, learning, projects, personal)"]
    COORD --> L3["Layer 3: Shared Operational Entities (Goals, Milestones, Projects, Decisions, Tasks)"]
    COORD --> MEM["Phase 5D Memory Retrieval (Active + Confirmed + Unexpired only)"]
```

- **Layer 1 (`UnifiedIdentityContext`):** Single user-level identity snapshot (never duplicated across domains).
- **Layer 2 (`DomainName` / `ContextScope`):** `unified`, `career`, `learning`, `projects`, `personal`, `unclassified`. Domain scopes filter out unrelated domains while preserving explicit `project_id` / `goal_id` / `task_id` links. Unlinked tasks, unlinked non-project memories, and tasks/memories with conflicting `goal_id`/`project_id` domains are explicitly classified as `unclassified` (never silently defaulted to `personal`).
- **Layer 3 (`ContextGoalItem`, `ContextMilestoneItem`, `ContextProjectItem`, `ContextDecisionItem`, `ContextTaskItem`):** Ordered deterministically (`updated_at DESC, id ASC`) with provenance metadata (`confidence=None` where none exists).
- **Layer 4 (`build_personal_context` in `backend/app/services/personal_context.py`):** Read-only coordinator returning `PersonalContextResponse` (`schema_version="1.0"`, `read_only=True`).

---

## 3. API Design, Security & Context Budgets

- **Endpoint:** `GET /api/v1/personal-context` (`backend/app/api/v1/personal_context.py`)
- **Query Parameters:** `scope`, `q`, `project_id`, `goal_id`, `task_id`, `include_goals`, `include_projects`, `include_tasks`, `include_memories`, `max_items` (`1..25`, default `10`), `max_serialized_bytes` (`4096..65536`, default `32768`).
- **Security Controls:**
  - Authenticated session required (`get_current_user`); owner derived strictly server-side.
  - Unknown query parameters rejected with HTTP `422`.
  - Foreign `goal_id`, `project_id`, or `task_id` fails closed with HTTP `404`.
  - Strictly read-only: zero DB inserts/updates/deletes (`record_access=False`), zero tool execution, zero approvals, and content-free structured logging (`correlation_id`, `scope`, counts, `serialized_bytes` only).
  - Database errors propagate cleanly rather than returning fake empty snapshots.
- **Budgeting & Honesty:**
  - Per-section limits (`max_items`) and exact serialized UTF-8 byte budget (`max_serialized_bytes`) trim lowest-priority tails first (updating `limits.omitted_counts`, `limits.omission_reasons`, and `limits.truncated_for_size` *inside* the convergence loop so the final returned JSON never exceeds `max_serialized_bytes`).
  - Derived `domain_summaries`, `missing_information`, and `unresolved_contradictions` are recomputed/pruned after trimming so no orphaned contradiction references or stale counts remain.

---

## 4. Verification Results (Sequential Post-Remediation Runs)

| Check | Scope | Result | Exit Code |
| --- | --- | --- | --- |
| `tests/integration` | PostgreSQL 16 `paios_test` (incl. `test_pg_phase6a_personal_context.py`) | **24 passed** | `0` |
| `tests/backend` | Unit, auth, orchestration & Phase 6A D-01..D-03 tests | **89 passed, 2 skipped** (opt-in live Gemini) | `0` |
| `tests/evaluation/memory` | Full evaluation suite incl. 1k/5k/10k PG 16 benchmark | **11 passed, 1 skipped** (opt-in live Gemini) | `0` |
| `ruff check` | `app`, `tests/backend`, `tests/integration`, `tests/evaluation` | **All checks passed** | `0` |
| `mypy` | `app`, `tests/evaluation` | **0 issues in 68 source files** | `0` |
| Frontend | `tsc -b --noEmit`, `vitest run`, `vite build` | **3 files / 12 tests passed**, build `1.29s` | `0` |

---

## 5. Known Limitations & Decisions Deferred to Phase 6B

1. **Read-only inspection only:** No goal decomposition, milestone drafting, daily/weekly planning, or domain agents exist yet.
2. **Domain mapping heuristic:** Projects without a `goal_id` default to `projects`, and tasks without `goal_id`/`project_id` default to `personal`.
3. **Lexical memory retrieval:** Inherits Phase 5D's lexical `TSVECTOR` behavior when `q` is supplied.
4. **Deferred to Phase 6B:** Bounded advisory planning proposals over `PersonalContextResponse`, subject to Phase 2–3A workflow state machine, policy engine, and human approvals.

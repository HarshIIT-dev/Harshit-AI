# PAIOS — Phase 6D: Phased Implementation Plan

**Status:** Design Only (Phase 6D.0 — awaiting human approval before starting Phase 6D.1)

---

## Recommended Implementation Sequence

### Phase 6D.1 — Schema, Capacity Settings & Deterministic Scoring/Scheduling Core
1. **Migration `0011_phase6d_planning`:**
   - Add nullable/defaulted columns on `tasks` (`milestone_id` with composite owner FK, `estimated_effort_hours`, `is_hard_deadline`, `parallel_prep_allowed`).
   - Add `task_goal_links` (optional multi-goal association with composite owner FKs).
   - Create `planning_capacity_settings`, `planning_plans`, and `planning_plan_items` with owner composite FKs, check constraints, and indexes.
   - Verify reversible `upgrade`/`downgrade` on PostgreSQL 16.
2. **Backend Core Services (`planning_context.py`, `planning_scoring.py`, `planning_scheduler.py`):**
   - Implement `source_state_hash`, dependency readiness gate (reusing `get_milestone_dependency_graph()`), 7-factor normalized scoring, deterministic buckets, daily/weekly capacity & cross-domain allocation, and deterministic explanations.
   - Unit tests covering all 7 deterministic fixtures.

### Phase 6D.2 — Plan Lifecycle, Revision, AI Advisory & REST APIs
1. **Advisory & Lifecycle Services (`planning_advisory.py`, `planning_service.py`):**
   - Add `"planning_advisor"` role to `ModelProvider` (`prompts.py`, `mock.py`, `gemini.py`) with `extra="forbid"` `PlanningAdvisoryProposal` schema and deterministic fallback.
   - Implement `DRAFT -> READY_FOR_REVIEW -> APPROVED / REJECTED / SUPERSEDED / EXPIRED` transitions with PostgreSQL `FOR UPDATE`, stale-hash rejection (`409`), isolated expiry persistence, and `record_audit_event()`.
2. **API Router & Schemas (`api/v1/planning.py`, `schemas/planning.py`):**
   - Implement `/api/v1/planning/*` endpoints with auth, CSRF, owner checks, and unknown-param rejection (`422`).
   - PostgreSQL 16 integration & concurrency tests (concurrent approval, stale detection, cross-user isolation).

### Phase 6D.3 — Planning Dashboard UI (`PlanningPage.tsx`)
1. **Frontend API Client & Types (`frontend/src/api/client.ts`, `types.ts`):** Add typed planning endpoints.
2. **UI (`frontend/src/pages/PlanningPage.tsx`, `App.tsx`):** Horizon switcher, capacity configuration modal/panel, overcommitment & stale alerts, bucketed task list, weekly distribution, explanation drawer, AI-inferred advisory panel, and `ConfirmDialog` approval flow.
3. **Frontend Tests:** `PlanningPage.test.tsx` (daily/weekly generation, stale warning, approval confirmation, `AbortController` race protection).

### Phase 6D.4 — Independent Audit & Acceptance Review
- Adversarial security, concurrency, capacity/dependency invariant, and evaluation audit prior to Phase 6E.

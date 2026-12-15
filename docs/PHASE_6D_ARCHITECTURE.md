# PAIOS — Phase 6D.0: Intelligent Planning & Prioritization Architecture

**Status:** Design Only (Phase 6D.0 — awaiting explicit human approval before Phase 6D.1 implementation)  
**Date:** 2026-12-15  
**Scope:** Deterministic-core, AI-assisted planning & prioritization engine across Daily, Weekly, Goal, Domain, and Cross-Domain horizons. Strictly **no** task execution, external side effects, or Phase 6E capabilities.

---

## 1. Architectural Principles & Boundaries

1. **Reuse Existing Infrastructure (No Parallel Systems):**
   - **Context Assembly:** Reuses Phase 6A `build_personal_context()` (`backend/app/services/personal_context.py`) and Phase 6C `sanitize_identity_for_domain()` (`identity_privacy.py`) for owner-scoped, privacy-bounded read-only context.
   - **Goals, Milestones & DAG:** Reuses `Goal`, `GoalMilestone`, `GoalMilestoneDependency`, `validate_dependency_dag()`, `get_milestone_dependency_graph()`, `compute_goal_progress()`, `compute_goal_health()` (`goal_progress.py`), and `lock_goal_for_mutation()` (`goal_version.py`).
   - **Tasks, Projects & Memory:** Reuses `Task`, `Project`, `ProjectContext`, `ProjectDecision`, and Phase 5D confirmed/unexpired `MemoryItem` retrieval (`record_access=False`).
   - **AI Advisory:** Reuses `ModelProvider.generate_structured()` (`backend/app/providers/gemini.py` / `mock.py`) with `extra="forbid"` Pydantic contracts and `build_untrusted_user_prompt()`.
   - **Audit & Approval Patterns:** Reuses `record_audit_event()` (`services/audit.py`) and follows the Phase 6B `GoalProposal` pattern (`DRAFT -> READY_FOR_REVIEW -> APPROVED / REJECTED / SUPERSEDED / EXPIRED`) rather than overloading `ApprovalRequest` (which is strictly bound to `workflow_id` + `plan_step_id` + `capability` + `payload_hash` for tool execution).
2. **Deterministic Core vs. AI Advisory:**
   - **Backend Deterministic Authority:** Eligibility, deadline urgency, dependency readiness, capacity/buffer arithmetic, normalized priority scoring, bucket assignment (`must_do`, `should_do`, `optional`, `deferred`, `blocked`), scheduling feasibility, stale-plan detection, and approval transitions are 100% deterministic Python/PostgreSQL code.
   - **Gemini Advisory Role (`"planning_advisor"`):** Optional bounded structured output explaining trade-offs, highlighting overlooked considerations, suggesting alternative sequencing, and proposing plan adjustments. **Never** mutates tasks, milestones, goals, priorities, or approvals.
3. **Planning Is Not Execution:**
   - Zero shell, browser, email, payment, or external API calls. Approving a plan authorizes only the planning decision (`APPROVED` snapshot), never task execution (deferred to Phase 6E).
4. **No Unnecessary Stack Expansion:**
   - No LangGraph, vector DB, Redis, background scheduler, or second task/dependency system.

---

## 2. System Architecture Diagram

```mermaid
flowchart TB
    UI["Frontend: PlanningPage.tsx<br/>(Daily, Weekly, Capacity, Explanations, Review)"] --> API["FastAPI /api/v1/planning<br/>(Auth + CSRF + Owner Scope)"]

    API --> PCB["PlanningContextBuilder<br/>(Reuses build_personal_context + Capacity Settings)"]
    PCB --> ELIG["PlanningEligibility & DependencyService<br/>(Reuses get_milestone_dependency_graph)"]
    ELIG --> SCORE["PriorityScoringService<br/>(Deterministic Normalized 0..100 Score)"]
    SCORE --> CAP["Capacity & Scheduling Service<br/>(Daily/Weekly Windows, Buffer, Overcommitment)"]
    CAP --> EXP["PlanningExplanationService<br/>(Deterministic Factor Attribution + Optional Gemini Advisory)"]

    EXP --> PERSIST["PlanPersistence & RevisionService<br/>(PlanningPlan, PlanningPlanItem, Staleness Hash)"]
    PERSIST --> APPR["PlanApprovalService<br/>(DRAFT -> READY_FOR_REVIEW -> APPROVED/REJECTED/SUPERSEDED/EXPIRED)"]

    APPR --> PG[("PostgreSQL 16<br/>planning_plans, planning_plan_items,<br/>planning_capacity_settings, audit_events")]
```

---

## 3. Modular Service Responsibilities & Boundaries

Rather than 11 over-fragmented classes, Phase 6D organizes into **5 cohesive backend modules** under `backend/app/services/` (each single-purpose and testable):

| Module | Responsibilities | Boundary |
| :--- | :--- | :--- |
| `planning_context.py` | **Data Retrieval:** Assembles owner-scoped tasks, goals, milestones, dependency graphs, domain classifications, capacity profile, and existing commitments via `build_personal_context()`. Computes a deterministic `source_state_hash` for staleness detection. | Read-only; zero DB writes; privacy-filtered identity. |
| `planning_scoring.py` | **Deterministic Computation:** Evaluates task eligibility, dependency readiness, deadline urgency, neglected-goal boost, multi-goal alignment, normalized priority score (`0.0–100.0`), deterministic rank, and bucket (`must_do` / `should_do` / `optional` / `deferred` / `blocked`). | Pure deterministic functions; zero LLM calls; zero DB writes. |
| `planning_scheduler.py` | **Capacity & Horizon Allocation:** Allocates eligible tasks into Daily or Weekly windows respecting daily/weekly capacity, fixed commitments, buffer reserve, cross-domain balance caps, and prerequisite ordering. Produces `overcommitment_report` and `unscheduled_tasks`. | Pure deterministic functions; never invents missing working hours. |
| `planning_advisory.py` | **AI Advisory & Explanations:** Generates deterministic factor-attribution explanations for every task, then optionally calls `ModelProvider.generate_structured()` (`"planning_advisor"`) for trade-off summaries, overlooked considerations, and adjustment suggestions (`provenance_type="ai_inferred"`), with deterministic fallback on provider failure. | Untrusted proposal only; never modifies scores, buckets, or DB state. |
| `planning_service.py` | **Persistence, Revision & Approval:** Manages `PlanningPlan` lifecycle (`DRAFT`, `READY_FOR_REVIEW`, `APPROVED`, `REJECTED`, `SUPERSEDED`, `EXPIRED`), optimistic locking (`version`), staleness detection, non-destructive plan revision (preserving user-approved decisions), and `record_audit_event()`. | Explicit transactional boundaries; PostgreSQL `FOR UPDATE` row locking on state transitions. |

---

## 4. Horizon & Domain Intelligence Integration

- **Horizons:** `daily`, `weekly`, `goal`, `domain`, `cross_domain`.
  - `daily`: Single target date (`plan_date`); prioritizes `must_do` + `should_do` within that day's available net capacity.
  - `weekly`: 7-day window (`week_start_date..+6d`); distributes tasks across days, protects high-priority and neglected goals, enforces daily caps + weekly buffer.
  - `goal`: Filters/focuses on a specific `goal_id` (and its milestones/tasks) while still reporting global capacity impact.
  - `domain`: Focuses on one primary domain (`career`, `learning`, `projects`, `personal`) using Phase 6C deterministic classification (`unclassified` excluded from primary domains).
  - `cross_domain`: Balances across all four primary domains with a configurable per-domain soft cap so one domain cannot silently starve others.
- **Domain Signals Reused from Phase 6C:**
  - `Career`: job prep, applications, interviews, career milestones, skills.
  - `Learning`: courses, assessments, study milestones, learning deadlines (explicitly preserving the Phase 6C mastery disclaimer).
  - `Projects`: project milestones, technical tasks, `ProjectContext.current_blockers_json`, delivery deadlines.
  - `Personal`: personal goals, commitments, non-sensitive preferences/constraints (`sanitize_identity_for_domain()`).

---

## 5. Independent Design Review (Trade-Offs & Risks)

1. **No Duplication:** `Task`, `Goal`, `GoalMilestone`, `GoalMilestoneDependency`, and `ApprovalRequest` are not duplicated. `PlanningPlan` is a dedicated planning snapshot (analogous to `GoalProposal`), while `ApprovalRequest` remains strictly for Phase 3A/6E tool execution.
2. **Hidden Assumptions & Missing Preferences:** Existing `User` / `IdentityProfile` records lack structured daily working hours, buffer %, and fixed commitment hours. Phase 6D **never** invents a 9-to-5 schedule; if `planning_capacity_settings` is unconfigured, capacity-constrained scheduling reports `capacity_configured=false` and flags missing capacity assumptions explicitly.
3. **Simple Deterministic Scheduling vs. ILP/MILP Solver:** A greedy dependency-topological + priority-ordered bin-packer with daily caps and cross-domain soft caps is deterministic, explainable (`O(N log N)`), zero-dependency, and easy to audit, whereas an ILP solver adds native solver dependencies and opaque tie-breaking.
4. **Security & Concurrency:** All queries are owner-scoped (`user_id == current_user.id`). Concurrent plan approvals/revisions use PostgreSQL `SELECT ... FOR UPDATE` on `planning_plans` + `expected_version` checks, and `source_state_hash` detects stale plans when tasks/goals/milestones/capacity change after generation.

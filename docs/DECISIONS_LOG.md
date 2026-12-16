# Architecture Decision Records (ADR)

## ADR-001 — Modular monolith first
**Decision:** Start with a modular monolith and separate worker processes, not microservices.
**Reason:** Lower operational complexity for a single-user v1; preserve module boundaries for future extraction.
**Revisit when:** Independent scaling, reliability isolation or team ownership requires service separation.

## ADR-002 — Deterministic policy outside the LLM
**Decision:** All tool calls pass through an application policy engine.
**Reason:** Model output is probabilistic and cannot be the authorization boundary.
**Revisit when:** Never remove this invariant; implementation may evolve.

## ADR-003 — PostgreSQL as source of truth
**Decision:** Use relational persistence for workflows, tasks, approvals and memory metadata.
**Reason:** Transactions, constraints and auditability. Add vector retrieval only when needed.
**Revisit when:** Measured search requirements justify a vector index.

## ADR-004 — Hybrid local/cloud
**Decision:** Separate cloud control plane from local capability worker.
**Reason:** Cloud coordination with scoped access to local resources.
**Trade-off:** More complexity around authentication, offline behavior and job signing.

## ADR-005 — Approval for consequential external actions
**Decision:** External communications and high-impact/irreversible actions require user approval in v1.
**Reason:** Prevent silent commitments and reduce harm from mistaken automation.

## ADR-006 — Provider abstraction
**Decision:** Define a model provider interface before selecting a default provider.
**Reason:** Avoid lock-in and enable quality/cost/privacy comparison.
**Trade-off:** Abstraction must not flatten provider-specific capabilities or hide limits.

## ADR-007 — Defer unrestricted browser and shell tools
**Decision:** Do not expose arbitrary browser automation or shell execution in first release.
**Reason:** Large attack surface and difficult-to-bound side effects.

## ADR-008 — Use GA `models.generate_content` for Gemini structured output in Phase 4A
**Decision:** Use `client.models.generate_content` with `GenerateContentConfig(response_mime_type="application/json", response_json_schema=...)` in `GeminiProvider` rather than `client.interactions.create`.
**Reason:** Inspected `google-genai==1.75.0` and confirmed `interactions.create` emits `UserWarning: Interactions usage is experimental and may change in future versions`. The `ModelProvider` abstraction allows switching when `interactions` reaches GA.

## ADR-009 — Use PostgreSQL 16 Native FTS (`TSVECTOR` + GIN) for Phase 5 Initial Memory Retrieval
**Decision:** Use PostgreSQL 16 relational filtering + native Full-Text Search (`TSVECTOR` + GIN) with deterministic composite scoring (`fts_rank`, scope boost, provenance trust, recency decay) instead of introducing `pgvector` or an external vector database in Phase 5.
**Reason:** Fits existing `postgres:16-alpine` infrastructure with zero new extensions/services, guarantees atomic hard-delete cascades, and avoids premature embedding infrastructure for a single-user deployment. `pgvector` can be added in a later enhancement if evaluation metrics demonstrate lexical recall gaps.

## ADR-010 — Separate Memory Curator Proposals from Deterministic Backend Admission
**Decision:** The Phase 5 Memory Curator agent may only output structured Pydantic proposals (`MemoryCurationProposal`); a deterministic backend Admission Gate enforces sensitivity screening, provenance trust hierarchy, conflict detection, and user confirmation before persistence.
**Reason:** Prevents prompt-injected or hallucinated model outputs from silently poisoning identity/memory or storing credentials/sensitive PII.

## ADR-011 — Hybrid Personal Context Coordinator Without Duplicate Domain Tables (Phase 6A)
**Decision:** Assemble the 4-layer Hybrid Personal Context (`Unified Identity`, `Domain Context`, `Shared Operational Context`, `Context Coordinator`) directly over existing Phase 1–5 tables (`IdentityProfile`, `Goal`, `GoalMilestone`, `Project`, `ProjectContext`, `ProjectDecision`, `Task`, `MemoryItem`, `MemoryRelationship`) via deterministic domain mapping (`Goal.category` + foreign-key associations), without creating new domain tables or a second memory retrieval engine.
**Reason:** Avoids schema duplication and parallel CRUD systems while keeping Phase 6A strictly read-only, owner-scoped, and bounded.
**Revisit when:** Phase 6B+ introduces domain-specific persistent configuration that cannot be represented on `Goal.category` or `IdentityProfile`.

## ADR-012 — Persistent Goal Intelligence Proposals & Same-Goal Composite Milestone Dependencies (Phase 6B)
**Decision:** Persist AI-generated goal decompositions in `goal_proposals` (bound to `goal_version_at_creation`, `proposal_version`, and `expires_at`) and represent milestone prerequisites in `goal_milestone_dependencies` with composite `(milestone_id, goal_id, user_id)` foreign keys, rather than letting Gemini mutate `GoalMilestone` directly or storing untyped dependency IDs in JSON.
**Reason:** Guarantees database-level same-owner/same-goal referential integrity, deterministic Kahn DAG cycle rejection, stale-proposal detection, and `SELECT ... FOR UPDATE` protection against duplicate concurrent proposal application.

## ADR-013 — Deterministic Greedy Topological Planning Core Without Execution Coupling (Phase 6D)
**Decision:** Build the Phase 6D Planning & Prioritization Engine using a deterministic 7-factor normalized scoring model, dependency-readiness gate (reusing `get_milestone_dependency_graph()`), and greedy topological daily/weekly capacity bin-packer, with Gemini restricted to an optional `"planning_advisor"` explanation/trade-off role (`provenance_type="ai_inferred"`). Keep `planning_plans` separate from `approval_requests`.
**Reason:** Avoids premature ILP/MILP solver or LangGraph dependencies, guarantees 100% explainable and reproducible schedules, never invents unconfigured working hours, and keeps planning approvals strictly separated from Phase 3A/6E tool-execution approvals (`ApprovalRequest`).

## ADR-014 — Explicit User-Configurable Capacity Settings & Non-Destructive Plan Revisions (Phase 6D)
**Decision:** Represent daily/weekly working hours, buffer ratio, fixed commitments, and cross-domain caps in a dedicated `planning_capacity_settings` table rather than inventing default schedules from `IdentityProfile`, and represent plan revisions as new `planning_plans` rows (`supersedes_plan_id`, `source_state_hash`) rather than mutating `APPROVED` plans in place.
**Reason:** Prevents silent overcommitment from assumed working hours, detects stale plans deterministically when tasks/deadlines change, and preserves user-approved decisions under `SELECT ... FOR UPDATE` concurrency control.

## ADR-015 — Two-Pass Soft Cross-Domain Balancing & PostgreSQL Column-Specific Nullable Composite FKs (Phase 6D.1)
**Decision:** Enforce `max_domain_share_ratio` (`0.60`) in a first scheduling pass and fill remaining unused capacity in a second pass, and use PostgreSQL `ON DELETE SET NULL (<nullable_col>)` for nullable composite owner FKs (`tasks.milestone_id`, `planning_plans.scope_goal_id`, `planning_plan_items.task_id`/`milestone_id`).
**Reason:** Guarantees available capacity is never wasted solely to satisfy a soft domain-balance preference, while preserving `NOT NULL` `user_id` columns on `ON DELETE SET NULL` cascades in PostgreSQL 16.

## ADR-016 — Priority-Tier Scheduling, `task_role` Preparatory Guard, & DB Milestone-Goal Triggers (Phase 6D.1.1)
**Decision:** Schedule tasks by priority tier (`must_do` -> `should_do` -> `optional`) with soft domain balancing confined within `should_do`/`optional` tiers, add `tasks.task_role` (`'milestone_execution'` | `'preparatory'`) required alongside `parallel_prep_allowed=True` to bypass open prerequisites, and enforce task-milestone goal consistency via PostgreSQL triggers (`0012_phase6d1_1_remediation`).
**Reason:** Prevents lower-priority tasks from displacing `must_do` work under soft domain balancing, stops execution tasks from bypassing dependencies via a single boolean, and enforces cross-goal milestone integrity even under direct ORM/bulk/raw SQL writes.

## ADR-017 — Deferrable Constraint Triggers with `FOR SHARE` Locking for Task-Goal-Milestone Cascades (Phase 6D.1.2)
**Decision:** Enforce the canonical task-milestone-goal invariant (`ms.goal_id IN {task.goal_id, project.goal_id, task_goal_links.goal_id}`) via `DEFERRABLE INITIALLY DEFERRED` `CONSTRAINT TRIGGER`s across `tasks`, `task_goal_links`, and `projects`, using `FOR SHARE` row locks inside `validate_task_milestone_invariant()` (`0013_phase6d1_2_cascade`).
**Reason:** Validates the final committed state after `ON DELETE SET NULL` and `ON DELETE CASCADE` complete (allowing `DELETE FROM goals` cleanly) while preventing concurrent MVCC anomalies from committing inconsistent task-project-milestone states.

## ADR-018 — Planning Lifecycle Immutability Triggers & Isolated Stale/Expiry Persistence (Phase 6D.2)
**Decision:** Enforce `planning_plans` / `planning_plan_items` historical immutability via PostgreSQL triggers (`0014_phase6d2_lifecycle`) allowing only `APPROVED -> SUPERSEDED`, persist `EXPIRED` and `STALE` states in an isolated `session_factory` transaction after caller rollback, and keep planning approvals strictly separate from Phase 3A `ApprovalRequest` execution records.
**Reason:** Prevents ORM, bulk, or raw SQL tampering with historical approved plans, avoids uncommitted-state leaks on `409` rollbacks, and guarantees plan approval never authorizes task execution.

## ADR-019 — Per-Owner `planning_input_fences` & `NULLS NOT DISTINCT` Approval Uniqueness (Phase 6D.2.1)
**Decision:** Maintain a per-owner `planning_input_fences` row bumped by `AFTER` triggers on all 7 planning-input tables, acquire `planning_input_fences FOR UPDATE` before `planning_plans FOR UPDATE` and freshness checks, enforce one `APPROVED` plan per scope/window via `uq_planning_plans_one_approved_per_scope` (`NULLS NOT DISTINCT`), and unconditionally block raw `DELETE` on historical plans/items without any GUC bypass (`0015_phase6d2_1_remediation`).
**Reason:** Eliminates `READ COMMITTED` stale-source approval TOCTOU and concurrent supersession phantom races without changing the global isolation level, and removes spoofable `set_config` deletion bypasses.

## ADR-020 — Phase 6D.3 Planning-to-Workflow Execution Bridge Without a Second Engine (Design Only — Remediated)
**Decision:** Keep Phase 6D.3 as a distinct integration stage connecting `PlanningPlan` to the existing Phase 2/3A `Workflow`/`ApprovalRequest`/`ExecutionRecord`/`VerificationRecord` engine via two minimal bridge tables (`planning_execution_batches`, `planning_execution_items`) enforced by dual 3-column same-plan/same-owner FKs, column-specific `ON DELETE SET NULL (...)`, fence-locked `CLAIMED` execution claims, explicit `OUTCOME_UNCERTAIN` state (never auto-replayed), and `execution_binding` in `ApprovalRequest.action_payload_json`, while reserving Phase 6E/7 for non-mock tool/worker expansion.
**Reason:** Avoids duplicating workflow state machines or policy engines, prevents cross-plan/composite-FK nullability bugs, closes mid-batch staleness and crash-replay hazards, preserves strict separation between planning approval and `A2` execution authorization, and enforces idempotent evidence-only goal/milestone reconciliation.

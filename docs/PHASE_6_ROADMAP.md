# PAIOS Phase 6 — Personal Intelligence Roadmap

**Status:** Phases 6A, 6B, 6C, 6D.1, and 6D.2 Accepted (6D.2.1–6D.2.3 Audited); Phase 6D.3 Design Complete (Awaiting Human Approval)

---

## Subphase Breakdown

### Phase 6A — Personal Intelligence Foundation & Hybrid Context Architecture *(Remediated — Pending Review)*
- **Objective:** Establish the 4-layer read-only Hybrid Personal Context Coordinator (`unified`, `career`, `learning`, `projects`, `personal`, `unclassified`), versioned Pydantic contract (`schema_version = "1.0"`), read-only `GET /api/v1/personal-context` API, and `Personal Context` inspection UI.
- **Database Decision:** Reuses existing Phase 1–5 models (`IdentityProfile`, `Goal`, `GoalMilestone`, `Project`, `ProjectContext`, `ProjectDecision`, `Task`, `MemoryItem`, `MemoryRelationship`) with zero new tables or migrations.
- **Explicit Exclusions:** No goal decomposition, autonomous planning, background monitoring, external integrations, or write endpoints.

### Phase 6B — Goal Intelligence Engine *(Accepted — Verified in 6B, 6B.1 & 6B.2)*
- **Dependencies:** Human review and acceptance of Phase 6A.
- **Scope:** Migrations `0009_phase6b_goal_intelligence` and `0010_phase6b1_audit_remediation`, bounded AI goal decomposition proposals (`goal_proposals`), typed measurable success criteria, normalized milestone DAG dependencies (`goal_milestone_dependencies`), parent-milestone composite FK integrity, centralized `goal.version` planning-state contract (`goal_version.py`), isolated expiry persistence, deterministic authoritative progress/health calculation, PostgreSQL row-locked lifecycle transitions, and `GoalsPage.tsx` integration.

### Phase 6C — Domain Intelligence Foundation *(Accepted — Verified in 6C.4 Final Audit)*
- **Dependencies:** Acceptance of Phase 6A and Phase 6B.
- **Scope:** Strongly typed domain contracts (`schemas/domains.py`), four domain intelligence services (`Career`, `Learning`, `Projects`, `Personal`) over `build_personal_context()` with zero migrations, centralized recursive identity privacy (`identity_privacy.py`), typed `ai_inferred` gap provenance, read-only `/api/v1/domains` endpoints, optional bounded AI advisory fallback, and `DomainsPage.tsx`.

### Phase 6D — Intelligent Planning & Prioritization Engine *(6D.1 & 6D.2 Accepted; 6D.3 Design Complete)*
- **Dependencies:** Formal acceptance of Phase 6C.
- **Design Deliverables:** [PHASE_6D_ARCHITECTURE.md](PHASE_6D_ARCHITECTURE.md), [PHASE_6D_DATA_MODEL.md](PHASE_6D_DATA_MODEL.md), [PHASE_6D_API_DESIGN.md](PHASE_6D_API_DESIGN.md), [PHASE_6D_PLANNING_ALGORITHM.md](PHASE_6D_PLANNING_ALGORITHM.md), [PHASE_6D_EVALUATION_PLAN.md](PHASE_6D_EVALUATION_PLAN.md), and [PHASE_6D_IMPLEMENTATION_PLAN.md](PHASE_6D_IMPLEMENTATION_PLAN.md).
- **Scope:** Deterministic 7-factor priority scoring, Phase 6B dependency-readiness gating, explicit user-configurable capacity & buffer settings, Daily/Weekly/Goal/Domain/Cross-Domain planning, non-destructive revisions with `source_state_hash` staleness detection, plan-only approval lifecycle, optional Gemini `"planning_advisor"` commentary, and `PlanningPage.tsx` (no task execution).

### Phase 6D.3 — Goal Execution Integration *(Design Only — Awaiting Approval)*
- **Dependencies:** Formal acceptance of Phase 6D.2 (completed via 6D.2.3 independent audit).
- **Design Deliverables:** [PHASE_6D_3_GOAL_EXECUTION_INTEGRATION.md](PHASE_6D_3_GOAL_EXECUTION_INTEGRATION.md), [PHASE_6D_3_ARCHITECTURE.md](PHASE_6D_3_ARCHITECTURE.md), [PHASE_6D_3_DATA_MODEL.md](PHASE_6D_3_DATA_MODEL.md), [PHASE_6D_3_API_DESIGN.md](PHASE_6D_3_API_DESIGN.md), [PHASE_6D_3_STATE_MACHINE.md](PHASE_6D_3_STATE_MACHINE.md), [PHASE_6D_3_SECURITY_AND_FAILURE_ANALYSIS.md](PHASE_6D_3_SECURITY_AND_FAILURE_ANALYSIS.md), [PHASE_6D_3_TEST_STRATEGY.md](PHASE_6D_3_TEST_STRATEGY.md), [PHASE_6D_3_DESIGN_REMEDIATION_REPORT.md](PHASE_6D_3_DESIGN_REMEDIATION_REPORT.md), [PHASE_6D_3_FINAL_REVIEW_REPORT.md](PHASE_6D_3_FINAL_REVIEW_REPORT.md), [PHASE_6D_3_RETRY_SAFETY_REVIEW.md](PHASE_6D_3_RETRY_SAFETY_REVIEW.md), [PHASE_6D_3_FINAL_CONSISTENCY_AUDIT.md](PHASE_6D_3_FINAL_CONSISTENCY_AUDIT.md), [PHASE_6D_3_FINAL_DATABASE_INVARIANT_REVIEW.md](PHASE_6D_3_FINAL_DATABASE_INVARIANT_REVIEW.md), [PHASE_6D_3_FINAL_POSTGRESQL_CONCURRENCY_REVIEW.md](PHASE_6D_3_FINAL_POSTGRESQL_CONCURRENCY_REVIEW.md), [PHASE_6D_3_FINAL_RETRY_AND_SERIALIZATION_REVIEW.md](PHASE_6D_3_FINAL_RETRY_AND_SERIALIZATION_REVIEW.md), [PHASE_6D_3_FINAL_INSERT_LINEAGE_AND_RESOLUTION_HISTORY_REVIEW.md](PHASE_6D_3_FINAL_INSERT_LINEAGE_AND_RESOLUTION_HISTORY_REVIEW.md), [PHASE_6D_3_FINAL_RESOLUTION_CHAIN_AND_EXECUTION_BOUNDARY_REVIEW.md](PHASE_6D_3_FINAL_RESOLUTION_CHAIN_AND_EXECUTION_BOUNDARY_REVIEW.md), [PHASE_6D_3_FINAL_RETENTION_AND_TRANSACTION_BOUNDARY_AUDIT.md](PHASE_6D_3_FINAL_RETENTION_AND_TRANSACTION_BOUNDARY_AUDIT.md), [PHASE_6D_3_FINAL_SQL_ACCURACY_REVIEW.md](PHASE_6D_3_FINAL_SQL_ACCURACY_REVIEW.md), [PHASE_6D_3_FINAL_TIMESTAMP_AND_DISPATCH_SEMANTICS_REVIEW.md](PHASE_6D_3_FINAL_TIMESTAMP_AND_DISPATCH_SEMANTICS_REVIEW.md), [PHASE_6D_3_FINAL_TRIGGER_AND_STATE_CONSISTENCY_AUDIT.md](PHASE_6D_3_FINAL_TRIGGER_AND_STATE_CONSISTENCY_AUDIT.md), [PHASE_6D_3_FINAL_STATE_AND_PRODUCT_DECISION_CLOSURE.md](PHASE_6D_3_FINAL_STATE_AND_PRODUCT_DECISION_CLOSURE.md), [PHASE_6D_3_FINAL_DISPATCH_AND_CONCURRENCY_AUDIT.md](PHASE_6D_3_FINAL_DISPATCH_AND_CONCURRENCY_AUDIT.md), [PHASE_6D_3_FINAL_BATCH_LIFECYCLE_AND_LEASE_AUDIT.md](PHASE_6D_3_FINAL_BATCH_LIFECYCLE_AND_LEASE_AUDIT.md), and [PHASE_6D_3_FINAL_TX4_DISPATCH_AND_RECOVERY_AUDIT.md](PHASE_6D_3_FINAL_TX4_DISPATCH_AND_RECOVERY_AUDIT.md) (`ADR-020`).
- **Roadmap Clarification:** `PlanningPage.tsx` (originally sketched as `6D.3` in `PHASE_6D_IMPLEMENTATION_PLAN.md`) was delivered in `6D.2`; `6D.3` is the dedicated Planning-to-Workflow execution integration stage over the existing Phase 2/3A engine, reserving Phase 6E/7 for non-mock tool/worker expansion.

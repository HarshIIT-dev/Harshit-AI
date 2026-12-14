# PAIOS Phase 6 — Personal Intelligence Roadmap

**Status:** Phase 6A Accepted; Phase 6B Implemented & Verified (awaiting human review before Phase 6C)

---

## Subphase Breakdown

### Phase 6A — Personal Intelligence Foundation & Hybrid Context Architecture *(Remediated — Pending Review)*
- **Objective:** Establish the 4-layer read-only Hybrid Personal Context Coordinator (`unified`, `career`, `learning`, `projects`, `personal`, `unclassified`), versioned Pydantic contract (`schema_version = "1.0"`), read-only `GET /api/v1/personal-context` API, and `Personal Context` inspection UI.
- **Database Decision:** Reuses existing Phase 1–5 models (`IdentityProfile`, `Goal`, `GoalMilestone`, `Project`, `ProjectContext`, `ProjectDecision`, `Task`, `MemoryItem`, `MemoryRelationship`) with zero new tables or migrations.
- **Explicit Exclusions:** No goal decomposition, autonomous planning, background monitoring, external integrations, or write endpoints.

### Phase 6B — Goal Intelligence Engine *(Accepted — Verified in 6B, 6B.1 & 6B.2)*
- **Dependencies:** Human review and acceptance of Phase 6A.
- **Scope:** Migrations `0009_phase6b_goal_intelligence` and `0010_phase6b1_audit_remediation`, bounded AI goal decomposition proposals (`goal_proposals`), typed measurable success criteria, normalized milestone DAG dependencies (`goal_milestone_dependencies`), parent-milestone composite FK integrity, centralized `goal.version` planning-state contract (`goal_version.py`), isolated expiry persistence, deterministic authoritative progress/health calculation, PostgreSQL row-locked lifecycle transitions, and `GoalsPage.tsx` integration.

### Phase 6C — Domain Intelligence Foundation *(Audited in 6C.2: PASS — Awaiting Human Acceptance)*
- **Dependencies:** Acceptance of Phase 6A and Phase 6B.
- **Scope:** Strongly typed domain contracts (`schemas/domains.py`), four domain intelligence services (`Career`, `Learning`, `Projects`, `Personal`) over `build_personal_context()` with zero migrations, centralized recursive identity privacy (`identity_privacy.py`), typed `ai_inferred` gap provenance, read-only `/api/v1/domains` endpoints, optional bounded AI advisory fallback, and `DomainsPage.tsx`.

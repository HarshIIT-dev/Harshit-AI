# PAIOS Phase 5 — Memory & Identity Implementation Roadmap

**Status:** Complete (Phases 5A–5F implemented and verified; awaiting Phase 5F human review)

---

## Subphase Breakdown

### Phase 5A — Identity & Memory Architecture Design *(Current — Complete)*
- **Objective:** Produce complete, security-reviewed design specifications for identity, memory taxonomy, PostgreSQL schema, retrieval, Gemini Curator boundary, APIs, and UI.
- **Explicit Exclusions:** Zero code changes, migrations, dependencies, or live agents.

### Phase 5B — Core Memory Data Model & Persistence *(Complete & Audit-Hardened via `0007_phase5b_audit_hardening` — Verified on PostgreSQL 16.16)*
- **Dependencies:** Phase 5A review & approval.
- **Scope:** SQLAlchemy models (`identity_profiles`, `goal_milestones`, `project_contexts`, `project_decisions`, `memory_items`, `memory_revisions`, `memory_relationships`, `memory_access_logs`, `memory_feedback`), Alembic migration `0006`, deterministic sensitivity scanner, and CRUD/cascade deletion services.
- **Tests:** Migration upgrade/downgrade on PostgreSQL 16 + SQLite, FK/check constraints, hard-delete cascade completeness, owner isolation, concurrent revision updates.
- **Acceptance Criteria:** `0006` upgrades/downgrades cleanly on PostgreSQL 16; deletion removes 100% of child rows.

### Phase 5C — Memory Admission, Curator & Lifecycle *(Complete & Audit-Hardened — Verified on PG 16.16 & Live Gemini Eval)*
- **Dependencies:** Phase 5B.
- **Scope:** `MemoryCurator` typed Pydantic proposal schema (`extra="forbid"`), deterministic Admission Gate (confidence, provenance, deduplication, conflict detection, working-memory TTL enforcement), and workflow-completion proposal hook.
- **Tests:** Sensitive-data rejection tests, conflict/poisoning tests, `ai_inferred` cannot overwrite `user_stated`, TTL expiration tests, mocked Curator outputs.
- **Exclusions:** No automatic silent persistence of sensitive PII or unconfirmed assumptions.

### Phase 5D — Retrieval & Gemini Context Integration *(Complete & Audit-Hardened — Verified on PG 16.16)*
- **Dependencies:** Phase 5B, 5C.
- **Scope:** PostgreSQL FTS (`TSVECTOR` + GIN) retrieval pipeline, composite ranking, token-budget trimmer (`<= 1200` tokens), `memory_access_logs` recording, and `<untrusted_memory_context>` injection into `Orchestrator`/`Researcher`/`Strategist`/`Planner` (excluding `Verifier`).
- **Tests:** Precision/recall fixture suite, token-budget enforcement, prompt-injection resistance (malicious stored memory cannot alter plan authorization), cross-user retrieval isolation.

### Phase 5E — Memory Management UI and User Controls *(Complete & Audit-Hardened — Verified on PG 16.16 & Vitest)*
- **Dependencies:** Phase 5B–5D APIs.
- **Scope:** REST endpoints (`/api/v1/identity`, `/api/v1/memories`, milestones/project-context routes) and React `MemoryPage.tsx` (search, filters, confirm/reject candidates, edit with revision history, feedback controls, archive vs permanent delete confirmation, retrieval explanation drawer).
- **Tests:** API auth/CSRF/ownership tests + Vitest component & workflow tests + `tsc` + Vite build.

### Phase 5F — Memory Evaluation, Quality Assurance & Reliability Hardening *(Complete — Verified on SQLite & PostgreSQL 16)*
- **Dependencies:** Phase 5B–5E.
- **Scope:** Independent audit of memory poisoning, deletion completeness, PostgreSQL 16 concurrency, opt-in live Gemini Curator/retrieval evaluation suite (`PAIOS_RUN_LIVE_GEMINI_TESTS=1`), and performance measurements.
- **Acceptance Criteria:** Zero critical/high security findings; deterministic CI suite passes without live API calls; live evaluation meets precision/safety thresholds.

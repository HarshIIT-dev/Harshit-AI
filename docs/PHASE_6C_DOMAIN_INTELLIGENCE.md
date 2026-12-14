# PAIOS Phase 6C — Domain Intelligence Foundation

**Date:** 2026-12-14  
**Scope:** Phase 6C (Domain Intelligence Layer for `career`, `learning`, `projects`, and `personal`)  
**Status:** Implemented & Verified (awaiting independent review and human acceptance before Phase 6D)

---

## 1. Architecture Overview

Phase 6C builds directly on Phase 6A (`build_personal_context()`) and Phase 6B (`compute_goal_progress()`, `compute_goal_health()`, `get_milestone_dependency_graph()`), introducing a read-only, advisory Domain Intelligence layer without duplicating persistent entities or requiring database migrations:

```text
Unified Identity (IdentityProfile / User)
    |
Personal Context Coordinator (build_personal_context)
    |
Domain Intelligence Layer (Career, Learning, Projects, Personal)
    |
Shared Operational Infrastructure (Goals, Milestones, Projects, Tasks, Memory)
```

- **No Database Migration:** Existing Phase 1–6B.2 tables (`goals`, `goal_milestones`, `goal_milestone_dependencies`, `projects`, `project_contexts`, `project_decisions`, `tasks`, `memory_items`, `identity_profiles`) already store all required domain associations and indexes.

---

## 2. Domain Contracts & Classification Rules

- **Contracts (`backend/app/schemas/domains.py`):**
  - `PrimaryDomain = Literal["career", "learning", "projects", "personal"]`
  - `DomainContextResponse`: composes `UnifiedIdentityContext`, `ContextGoalItem`, `GoalHealthResponse`, `ContextMilestoneItem`, `MilestoneDependencyGraphResponse`, `ContextProjectItem`, `ContextTaskItem`, `ContextDecisionItem`, `ContextMemoryItem`, `DomainCommitmentItem`, `DomainBlockerItem`, `ContextContradictionItem`, `MissingInformationItem`, `deterministic_observations`, `ai_recommendations`, `provider_status`, `domain_focus` (`CareerDomainFocus` | `LearningDomainFocus` | `ProjectsDomainFocus` | `PersonalDomainFocus`), and `ContextLimitsMetadata`.
  - `DomainListResponse` & `DomainSummaryResponse`: bounded per-domain metrics plus explicit `unclassified_counts`.
- **Classification Rules:** Reuses Phase 6A deterministic classification (`resolve_goal_domain()`, `resolve_project_domain()`, `resolve_task_domain()`, `resolve_memory_domain()`). Unlinked or ambiguous records remain `unclassified` and are **never** silently placed into `personal`.

---

## 3. Four Domain Intelligence Services (`backend/app/services/domain_intelligence.py`)

All four services implement `DomainIntelligenceService`:
1. **`CareerIntelligenceService`:** Organizes career goals, skills (`UnifiedIdentityContext.skills`), explicitly recorded `target_roles`, verified credentials/certifications, career projects, and skill gaps without fabricating job applications or interviews.
2. **`LearningIntelligenceService`:** Organizes learning subjects/courses, deadlines/assessments, evidence-backed completed milestones, and knowledge gaps with an explicit `mastery_disclaimer` (task completion != subject mastery).
3. **`ProjectsIntelligenceService`:** Reuses `Project`, `ProjectContext` (`technology_stack_json`, `current_blockers_json`), and `ProjectDecision` without autonomous repository/shell access.
4. **`PersonalIntelligenceService`:** Organizes personal goals, commitments, and non-sensitive `IdentityProfile` preferences/constraints (filtering sensitive keys like `api_key`, `token`, `password`, `medical`).

### Deterministic vs. Model-Generated Information
- Core domain context, progress, health, blockers, commitments, and `deterministic_observations` (`provenance_type="system_derived"`) are 100% deterministic.
- Optional AI advisory (`include_ai=true`) uses `ModelProvider.generate_structured()` with `ROLE_SYSTEM_PROMPTS["domain_intelligence"]` + `build_untrusted_user_prompt()` and `DomainRecommendationProposal`. On `ProviderError` / `ProviderTimeoutError`, it safely returns `ai_recommendations=[]` and `provider_status="unavailable_fallback_deterministic"`.

---

## 4. API Endpoints & Frontend

- **Read-Only API (`backend/app/api/v1/domains.py`):**
  - `GET /api/v1/domains` — Summaries for all 4 domains + `unclassified_counts`.
  - `GET /api/v1/domains/{domain}/context` — Full domain context (`q`, `max_items`, `max_serialized_bytes`, `include_ai`), rejecting unknown domains or query parameters with `422`.
  - `GET /api/v1/domains/{domain}/summary` — Lightweight deterministic summary.
- **Frontend (`frontend/src/pages/DomainsPage.tsx`, `Layout.tsx`, `App.tsx`):**
  - Added **Domains** navigation tab, 4-domain overview strip, explicit unclassified notice, domain tabs, search filter, `AI Advisory` toggle, `AbortController`/sequence guard for stale requests, and clear `Deterministic Fact` vs `AI-Inferred` badges.

---

## 5. Performance & Sequential Verification

- **PostgreSQL 16 Bounded Retrieval (`test_pg_phase6c_domain_isolation_and_bounded_performance`):** Seeded 4 domains, 40 confirmed memories, 10 unconfirmed memories, and 10 foreign-user memories in `paios_test`. `list_domains_overview(max_items=10)` and `get_domain_service("projects").build_context(max_items=10, max_serialized_bytes=32768)` completed cleanly within bounded latency (`9.75s` total test including Alembic setup/teardown; `< 1000ms` query budgets enforced), returning `<= 10` memories per domain without full-table retrieval.

| Check | Command | Result | Exit Code |
| :--- | :--- | :--- | :---: |
| 1. Ruff lint | `.\.venv\Scripts\ruff.exe check app ../tests/backend ../tests/integration ../tests/evaluation` | `All checks passed!` | `0` |
| 2. Mypy typecheck | `.\.venv\Scripts\mypy.exe app ../tests/evaluation` | `Success: no issues found in 75 source files` | `0` |
| 3. Phase 6C unit tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend/test_phase6c_domain_intelligence.py -v` | `3 passed` (3.60s) | `0` |
| 4. PG 16 Phase 6C test | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration/test_pg_phase6c_domain_intelligence.py -v` | `1 passed` (9.75s) | `0` |
| 5. Full PG 16 integration | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration -q` | `33 passed` (4m3s) | `0` |
| 6. Full backend suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend -q` | `96 passed, 2 skipped` (opt-in live Gemini) (1m32s) | `0` |
| 7. Memory eval suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/evaluation/memory -q` | `11 passed, 1 skipped` (opt-in live Gemini) (56s) | `0` |
| 8. Frontend typecheck | `npm run typecheck` | `tsc -b --noEmit` passed | `0` |
| 9. Frontend tests | `npm test -- --run` | `5 test files, 17 passed` (3.70s) | `0` |
| 10. Frontend build | `npm run build` | `tsc -b && vite build` succeeded (`dist/assets/index-nNZt0Ipl.js`) | `0` |

---

## 6. Known Limitations & Deferred Work

- Domain intelligence is strictly read-only and advisory in Phase 6C; creating or modifying goals, milestones, projects, tasks, or memories remains on their respective CRUD/approval APIs.
- Live Gemini API tests remain opt-in (`2` skipped in `tests/backend`, `1` skipped in `tests/evaluation/memory`).
- External job-board, calendar, email, and autonomous repository integrations are explicitly deferred beyond Phase 6C.

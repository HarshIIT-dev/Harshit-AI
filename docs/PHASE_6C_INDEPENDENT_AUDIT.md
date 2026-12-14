# PAIOS Phase 6C — Independent Architecture, Security & Reliability Audit

**Audit Date:** 2026-12-14  
**Scope:** Read-only independent audit of Phase 6C (Domain Intelligence Foundation)  
**Verdict:** **PASS WITH CONDITIONS** *(0 Critical, 0 High, 2 Medium, 3 Low)*  
**Safe to Accept:** **Conditional** — address `6C-M01` (recursive sensitive-data redaction + `identity_summary` filtering) and `6C-M02` (`ai_inferred` provenance tagging on `identified_skill_gaps` / `identified_knowledge_gaps`) before final sign-off.

---

## 1. Executive Verdict

Phase 6C cleanly reuses Phase 6A (`build_personal_context()`) and Phase 6B (`compute_goal_progress()`, `compute_goal_health()`, `get_milestone_dependency_graph()`) with zero database migrations, strict owner-scoped APIs, read-only execution (`record_access=False`, zero audit/entity mutations), and deterministic fallback when the AI provider fails.

No **Critical** or **High** vulnerabilities were found: cross-user isolation, confirmed/unexpired memory filtering, unclassified-record isolation from `personal`, and read-only guarantees all hold. Two **Medium** hardening gaps (`6C-M01`, `6C-M02`) and three **Low** observations (`6C-L01`–`6C-L03`) are documented below.

---

## 2. Findings Grouped by Severity

- **Critical:** None.
- **High:** None.
- **Medium:**
  1. **6C-M01 — Shallow sensitive-key blocklist & unfiltered `identity_summary` (`backend/app/services/domain_intelligence.py:397, 617-637`):**
     - `PersonalIntelligenceService._build_domain_focus()` filters only top-level keys of `ctx.identity.preferences` and `ctx.identity.constraints` against `_SENSITIVE_KEY_TOKENS`. Nested dicts/lists (e.g. `{"auth": {"api_key": "..."}}`) or credential values under innocuous keys (e.g. `{"note": "Bearer ..."}`) are not recursively screened with `screen_memory_sensitivity()`.
     - Additionally, `DomainContextResponse.identity_summary` (`line 397`) returns the unfiltered `ctx.identity` (`UnifiedIdentityContext`) across all four domains, exposing raw `preferences` and `constraints` even when `PersonalDomainFocus` redacts top-level keys.
     - **Recommended Remediation:** Apply recursive key + `screen_memory_sensitivity()` value redaction (or an explicit safe-key allowlist) to `identity_summary.preferences` / `constraints` as well as `PersonalDomainFocus`.
  2. **6C-M02 — Unlabeled AI-inferred `identified_gaps` inside `domain_focus` (`backend/app/services/domain_intelligence.py:338, 391, 412, 526, 567`):**
     - When `include_ai=true`, `DomainRecommendationProposal.identified_gaps` strings are placed into `CareerDomainFocus.identified_skill_gaps` (`line 526`) and `LearningDomainFocus.identified_knowledge_gaps` (`line 567`) as plain `list[str]` without a `provenance_type="ai_inferred"` wrapper.
     - **Recommended Remediation:** Represent AI-identified gaps as `DomainObservation(kind="ai_recommendation", provenance_type="ai_inferred")` or keep them exclusively in `ai_recommendations`.
- **Low:**
  1. **6C-L01 — 5x `build_personal_context()` passes in `list_domains_overview()` (`domain_intelligence.py:653-670`) & per-goal queries (`lines 125-145`):** `list_domains_overview()` runs 1 unified pass plus 4 per-domain passes, and `_collect_domain_intelligence_data()` runs `compute_goal_health()` + `get_milestone_dependency_graph()` per active goal. Measured on PG 16 (`paios_test`, 4 goals + 40 memories): `overview_ms=257.40 ms` vs `ctx_ms=41.66 ms`.
  2. **6C-L02 — Pre-domain `limit(50)` in `personal_context.py:616` when `q` is empty:** Fetches the 50 most recently updated confirmed memories across all domains before filtering by `selected_domains`, which can omit older domain memories if >50 recent memories exist in other domains.
  3. **6C-L03 — Unrendered sections & untested abort race in `DomainsPage.tsx` (`frontend/src/pages/DomainsPage.tsx:220-340`):** `tasks`, `projects`, `milestones`, `memories`, and `outstanding_commitments` are fetched in `DomainContextResponse` but not rendered in `DomainsPage.tsx`, and `DomainsPage.test.tsx` does not explicitly test `AbortController` stale-request cancellation.

---

## 3. Architecture & Domain Classification Matrix

| Record Type | Source Field / Relationship | Classification Rule (`personal_context.py`) | Fallback Behavior |
| :--- | :--- | :--- | :--- |
| **Goal** | `Goal.category` | Exact lowercase map (`career`/`work`/`job`/`professional` -> `career`; `learning`/`study`/`education`/`academic`/`research` -> `learning`; `projects`/`project`/`engineering`/`technical` -> `projects`; `personal`/`health`/`finance`/`life` -> `personal`) | `unclassified` |
| **Milestone** | `GoalMilestone.goal_id` | Inherits parent `Goal` domain (`goal_domain_map[ms.goal_id]`) | Excluded if parent goal excluded |
| **Project** | `Project.goal_id` | Inherits linked `Goal` domain if present | `unclassified` |
| **ProjectDecision** | `ProjectDecision.project_id` | Inherits linked `Project` domain (`status IN ('proposed', 'accepted')`) | Excluded if parent project excluded |
| **Task** | `Task.goal_id`, `Task.project_id` | Inherits matching `goal_id` / `project_id` domain; conflicting domains -> `unclassified` | `unclassified` |
| **MemoryItem** | `goal_id`, `project_id`, `category` | Confirmed, active, unexpired only; inherits matching `goal_id`/`project_id` domain; `category == "project"` -> `projects`; conflicting -> `unclassified` | `unclassified` |

---

## 4. Security, Gemini Advisory, API & Frontend Assessment

- **Memory Security (`personal_context.py:576-617`):** Enforces `user_id == user.id`, `status == "active"`, `confirmation_status == "confirmed"`, unexpired `expires_at`, and `record_access=False`. Contradictions are preserved via `unresolved_contradictions` and surfaced as `DomainBlockerItem(severity="conflict")`.
- **Gemini Advisory (`domain_intelligence.py:259-340`, `prompts.py:114-127`):** `DomainRecommendationProposal` (`extra="forbid"`, `max_length=5`) is framed with `build_untrusted_user_prompt()`, maps `observations`/`recommendations` strictly to `ai_recommendations` (`provenance_type="ai_inferred"`), never mutates DB state, and falls back to `provider_status="unavailable_fallback_deterministic"` with `ai_recommendations=[]` on `ProviderError`/`ProviderTimeoutError`.
- **API & Read-Only (`domains.py:32-115`):** All 3 endpoints require `get_current_user` (`401` unauthenticated), reject unknown `PrimaryDomain` and unknown query params (`422`), and execute zero writes/commits/rollbacks.
- **Frontend (`DomainsPage.tsx`):** Cleanly separates `Deterministic Fact` and `AI-Inferred` badges, displays `"Not yet measurable"` when `completion_percentage` is `null`, shows explicit `Unclassified Records` notice, and uses `AbortController` + `seqRef` against stale responses.

---

## 5. Verification Evidence (Rerun During Audit vs Previously Reported)

### Rerun During This Independent Audit
| Check | Command | Result | Exit Code |
| :--- | :--- | :--- | :---: |
| PG 16 Latency Diagnostic | `.\.venv\Scripts\python.exe -c "..."` (`paios_test`, 4 goals + 40 memories) | `overview_ms=257.40`, `ctx_ms=41.66` | `0` |
| PG 16 Phase 6C Integration | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration/test_pg_phase6c_domain_intelligence.py -v` | **1 passed** (9.63s) | `0` |
| Phase 6C Unit & API Suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend/test_phase6c_domain_intelligence.py -v` | **3 passed** (3.76s) | `0` |
| Frontend `DomainsPage` | `npm run typecheck; npm test -- --run src/test/DomainsPage.test.tsx` | `tsc` clean; **2 passed** (3.17s) | `0` |

### Previously Reported in Phase 6C (Not Rerun in Full During This Audit)
- Ruff (`All checks passed!`, exit `0`), Mypy (`0` issues in `75` files, exit `0`), full `tests/integration` (`33 passed`, exit `0`), full `tests/backend` (`96 passed, 2 skipped`, exit `0`), `tests/evaluation/memory` (`11 passed, 1 skipped`, exit `0`), and full frontend `vitest` (`17 passed`) / `vite build` (exit `0`).

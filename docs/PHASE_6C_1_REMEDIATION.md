# PAIOS Phase 6C.1 — Domain Privacy and Provenance Remediation

**Date:** 2026-12-14  
**Scope:** Remediation of `6C-M01`, `6C-M02`, and review of `6C-L01`–`6C-L03` from [PHASE_6C_INDEPENDENT_AUDIT.md](PHASE_6C_INDEPENDENT_AUDIT.md)  
**Status:** Implemented & Verified (awaiting independent review and explicit human acceptance before Phase 6D)

---

## 1. Summary of Changes

1. **6C-M01 — Centralized Recursive Identity-Context Privacy Boundary (`backend/app/services/identity_privacy.py`):**
   - Replaced the shallow top-level key blocklist in `PersonalIntelligenceService` with `sanitize_identity_for_domain()` and `sanitize_identity_value()`.
   - **Recursive screening:** Traverses nested dicts and lists up to `MAX_IDENTITY_SANITIZE_DEPTH = 6` (deeper structures are omitted fail-closed), normalizes keys case-insensitively against `_SENSITIVE_KEY_TOKENS`, screens every string value (both standalone and `key=value`) via `screen_memory_sensitivity()`, and omits containers whose children were all redacted. Never logs raw secret values and never mutates stored `IdentityProfile` records.
   - **Domain-specific allowlist:** Enforces strict per-domain allowlists for `preferences` and `constraints`, excludes `reserved_decisions`, restricts `skills` to `career`/`learning`/`projects` (excluded from `personal`), and applies `sanitize_identity_for_domain()` to `DomainContextResponse.identity_summary` as well as `PersonalDomainFocus`.
2. **6C-M02 — Typed Provenance for AI-Inferred Gaps (`backend/app/schemas/domains.py`, `backend/app/services/domain_intelligence.py`, `frontend/src/`):**
   - Changed `CareerDomainFocus.identified_skill_gaps` and `LearningDomainFocus.identified_knowledge_gaps` from `list[str]` to `list[DomainObservation]`.
   - `_generate_advisory_insights()` wraps model-proposed `identified_gaps` strings in `DomainObservation(kind="ai_recommendation", provenance_type="ai_inferred", title="AI-Inferred Gap", ..., confidence=0.6)`, preventing the model from setting `user_stated` or `confirmed` provenance.
   - Updated [DomainsPage.tsx](file:///d:/Harshit%20AI/frontend/src/pages/DomainsPage.tsx) to render `identified_skill_gaps` and `identified_knowledge_gaps` with an explicit `AI-Inferred` badge.
3. **Review of Low Findings (`6C-L01`, `6C-L02`, `6C-L03`):**
   - **6C-L01 (Documented Decision):** Kept per-domain `build_summary()` calls in `list_domains_overview()` rather than merging into a single `unified` pass so per-domain `max_items` bounds and deterministic classification remain identical (`overview_ms=257.40 ms` on PG 16).
   - **6C-L02 (Fixed in `backend/app/services/personal_context.py:615-642`):** When `options.query` is empty and `options.scope in ("career", "learning", "projects", "personal")`, pre-filters `MemoryItem` by matching `goal_id`, `project_id`, or `category == "project"` in SQL **before** `.limit(50)`, preventing unrelated-domain memories from crowding out domain memories.
   - **6C-L03 (Tested):** Added an explicit stale-request regression test in [DomainsPage.test.tsx](file:///d:/Harshit%20AI/frontend/src/test/DomainsPage.test.tsx) proving an older deferred response cannot overwrite a newer domain view; `tasks`, `projects`, `milestones`, `memories`, and `outstanding_commitments` remain intentionally lightweight on `DomainsPage` to avoid duplicating dedicated CRUD pages.

---

## 2. Sequential Verification Results

| Check | Command | Result | Exit Code |
| :--- | :--- | :--- | :---: |
| 1. Ruff lint | `.\.venv\Scripts\ruff.exe check app ../tests/backend ../tests/integration ../tests/evaluation` | `All checks passed!` | `0` |
| 2. Mypy typecheck | `.\.venv\Scripts\mypy.exe app ../tests/evaluation` | `Success: no issues found in 76 source files` | `0` |
| 3. Phase 6C unit tests | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend/test_phase6c_domain_intelligence.py -v` | `4 passed` (6.28s) | `0` |
| 4. PG 16 Phase 6C test | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration/test_pg_phase6c_domain_intelligence.py -v` | `1 passed` (9.80s) | `0` |
| 5. Full PG 16 integration | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration -q` | `33 passed` (4m3s) | `0` |
| 6. Full backend suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend -q` | `97 passed, 2 skipped` (opt-in live Gemini) (1m40s) | `0` |
| 7. Memory eval suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/evaluation/memory -q` | `11 passed, 1 skipped` (opt-in live Gemini) (53s) | `0` |
| 8. Frontend typecheck | `npm run typecheck` | `tsc -b --noEmit` passed | `0` |
| 9. Frontend tests | `npm test -- --run` | `5 test files, 18 passed` (5.11s) | `0` |
| 10. Frontend build | `npm run build` | `tsc -b && vite build` succeeded (`dist/assets/index-B-WhIAKX.js`) | `0` |

---

## 3. Remaining Limitations

- Unknown keys in `IdentityProfile.preferences` / `constraints` are excluded by the per-domain allowlist; new domain preference keys require updating `_DOMAIN_ALLOWED_PREFERENCE_KEYS` / `_DOMAIN_ALLOWED_CONSTRAINT_KEYS` in `identity_privacy.py`.
- Live Gemini API tests remain opt-in (`2` skipped in `tests/backend`, `1` skipped in `tests/evaluation/memory`).

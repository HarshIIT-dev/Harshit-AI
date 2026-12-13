# PAIOS Phase 5C — Independent Security and Admission Integrity Audit

**Date:** 2026-12-12  
**Scope:** Independent adversarial audit of `backend/app/services/memory_admission.py`, `backend/app/services/memory_curation.py`, `backend/app/services/memory_sensitivity.py`, `backend/app/services/memory.py`, `prompts.py`, `provider.py`, and Phase 5C unit/PostgreSQL tests.

---

## 1. Audit Findings & Fixes

### Finding 1 — `confirm_candidate_memory()` Lacked Revalidation & Idempotency (**High — Fixed**)
- **Evidence:** Prior to this audit, `confirm_candidate_memory()` (`backend/app/services/memory_admission.py`) delegated directly to `memory.confirm_memory()`, which:
  - Did not lock the owner's `users` row (`SELECT ... FOR UPDATE`) on PostgreSQL to serialize concurrent confirm vs archive/delete/duplicate admission.
  - Did not reject `archived`/`superseded` items or non-working items with expired `expires_at`.
  - Did not re-run `screen_memory_sensitivity()`, duplicate checks against other `active` memories, or late-arriving conflict checks.
  - Emitted duplicate `memory.confirmed` audit events on repeated confirmation calls.
- **Fix Implemented:** Hardened `confirm_candidate_memory()` to:
  1. Lock `users.id` (`FOR UPDATE`) on PostgreSQL.
  2. Return idempotently when already `active`/`confirmed` (or `archived`/`rejected`).
  3. Reject `archived`/`superseded` and any expired `expires_at <= now` item.
  4. Re-run `screen_memory_sensitivity()` (rejecting and auditing safely if blocked).
  5. Reject confirmation if an equivalent `active` duplicate appeared (`MemoryPersistenceError`).
  6. Detect late-arriving conflicts against `active` memories, creating a `contradicts` `MemoryRelationship` while preserving both records intact.

### Finding 2 — Conflict Resolution vs Confirmation Semantics (**Informational — Clarified & Tested**)
- Confirming a conflicting candidate (`confirm=True`) means the user confirms the candidate's factual provenance as `user_confirmed`; it **never** modifies, overwrites, or deletes the existing conflicting `user_stated`/`active` memory. Both records and their `contradicts` link remain preserved until an explicit conflict-resolution policy is applied.

---

## 2. Guarantees Verified

- **Idempotency & Concurrency:** PostgreSQL 16 tests (`test_pg_phase5c_concurrent_duplicate_admission_serialized`, `test_pg_phase5c_concurrent_confirm_archive_and_delete`) verify via `ThreadPoolExecutor` that concurrent duplicate admissions produce 1 row (`ACCEPT` + `DUPLICATE`), concurrent confirmations are idempotent (1 `memory.confirmed` audit event), and simultaneous confirm vs archive/delete serialize cleanly via owner-row locking (`SELECT ... FOR UPDATE`). *(Note: guarantees serialized per-user admission on PostgreSQL; SQLite unit tests run sequentially.)*
- **Privacy & Sensitivity:** `screen_memory_sensitivity()` runs deterministically before persistence and rejects secrets/API keys/JWTs/PEM keys/cards/SSNs/medical disclosures without echoing matched secret material into logs, exceptions, or `audit_events`.
- **Curator Boundaries:** `"memory_curator"` uses `ModelProvider.generate_structured()` with `extra="forbid"` schemas, has zero DB/tool/approval access, and cannot promote `ai_inferred` or non-direct channels into `user_stated`/`user_confirmed`.

---

## 3. Verification Results (Actual Counts)

| Check | Command (working dir) | Exact Result | Exit Code |
| --- | --- | --- | --- |
| Backend unit & security suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend -v` (`backend/`) | **76 passed, 2 skipped** (opt-in live Gemini tests skipped in CI mode) | `0` |
| Opt-in live Gemini curation eval | `$env:PAIOS_RUN_LIVE_GEMINI_TESTS='1'; ... -k live -v` (`backend/`) | **1 passed, 5 deselected** | `0` |
| PostgreSQL 16 integration & concurrency | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration -v -m postgres` (`backend/`) | **19 passed** (`paios_test`, `138.60s`) | `0` |
| Ruff lint | `.\.venv\Scripts\ruff.exe check app ../tests` (`backend/`) | **All checks passed!** | `0` |
| Mypy typecheck | `.\.venv\Scripts\mypy.exe app` (`backend/`) | **Success: no issues found in 52 source files** | `0` |
| Frontend typecheck, Vitest, build | `npm run typecheck; npm test; npm run build` (`frontend/`) | **tsc 0 errors, 5 passed Vitest, vite build 1.46s** | `0` |

---

## 4. Remaining Limitations & Final Recommendation

- **Limitations:** Deterministic duplicate/conflict heuristics rely on normalized text, title, key-value, and preference-prefix matching; nuanced semantic contradictions across unrelated phrasing depend on the Curator flagging `potential_conflict_with_id` or future Phase 5D retrieval.
- **Final Recommendation:** **ACCEPT PHASE 5C** — All audit findings are fixed and verified across unit, security, live PostgreSQL 16 concurrency, opt-in live Gemini evaluation, Ruff, Mypy, and frontend checks. Ready for human review before Phase 5D.

# PAIOS Phase 5C — Intelligent Memory Curation and Deterministic Admission Engine

**Date:** 2026-12-12  
**Status:** Implemented & verified against mock provider, live PostgreSQL 16 (`paios_test`), and opt-in live Gemini evaluation (`PAIOS_RUN_LIVE_GEMINI_TESTS=1`).

---

## 1. Architecture & Component Boundaries

```text
Untrusted Input -> Memory Curator (Gemini/Mock, proposal-only)
                -> Sensitivity Screening (deterministic, no LLM)
                -> Provenance & Trust Validation (TrustedSourceContext)
                -> Duplicate & Conflict Detection (owner-scoped SQL)
                -> Deterministic Admission Gate (ACCEPT | PENDING_CONFIRMATION | REJECT | DUPLICATE | CONFLICT)
                -> Phase 5B Persistence Service (memory.py)
```

Gemini **proposes**; the backend **decides** and persists. No Alembic migration was required because Phase 5B (`0006` + `0007`) already supports `pending`/`active`/`archived`, `confirmed`/`unconfirmed`, `provenance_type`, `source_trust`, `confidence`, and `contradicts` relationships.

---

## 2. Components Implemented

### 2.1 Memory Curator (`backend/app/services/memory_curation.py`, `prompts.py`, `provider.py`)
- Added `"memory_curator"` role to `ROLE_SYSTEM_PROMPTS` (`prompts.py`) and `DeterministicMockProvider` (`provider.py`).
- Strict `extra="forbid"` schemas: `MemoryCandidateProposal` and `MemoryCurationProposal` (`max_length=10` candidates).
- `curate_memory_candidates()` wraps untrusted source text and capped existing memory summaries via `build_untrusted_user_prompt()` and invokes `ModelProvider.generate_structured()` with bounded retries on retryable errors.
- Curator has **zero** database access, tool execution, or approval/admission authority.

### 2.2 Deterministic Sensitivity Screening (`backend/app/services/memory_sensitivity.py`)
- `screen_memory_sensitivity(title, content)` runs independently of Gemini before any persistence.
- Detects API key prefixes (`AIza`, `sk-`, `ghp_`, `AKIA`, `AQ.`, `xox*`), PEM private keys, JWT/Bearer tokens, credential assignments (`password=...`, `api_key=...`), Luhn-validated payment card numbers, SSN/labeled government IDs, financial routing/IBANs, and sensitive medical disclosures.
- Returns safe `reason_codes` and `category_flags` only—never logs or stores rejected secret content.

### 2.3 Provenance, Duplicate & Conflict Detection, and Admission Gate (`backend/app/services/memory_admission.py`)
- **`validate_provenance_and_trust()`:** Derives authoritative `(provenance_type, source_trust)` from `TrustedSourceContext.source_channel`. Never lets Gemini promote `ai_inferred`, `workflow`, `document`, or `external_import` to `user_stated` or `user_confirmed`.
- **`detect_duplicate_and_conflict()`:** Queries only the authenticated owner's active/pending non-expired `MemoryItem` rows. Detects normalized `content_hash`/text duplicates and preference/title contradictions (`CONFLICTS_WITH_USER_STATED` when an inferred candidate conflicts with `user_stated`/`user_confirmed`).
- **`evaluate_and_admit_candidate()`:** On PostgreSQL, locks the owner's `users` row (`SELECT ... FOR UPDATE`) to serialize concurrent duplicate admissions. Returns `REJECT`, `DUPLICATE`, `CONFLICT` (creates `pending` candidate + `contradicts` link without overwriting existing memory), `PENDING_CONFIRMATION` (`pending` + `unconfirmed`), or `ACCEPT` (`active` + `confirmed`).
- **`confirm_candidate_memory()`:** Owner-scoped wrapper around `memory.confirm_memory()`.

---

## 3. Verification Summary

- **Unit & Security Suite (`tests/backend`):** `75 passed, 2 skipped` (CI mode); `test_phase5c_curation_and_admission.py` passes all deterministic tests plus opt-in `test_live_gemini_memory_curation_eval` when `PAIOS_RUN_LIVE_GEMINI_TESTS=1`.
- **PostgreSQL 16 Integration & Concurrency (`tests/integration`):** `18 passed` on `paios_test`, including `test_pg_phase5c_admission_confirmation_and_rollback` and `test_pg_phase5c_concurrent_duplicate_admission_serialized`.
- **Deferred:** PostgreSQL FTS retrieval (`Phase 5D`), public `/api/v1/memories` REST APIs & `MemoryPage.tsx` UI (`Phase 5E`).

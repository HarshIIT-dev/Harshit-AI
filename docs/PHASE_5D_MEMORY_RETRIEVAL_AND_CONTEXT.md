# PAIOS Phase 5D — Memory Retrieval and Safe Agent Context Injection

**Date:** 2026-12-12  
**Migration:** `0008_phase5d_memory_fts` (revises `0007_phase5b_audit_hardening`)  
**Status:** Implemented & verified against unit/security tests, live PostgreSQL 16.16 (`paios_test`), Ruff, Mypy, and frontend regression checks.

---

## 1. Retrieval & Indexing Architecture

- **PostgreSQL 16 FTS (`0008_phase5d_memory_fts`):** Added generated `TSVECTOR` column `search_vector` (`setweight(title, 'A') || setweight(content, 'B')`, `STORED`) and GIN index `ix_memory_items_search_vector` on `memory_items`.
- **SQLite Unit-Test Compatibility:** In `backend/app/services/memory_retrieval.py`, PostgreSQL uses `func.to_tsquery("english", ...)` with `@@` and `func.ts_rank_cd`, while SQLite uses parameterized token-overlap lexical scoring.
- **No Vector DB / Embeddings:** Strictly lexical retrieval (no `pgvector`, embeddings, Redis, or external search services).

---

## 2. Eligibility Filtering & Deterministic Ranking

Every retrieval query enforces in SQL before ranking:
1. `user_id == current_user.id` (cross-user `project_id`/`goal_id` fails closed with `MemoryNotFoundError`).
2. `status == 'active'` and `confirmation_status == 'confirmed'`.
3. `expires_at IS NULL OR expires_at > NOW()` (working memory never returned after expiry).
4. Optional `categories` filter across `semantic`, `episodic`, `procedural`, `project`, `goal`, `working`.

**Normalized Ranking Formula:**
$$\text{score} = 0.45 \cdot \text{fts\_rank} + 0.25 \cdot \text{scope\_boost} + 0.15 \cdot \text{trust\_weight} + 0.15 \cdot \text{recency\_decay}$$
- `fts_rank`: normalized into `[0.0, 1.0]` (`r / (1 + r)` on PostgreSQL; token overlap ratio on SQLite).
- `scope_boost`: `1.0` on matching `project_id` or `goal_id`, else `0.0`.
- `trust_weight`: provenance-derived (`user_stated=1.0`, `user_confirmed=0.95`, `document_derived=0.70`, `workflow_derived=0.65`, `external_import=0.50`, `ai_inferred=0.35`), separate from `confidence`.
- `recency_decay`: `exp(-0.02 * age_days)` clamped to `[0.0, 1.0]`.
- Conflicting memories (`MemoryRelationship.relation_type == 'contradicts'`) are flagged (`has_conflict=True`, `conflicting_memory_ids`) rather than merged or resolved.

---

## 3. Token-Budgeted Context Builder & Safe Agent Injection

- **Context Builder (`backend/app/services/memory_context.py`):**
  - Enforces `MAX_RETRIEVED_MEMORIES = 10` and `MAX_MEMORY_CONTEXT_TOKENS = 1200` using deterministic conservative `estimate_tokens()` (`~3 chars/token`).
  - Never truncates an item mid-sentence or strips provenance; items that exceed the remaining budget are omitted with `omission_reasons` (`MAX_ITEMS_LIMIT`, `TOKEN_BUDGET_EXCEEDED`).
- **Orchestration Integration (`backend/app/orchestration/engine.py`, `prompts.py`):**
  - Injects `<untrusted_memory_context>` (escaped via `_escape_delimiters()`) into `orchestrator`, `researcher`, `strategist`, and `planner`.
  - **Verifier Isolation:** `verifier` receives **no** `<untrusted_memory_context>` and **no** `MEMORY CONTEXT RULES`, validating execution strictly against `expected_output`, `verification_criteria`, and `execution_records`.
- **Access Logging:** `memory_access_logs` (`operation_type='retrieval'`) and `audit_events` (`memory.retrieved`) record counts, IDs, and outcome without duplicating raw memory content or queries.

---

## 4. Verification & Performance

- **PostgreSQL 16 Synthetic Performance (`test_pg_phase5d_fts_index_isolation_expiry_and_perf`):** Queried 240+ seeded rows with `TSVECTOR` + GIN index well under the `2000ms` test bound (`21 passed` in `tests/integration`).
- **Unit & Security Suite (`tests/backend`):** `79 passed, 2 skipped` (opt-in live Gemini tests skipped in CI mode).
- **Known Limitations:** Lexical FTS only (no semantic synonym matching); conflict flags require user/Phase 5E UI resolution.

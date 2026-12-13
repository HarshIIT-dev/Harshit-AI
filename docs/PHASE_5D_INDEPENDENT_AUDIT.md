# PAIOS Phase 5D — Independent Retrieval Integrity and Security Audit

**Date:** 2026-12-12  
**Scope:** Independent adversarial audit of `memory_retrieval.py`, `memory_context.py`, `0008_phase5d_memory_fts.py`, `prompts.py`, `engine.py`, `plan_validator.py`, `policy.py`, and Phase 5D unit/PostgreSQL tests.

---

## 1. Audit Findings & Hardening Fixes

### Finding 1 — `engine.py` Caught `SQLAlchemyError` as a Harmless Memory Skip (**Medium — Fixed**)
- **Evidence:** In `create_and_run_workflow()` (`backend/app/orchestration/engine.py`), catching bare `Exception` around `build_workflow_memory_context()` swallowed `SQLAlchemyError` (DB outages or query timeouts) and then attempted `record_audit_event()` + `db.flush()` on an aborted PostgreSQL transaction (`InFailedSqlTransaction`).
- **Fix Implemented:** Added an explicit `except SQLAlchemyError: raise` before `except Exception:` so DB/timeout errors propagate cleanly instead of masking broken transactions, while non-DB context-builder errors still record `memory.retrieval_skipped` and continue without memory.

### Finding 2 — `estimate_tokens()` Underestimated Non-ASCII / Multilingual Text (**Low — Fixed**)
- **Evidence:** `(len(text) + 2) // 3` underestimated CJK/emoji/non-ASCII sequences (which often tokenize to 1–2+ tokens per character) and used a short placeholder string for envelope overhead.
- **Fix Implemented (`memory_context.py`):** Updated `estimate_tokens()` to count `~3` ASCII chars/token plus `2` tokens per non-ASCII char, and computed envelope overhead from the actual `notice` + `scope` JSON.

### Finding 3 — Equal-Score & Equal-Timestamp Tie-Breaking Was Order-Dependent (**Low — Fixed**)
- **Evidence:** `ranked.sort(key=lambda h: (h.score, _as_utc(h.item.updated_at)), reverse=True)` lacked a tie-breaker when two items shared score and timestamp.
- **Fix Implemented (`memory_retrieval.py`):** Added `str(h.item.id)` as the deterministic final sort key.

---

## 2. Ranking, Isolation & Verifier Verification

- **Ranking Formula:** `0.45 * fts_rank + 0.25 * scope_boost + 0.15 * trust_weight + 0.15 * recency_decay`, with each component normalized to `[0.0, 1.0]`. Verified that `confidence` is never substituted for `provenance_type` trust (`user_stated` with `confidence=0.50` outranks `ai_inferred` with `confidence=0.99`).
- **Owner & Scope Isolation:** Foreign `project_id`/`goal_id` fails closed (`MemoryNotFoundError` -> workflow `FAILED`), and all SQL queries + `MemoryRelationship` lookups scope by `user_id`.
- **Prompt Injection & Policy Isolation:** `<untrusted_memory_context>` escapes `</untrusted_memory_context>` via `_escape_delimiters()`, and `PlanValidationError` / `policy.py` / `ApprovalRequest` remain authoritative. *(Note: escaping reduces structural tag-breakout risk at the prompt boundary, but model-level prompt-injection susceptibility remains a residual LLM risk mitigated by deterministic backend validation.)*
- **Verifier Isolation:** Confirmed via `_SpyProvider` that `verifier` receives neither `<untrusted_memory_context>` nor `MEMORY CONTEXT RULES`.

---

## 3. PostgreSQL 16 `EXPLAIN (ANALYZE, BUFFERS)` Evidence

Executed on `paios_test` (`PostgreSQL 16.16`) against a **1,001-row** synthetic `memory_items` dataset (`ANALYZE memory_items` run prior to `EXPLAIN`):
- **Default Planner Plan:** `Limit -> Sort -> Seq Scan on memory_items` (`Execution Time: 0.749 ms` / `1.060 ms`, `48` shared buffer pages). At ~1,000 rows in memory, PostgreSQL's cost-based planner prefers scanning 48 shared buffer pages over a bitmap index scan.
- **With `SET LOCAL enable_seqscan = off`:** `Limit -> Sort -> Bitmap Heap Scan on memory_items -> Bitmap Index Scan on ix_memory_items_user_cat_status` (`Execution Time: 0.773 ms`), confirming index usage and `search_vector @@ to_tsquery(...)` filter compatibility. At multi-user / larger table sizes where `search_vector` is more selective than `(user_id, status)`, the GIN index `ix_memory_items_search_vector` is available for `Bitmap Index Scan` / `BitmapAnd`.

### 3.1 Follow-Up 5,000-Row Multi-User GIN Utilization & `0008` Reversibility Verification

- **PostgreSQL Version:** `PostgreSQL 16.16 on x86_64-pc-linux-musl, compiled by gcc (Alpine 15.2.0) 15.2.0, 64-bit` (`paios_test`).
- **Dataset Size & Distribution:** `5,000` synthetic `memory_items` across `5` users (`1,000` rows/user), `6` categories (`semantic`, `episodic`, `procedural`, `project`, `goal`, `working`), active (`90%`) and archived (`10%`), confirmed (`87.5%`) and unconfirmed (`12.5%`), with `3` selective rows (`zephyr_quantum_protocol`) for User 0 and `~2,500` common rows (`workflow_planning`), followed by `ANALYZE memory_items`.
- **Compiled Production SQL (PostgreSQL dialect):**
  ```sql
  SELECT memory_items.id, ts_rank_cd(search_vector, to_tsquery(%(to_tsquery_1)s::REGCONFIG, %(to_tsquery_2)s::VARCHAR)) AS raw_rank
  FROM memory_items
  WHERE memory_items.user_id = %(user_id_1)s::UUID
    AND memory_items.status = %(status_1)s::VARCHAR
    AND memory_items.confirmation_status = %(confirmation_status_1)s::VARCHAR
    AND memory_items.category IN (...)
    AND (memory_items.expires_at IS NULL OR memory_items.expires_at > %(expires_at_1)s::TIMESTAMP WITH TIME ZONE)
    AND (search_vector @@ to_tsquery(%(to_tsquery_1)s::REGCONFIG, %(to_tsquery_2)s::VARCHAR))
  ORDER BY ts_rank_cd(search_vector, to_tsquery(%(to_tsquery_1)s::REGCONFIG, %(to_tsquery_2)s::VARCHAR)) DESC, memory_items.updated_at DESC
  LIMIT %(param_1)s::INTEGER
  ```
- **Actual `EXPLAIN (ANALYZE, BUFFERS)` Results:**
  1. **Default Planner — Selective FTS (`zephyr`, all 6 categories, NO planner overrides):**
     - **Plan:** `Limit -> Sort -> Bitmap Heap Scan on memory_items -> Bitmap Index Scan on ix_memory_items_search_vector` (`Index Cond: (search_vector @@ '''zephyr'''::tsquery)`).
     - **Result:** **Natural GIN index utilization (`ix_memory_items_search_vector`)**, `Execution Time: 1.291 ms`, `3` rows returned, `134` shared buffer hits.
  2. **Default Planner — Common FTS (`workflow`, all 6 categories):**
     - **Plan:** `Bitmap Heap Scan on memory_items -> Bitmap Index Scan on ix_memory_items_user_cat_status` (`Execution Time: ~0.59 ms`). Cost-based planner prefers the `(user_id, category, status)` B-tree index when the search term is common across all users.
  3. **Default Planner — Selective FTS + Single Category (`category IN ('project')`):**
     - **Plan:** `Bitmap Heap Scan on memory_items -> Bitmap Index Scan on ix_memory_items_user_cat_status` (`Execution Time: 0.478 ms`, `2` index buffer hits).
  4. **Diagnostic Isolated FTS (`search_vector @@ to_tsquery('english', 'zephyr')`, `enable_seqscan=off`):**
     - **Plan:** `Bitmap Heap Scan on memory_items -> Bitmap Index Scan on ix_memory_items_search_vector` (`Execution Time: 0.874 ms`).
- **Migration `0008_phase5d_memory_fts` Reversibility (`paios_test`):**
  - `alembic downgrade 0007_phase5b_audit_hardening`: `alembic_version = '0007_phase5b_audit_hardening'`, `search_vector` columns = `0`, `ix_memory_items_search_vector` indexes = `0`.
  - `alembic upgrade head`: `alembic_version = '0008_phase5d_memory_fts'`, `search_vector` (`tsvector`) and `CREATE INDEX ix_memory_items_search_vector ON public.memory_items USING gin (search_vector)` restored cleanly.

---

## 4. Regression Results (Actual Counts & Exit Codes)

| Check | Command (working dir) | Exact Result | Exit Code |
| --- | --- | --- | --- |
| Backend unit & security suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend -v` (`backend/`) | **80 passed, 2 skipped** (`70.40s`; opt-in live Gemini tests skipped) | `0` |
| Phase 5D unit tests (post-lint edit) | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend/test_phase5d_retrieval_and_context.py -v` (`backend/`) | **4 passed** | `0` |
| PostgreSQL 16 integration & concurrency | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration -v -m postgres` (`backend/`) | **21 passed** (`paios_test`, `152.43s`) | `0` |
| Ruff lint | `.\.venv\Scripts\ruff.exe check app ../tests` (`backend/`) | **All checks passed!** | `0` |
| Mypy typecheck | `.\.venv\Scripts\mypy.exe app` (`backend/`) | **Success: no issues found in 54 source files** | `0` |
| Frontend typecheck, Vitest, build | `npm run typecheck; npm test; npm run build` (`frontend/`) | **tsc 0 errors, 5 passed Vitest, vite build 1.47s** | `0` |

---

## 5. Final Recommendation

**ACCEPT PHASE 5D**

All audit findings are fixed and verified across unit, security, PostgreSQL 16 integration/concurrency, `EXPLAIN (ANALYZE, BUFFERS)` query plans, Ruff, Mypy, and frontend regression checks. Ready for human review before beginning Phase 5E.

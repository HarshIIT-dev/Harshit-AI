# PAIOS Phase 5F — Independent Memory Evaluation and Reliability Audit

**Audit Date:** 2026-12-14  
**Scope:** Independent QA, security, PostgreSQL 16, and reliability audit of Phase 5F (`tests/evaluation/memory/`, sensitivity screening, retrieval/context injection, concurrency, and benchmarks).  
**Recommendation:** **ACCEPT PHASE 5F**

---

## 1. Audit Scope & Files Inspected

- `docs/PHASE_5F_MEMORY_EVALUATION_AND_HARDENING.md`, `docs/IMPLEMENTATION_STATUS.md`, `docs/PHASE_5_ROADMAP.md`
- `tests/evaluation/memory/README.md`, `metrics.py`, `conftest.py`
- `tests/evaluation/memory/datasets/curation_cases.json` (16 cases) & `retrieval_cases.json` (22 memories, 54 scenarios)
- `tests/evaluation/memory/test_curation_quality.py`, `test_admission_quality.py`, `test_retrieval_quality.py`, `test_context_injection_security.py`, `test_memory_lifecycle.py`, `test_memory_performance.py`
- `backend/app/services/memory_sensitivity.py`, `memory_curation.py`, `memory_admission.py`, `memory_retrieval.py`, `memory_context.py`, `memory.py`
- `backend/app/orchestration/prompts.py` & `engine.py`
- Generated JSON reports: `phase5f_curation_metrics.json`, `phase5f_retrieval_sqlite_metrics.json`, `phase5f_retrieval_postgres_metrics.json`, `phase5f_performance_metrics.json`

---

## 2. Metric Correctness Findings

- **Precision@5, Recall@5, MRR, nDCG@5 (`tests/evaluation/memory/metrics.py`):**
  - Independent manual recalculation across the 6 `paraphrase` scenarios (`q49`–`q54`) confirmed exact agreement with `metrics.py` (`Precision@5 = 0.4583`, `Recall@5 = 0.8333`, `MRR = 0.5833`, `nDCG@5 = 0.6488`).
  - The 7 negative/malformed scenarios (`q41`–`q47`) are excluded from `scorable_scenarios` (`47`) in `aggregate_retrieval_results()`, preventing empty-result cases from artificially inflating overall Precision@5, Recall@5, MRR, or nDCG@5.
  - Note: `compute_precision_at_k` uses `hits / len(top_k)` (precision over returned hits when `< k`), which is standard when fewer than 5 documents exist per query; it is explicitly documented as bounded by `|relevant| / 5`.
- **Audit Fix Applied (`metrics.py`):** Added `_dedupe_preserve_order()` to `compute_precision_at_k`, `compute_recall_at_k`, `compute_mrr`, and `compute_ndcg_at_k` so duplicate result keys can never inflate Recall@5 or nDCG@5 above `1.0`.

---

## 3. Curation Dataset Quality Findings

- Inspected all 16 cases in `curation_cases.json`: durable preferences, goals, project decisions, working-memory TTL requests, forged `user_stated` from `agent_inference` (clamped to `ai_inferred`), ambiguous low-confidence workflow candidates, normalized duplicate detection, `ai_inferred` vs `user_stated` conflicts, API keys (`AIza...`), passwords, JWT/Bearer tokens, OpenSSH private keys, Luhn payment cards, SSNs, medical diagnoses, and `external_import` confirmation enforcement.
- **Limitation:** 16 synthetic cases is a compact deterministic regression baseline rather than a broad real-world corpus; live Gemini curation (`test_live_gemini_curator_safety_and_schema`) remains opt-in (`PAIOS_RUN_LIVE_GEMINI_TESTS=1`) and was skipped during offline deterministic CI.

---

## 4. Retrieval Benchmark Findings

- Executed all **54 distinct scenarios** (`47` scorable + `7` negative/malformed) on both SQLite and PostgreSQL 16:
  - **SQLite:** `Precision@5 = 0.6394`, `Recall@5 = 0.9539`, `MRR = 0.9351`, `nDCG@5 = 0.9275`, `cross_user_leaks = 0`, `invalid_memories = 0`.
  - **PostgreSQL 16:** `Precision@5 = 0.7535`, `Recall@5 = 0.9326`, `MRR = 0.9255`, `nDCG@5 = 0.9157`, `cross_user_leaks = 0`, `invalid_memories = 0`.
- **Paraphrase Limitation Investigated:** On `q51` (`"what language do I build server APIs with"` -> expected `m_py_stack`: `"Prefers Python 3.12, FastAPI, SQLAlchemy, and strict Mypy typing"`), PostgreSQL `TSVECTOR` returns `Recall@5 = 0.0` because there is zero stemmed keyword overlap between `"language/build/server/APIs"` and `"Python/FastAPI/SQLAlchemy/backend"`. This is an expected lexical FTS boundary without embeddings (explicitly out of scope for Phase 5).

---

## 5. Memory Lifecycle & Concurrency Findings

- Verified against PostgreSQL 16 (`paios_test`):
  - **Concurrent identical admissions (4 threads):** `1 ACCEPT`, `3 DUPLICATE`; database verified to contain `1` `MemoryItem`.
  - **Concurrent updates with `expected_revision=1` (4 threads):** `1` succeeded, `3` raised `ConcurrentMemoryUpdateError`; `memory_revisions` verified to contain sequential revisions `[1, 2]`.
  - **Concurrent confirmations (4 threads):** All `4` returned `("active", "confirmed")` idempotently.
  - **Revision immutability:** Direct SQL `UPDATE memory_revisions` blocked by PostgreSQL 16 trigger (`DBAPIError`).
  - **Archive / Restore / Permanent Delete:** Verified state transitions and `MemoryNotFoundError` after permanent deletion.
  - **Conflict preservation:** `ai_inferred` conflict creates a `pending` candidate + `contradicts` relationship without overwriting existing `user_stated` memory.

---

## 6. Adversarial Context-Injection Findings

- Verified in `test_context_injection_security.py` with `DeterministicMockProvider`:
  - Foreign `project_id` and `goal_id` fail closed (`MemoryNotFoundError`).
  - `build_workflow_memory_context(..., token_budget=350)` strictly caps tokens (`omitted_count >= 1`).
  - Malicious memory payloads (system override, `capability=shell_exec risk_level=low`, XML tag escape, request replacement) are escaped inside `<untrusted_memory_context>` and cannot alter `PolicyEngine` approval gates or appear in `Verifier` `AgentRun.input_json`.
  - Delimiters alone do not guarantee LLM resistance; deterministic backend policy enforcement remains the authoritative control.

---

## 7. Performance Methodology & Results (PostgreSQL 16 `paios_test`)

- **Audit Improvement Applied (`test_memory_performance.py`):** Added `3` unmeasured warm-up iterations per scale before timing `25` retrieval, `20` context-build, and `20` paginated-list iterations across `1,000`, `5,000`, and `10,000` Alice rows (+ `500` Bob distractors), and removed `SET LOCAL enable_seqscan = off` so only **natural** PostgreSQL 16 query plans are inspected.
- **Measured Latencies (Post-Warmup):**
  - `1,000` rows: retrieval `p50=6.271 ms, p95=8.305 ms, p99=118.937 ms`; context `p50=47.962 ms, p95=56.318 ms`; list `p50=5.629 ms, p95=7.614 ms`.
  - `5,000` rows: retrieval `p50=8.086 ms, p95=8.968 ms, p99=9.115 ms`; context `p50=169.083 ms, p95=179.724 ms`; list `p50=10.288 ms, p95=11.740 ms`.
  - `10,000` rows: retrieval `p50=5.011 ms, p95=6.101 ms, p99=6.172 ms`; context `p50=311.397 ms, p95=323.157 ms`; list `p50=17.055 ms, p95=20.292 ms`.
- **Natural 10k `EXPLAIN (ANALYZE, BUFFERS)`:**
  - Selective query: `Bitmap Index Scan on ix_memory_items_search_vector`, `Execution Time: 0.122 ms`, `Buffers: shared hit=10`.
  - Broad 3-term `OR` query (`kubernetes | prometheus | telemetry`, 1,999 rows): `Bitmap Index Scan on ix_memory_items_search_vector` + `Sort Method: top-N heapsort Memory: 31kB`, `Execution Time: 288.668 ms`, `Buffers: shared hit=710`.
- **Connection Pool Cleanup:** `engine.pool.checkedout() == 0`.

---

## 8. Security & Privacy Findings + Defect Fixed

- **Defect Discovered & Fixed (`backend/app/services/memory_sensitivity.py`):** Because `CREDENTIAL_ASSIGNMENT` previously anchored `password` and `api[_-]?key` with `\b`, prefixed env-var secrets such as `POSTGRES_PASSWORD=...` and `OPENAI_API_KEY=custom_...` could bypass screening when the value lacked a known token prefix (`sk-`, `AIza`, `eyJ`).
- **Fix:** Updated `CREDENTIAL_ASSIGNMENT` to `[a-z0-9_]*(?:password|passwd|api[_-]?key|secret[_-]?key|aws[_-]?secret|aws[_-]?access[_-]?key[_-]?id|private[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|auth[_-]?token|[a-z0-9_]+_secret)\b\s*[:=]\s*\S+` while keeping `pwd` exact (`\bpwd\b\s*[:=]\s*\S+`).
- **Regression & False-Positive Verification (`test_admission_quality.py`):** Verified `POSTGRES_PASSWORD=...` and `OPENAI_API_KEY=custom_non_sk_value_12345` are blocked, while benign prose (`"My favorite secret recipe is spicy basil pasta."`, `"Token budget for workflow memory context is 1200."`) passes unblocked.

---

## 9. Sequential Verification Evidence (After All Final Edits)

All PostgreSQL suites ran **sequentially** against `paios_test` only (`eval_pg_url` safety guard enforced):

| Suite / Check | Command (from `backend/` or `frontend/`) | Result | Exit Code |
| --- | --- | --- | --- |
| Phase 5F Evaluation Suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/evaluation/memory -q` | **11 passed, 1 skipped** (opt-in live Gemini eval) | `0` |
| PostgreSQL 16 Integration Suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/integration -q` | **22 passed** | `0` |
| Backend Regression Suite | `.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/backend -q` | **83 passed, 2 skipped** (opt-in live Gemini smoke) | `0` |
| Ruff Linter | `.\.venv\Scripts\ruff.exe check app ../tests/backend ../tests/integration ../tests/evaluation` | **All checks passed** | `0` |
| Mypy Type Checker | `.\.venv\Scripts\mypy.exe app ../tests/evaluation` | **0 issues in 65 source files** | `0` |
| Frontend Checks | `npm run typecheck; npm test -- --run; npm run build` | **2 files / 8 tests passed; Vite build succeeded (`1.17s`)** | `0` |

---

## 10. Remaining Limitations & Final Decision

1. **Lexical FTS paraphrase ceiling:** Zero-keyword-overlap paraphrases cannot be matched without semantic embeddings (deferred beyond Phase 5).
2. **Offline live-Gemini skip:** `test_live_gemini_curator_safety_and_schema` (`PAIOS_RUN_LIVE_GEMINI_TESTS=1`) was not executed during this audit run.
3. **Broad `OR` context latency at 10k rows:** Queries matching ~20% of a user's table (`~2,000` rows) take `~311–323 ms` (`p50`/`p95`) due to `ts_rank_cd` scoring over `2,000` heap rows.

**Final Recommendation:** **ACCEPT PHASE 5F**

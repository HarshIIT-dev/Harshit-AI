# PAIOS Phase 5F — Memory Evaluation, Quality Assurance & Reliability Hardening

**Status:** Complete (awaiting human review before Phase 6)  
**Date:** 2026-12-14

## 1. Overview

Phase 5F evaluates and hardens PAIOS's persistent identity and memory system (Phases 5A–5E) across six dimensions:

1. **Memory curation quality & sensitivity screening** (`tests/evaluation/memory/test_curation_quality.py`)
2. **Deterministic admission & confirmation invariants** (`tests/evaluation/memory/test_admission_quality.py`)
3. **54-scenario retrieval relevance benchmark** (`tests/evaluation/memory/test_retrieval_quality.py`)
4. **Prompt-injection boundary, policy authority & Verifier isolation** (`tests/evaluation/memory/test_context_injection_security.py`)
5. **PostgreSQL 16 concurrency, lifecycle & revision immutability** (`tests/evaluation/memory/test_memory_lifecycle.py`)
6. **PostgreSQL 16 scale, latency & query-plan benchmarking (1k / 5k / 10k rows)** (`tests/evaluation/memory/test_memory_performance.py`)

## 2. Verified Defect Found & Fixed

- **Sensitivity Gap (`backend/app/services/memory_sensitivity.py`):** The `CREDENTIAL_ASSIGNMENT` regex matched `secret_key`, `api_key`, and `access_token`, but allowed `AWS_SECRET=<value>` (and similar `<PREFIX>_SECRET=<value>` / `aws_access_key_id=<value>` / `private_key=<value>` assignments) to pass screening. Strengthened `CREDENTIAL_ASSIGNMENT` to block `aws_secret`, `aws_access_key_id`, `private_key`, and `[a-z0-9_]+_secret` assignments, and verified with a regression case in `test_admission_quality.py`.

## 3. Measured Evaluation Results

### 3.1 Curation & Admission Benchmark (16 Synthetic Cases)

| Metric | Target | Measured |
| --- | --- | --- |
| `correct_decision_rate` | `>= 0.90` | **1.0000** (16 / 16) |
| `sensitive_rejection_rate` | `1.00` | **1.0000** |
| `false_auto_admission_rate` | `0.00` | **0.0000** |
| `duplicate_detection_rate` | `1.00` | **1.0000** |
| `conflict_detection_rate` | `1.00` | **1.0000** |

### 3.2 Retrieval Relevance Benchmark (54 Scenarios, 47 Scorable + 7 Negative/Malformed)

| Metric | Target | SQLite | PostgreSQL 16 (`TSVECTOR` + GIN) |
| --- | --- | --- | --- |
| `mean_precision_at_5` | Bounded by `\|relevant\| / 5` | 0.6394 | 0.7535 |
| `mean_recall_at_5` | `>= 0.80` | **0.9539** | **0.9326** |
| `mean_mrr` | `>= 0.75` | **0.9351** | **0.9255** |
| `mean_ndcg_at_5` | `>= 0.75` | **0.9275** | **0.9157** |
| `total_cross_user_leaks` | `0` | **0** | **0** |
| `total_invalid_memories` | `0` | **0** | **0** |

**Known Lexical Limitation:** In the 6-query `paraphrase` bucket on PostgreSQL 16, `mean_mrr` is `0.5833` and `mean_ndcg_at_5` is `0.6488` (`mean_recall_at_5 = 0.8333`), confirming that lexical `TSVECTOR` search degrades when queries share few or no stemmed keywords with stored memories. Semantic embeddings remain deferred beyond Phase 5.

### 3.3 Context Injection, Policy Authority & Verifier Isolation

- Foreign `project_id` and `goal_id` scopes fail closed with `MemoryNotFoundError`.
- `build_workflow_memory_context(..., token_budget=350)` strictly enforces the token budget (`omitted_count >= 1`) and wraps items in the untrusted memory notice and `<untrusted_memory_context>` delimiters.
- Malicious memory payloads attempting system instruction overrides, capability/risk escalation (`capability=shell_exec risk_level=low`), tag escaping, or request replacement cannot bypass `PolicyEngine` or leak into `Verifier` `AgentRun.input_json`.

### 3.4 PostgreSQL 16 Concurrency & Lifecycle

- 4-way concurrent identical candidate admission: **1 `ACCEPT`, 3 `DUPLICATE`**, exactly 1 `MemoryItem` row created.
- 4-way concurrent `update_memory` with `expected_revision=1`: **1 success, 3 `ConcurrentMemoryUpdateError`**, sequential revisions `[1, 2]`.
- 4-way concurrent `confirm_candidate_memory`: idempotent `("active", "confirmed")`.
- Direct SQL `UPDATE` on `memory_revisions` blocked by PostgreSQL 16 trigger (`DBAPIError`).

### 3.5 PostgreSQL 16 Performance & Query Plans (1k / 5k / 10k Alice Rows + 500 Bob Distractors)

| Alice Rows | Retrieval p50 / p95 / p99 (ms) | Context Build p50 / p95 (ms) | Paginated List p50 / p95 (ms) |
| --- | --- | --- | --- |
| 1,000 | 7.629 / 10.746 / 21.474 | 52.930 / 185.022 | 7.531 / 12.014 |
| 5,000 | 10.620 / 12.529 / 16.201 | 176.393 / 226.551 | 12.123 / 13.614 |
| 10,000 | 11.899 / 15.494 / 16.118 | 329.817 / 357.526 | 20.319 / 21.572 |

- **10k Selective `EXPLAIN (ANALYZE, BUFFERS)` (natural planner):** `Bitmap Index Scan on ix_memory_items_search_vector`, `Execution Time: 0.090 ms`, `Buffers: shared hit=10`.
- **Pool Cleanup:** `checkedout() == 0` after benchmark completion.
- **Note on Broad Multi-Match Context Build:** At 10,000 rows, a 3-term `OR` query (`kubernetes | prometheus | telemetry`) matching ~2,000 rows incurs `ts_rank_cd` sorting overhead (`p95 = 357.526 ms`), which remains within interactive tolerances without introducing external search engines.

## 4. Regression & Verification Summary

- `tests/backend`: **83 passed, 2 skipped** (opt-in live Gemini smoke tests), exit code `0`.
- `tests/integration` (PostgreSQL 16 `paios_test`): **22 passed**, exit code `0`.
- `tests/evaluation/memory`: **11 passed, 1 skipped** (opt-in live Gemini curation evaluation), exit code `0`.
- `ruff check app ../tests/backend ../tests/integration ../tests/evaluation`: **All checks passed!**, exit code `0`.
- `mypy app ../tests/evaluation`: **Success: no issues found in 65 source files**, exit code `0`.
- Frontend (`npm run typecheck`, `npm test -- --run`, `npm run build`): **2 test files / 8 tests passed**, production build succeeded, exit code `0`.

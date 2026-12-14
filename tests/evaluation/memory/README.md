# PAIOS Phase 5F — Memory Evaluation, QA & Performance Suite

This directory contains the reproducible Phase 5F evaluation suite for PAIOS persistent memory.

## Structure

- `datasets/curation_cases.json`: 16 controlled curation & admission cases (durable preferences, goals, project decisions, working requests, AI assumptions, ambiguous statements, duplicates, contradictions, credentials, PII, health info, external imports).
- `datasets/retrieval_cases.json`: 22 seeded memories (`alice` + `bob`) and 54 query scenarios across exact, project/goal scope, preference, partial phrase, multi-relevant, recency/trust, contradiction, category filter, invalid exclusions, malformed inputs, and semantic paraphrases.
- `metrics.py`: Deterministic Precision@5, Recall@5, MRR, nDCG@5, and JSON report helpers.
- `conftest.py`: Isolated SQLite per-test fixtures and safe `paios_test` PostgreSQL 16 fixtures.
- `test_curation_quality.py`: Deterministic curation/admission evaluation + opt-in live Gemini curator test.
- `test_admission_quality.py`: Provenance clamping, conflict preservation, revalidation on confirmation, archive/restore invariants, and audit redaction.
- `test_retrieval_quality.py`: 54-scenario retrieval benchmark on SQLite and PostgreSQL 16.
- `test_context_injection_security.py`: Prompt-injection boundary, token-budget enforcement, foreign-scope fail-closed, and Verifier isolation.
- `test_memory_lifecycle.py`: PostgreSQL 16 concurrent admission/update/confirmation races and `MemoryRevision` immutability trigger verification.
- `test_memory_performance.py`: PostgreSQL 16 latency benchmarks (1k, 5k, 10k rows) and `EXPLAIN (ANALYZE, BUFFERS)` verification.

## Running

From `backend/`:

```powershell
# SQLite + non-perf evaluation tests
.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/evaluation/memory -m "not postgres and not perf" -v

# Full evaluation suite including PostgreSQL 16 and 1k/5k/10k scale benchmarks (targets paios_test only)
.\.venv\Scripts\python.exe -m pytest -c pyproject.toml ../tests/evaluation/memory -v
```

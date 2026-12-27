# PAIOS Phase 6D.3 — Stage 2 Implementation Report (Execution Foundation Services)

**Status:** Stage 2 Complete — **Awaiting Independent Review Before Stage 3**  
**Scope:** Execution foundation services and their unit + PostgreSQL 16 integration/concurrency tests only. Zero REST APIs, zero frontend components, zero background workers, zero new migrations (Alembic head remains `0017_phase6d3_execution`).

---

## 1. Files Created and Modified

### Created
- [backend/app/services/planning_execution_errors.py](file:///d:/Harshit%20AI/backend/app/services/planning_execution_errors.py) — Domain exception hierarchy, bounds (`MAX_BATCH_ITEMS=50`, `MAX_CHUNK_ITEMS=10`, `DEFAULT_CHUNK_ITEMS=5`, `CHUNK_LEASE_TTL_SECONDS=60`), and typed DTOs (`ExecutionStepSpec`, `DispatchedStepContext`, `ChunkRunResult`).
- [backend/app/services/planning_execution_prep.py](file:///d:/Harshit%20AI/backend/app/services/planning_execution_prep.py) — `prepare_execution_batch()`, `resolve_execution_approval()`, `create_retry_batch()`, `cancel_execution_batch()`.
- [backend/app/services/planning_execution_runner.py](file:///d:/Harshit%20AI/backend/app/services/planning_execution_runner.py) — `invoke_registered_mock_tool()`, `aggregate_batch_status()`, `claim_next_ready_item()`, `start_dispatched_item()`, `finish_dispatched_item()`, `release_chunk_lease_and_aggregate()`, `recover_expired_lease()`, `resolve_uncertain_item()`, `run_execution_chunk()`.
- [tests/backend/test_phase6d3_execution_services.py](file:///d:/Harshit%20AI/tests/backend/test_phase6d3_execution_services.py) — 5 focused unit tests.
- [tests/integration/test_pg_phase6d3_execution_services.py](file:///d:/Harshit%20AI/tests/integration/test_pg_phase6d3_execution_services.py) — 4 PostgreSQL 16 integration & concurrency tests (`threading.Barrier(2)`).
- [docs/PHASE_6D_3_STAGE_2_IMPLEMENTATION_REPORT.md](file:///d:/Harshit%20AI/docs/PHASE_6D_3_STAGE_2_IMPLEMENTATION_REPORT.md) — This report.

### Modified
- [docs/IMPLEMENTATION_STATUS.md](file:///d:/Harshit%20AI/docs/IMPLEMENTATION_STATUS.md) — Updated Phase 6D.3 status to Stage 2 Implemented (awaiting independent review before Stage 3).

---

## 2. Service Responsibilities & Call Graph

- **Batch Preparation & Lifecycle (`planning_execution_prep.py`):**
  - `prepare_execution_batch()` -> `_lock_input_fence()` -> `_require_fresh_approved_plan()` -> `_order_plan_items_topologically()` -> `_create_workflow_and_evaluate()` -> `PlanningExecutionBatch` + `PlanningExecutionItem`s (`PENDING_ELIGIBILITY -> WORKFLOW_CREATED -> READY|AWAITING_APPROVAL`, or `BLOCKED`).
  - `resolve_execution_approval()` -> `_lock_input_fence()` -> `_require_fresh_approved_plan()` -> `resolve_approval()` -> transitions item (`READY` or `CANCELLED`) & batch (`AUTHORIZED` or `CANCELLED`).
  - `create_retry_batch()` -> `_lock_input_fence()` -> `_require_fresh_approved_plan()` -> `_create_workflow_and_evaluate()` -> new `PlanningExecutionBatch` (`retry_of_batch_id`) + new `PlanningExecutionItem` (`retried_from_item_id`, `attempt_number + 1`).
  - `cancel_execution_batch()` -> cancels `PRE_CLAIM_CANCELABLE_ITEM_STATES`, revokes unconsumed `ApprovalRequest`s via `revoke_approval()`, preserves `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN`/`VERIFIED`/`RECONCILED`, sets `CANCELLING` or terminal state.
- **Chunk Runner, Dispatch & Recovery (`planning_execution_runner.py`):**
  - `run_execution_chunk()` -> loops up to `max_items`: `claim_next_ready_item()` (`Tx3`) -> `start_dispatched_item()` (`Tx4a_start`) -> `invoke_registered_mock_tool()` (lock-free) -> `finish_dispatched_item()` (`Tx4b_finish`) -> `release_chunk_lease_and_aggregate()` (`Tx_chunk_end`).
  - `recover_expired_lease()` (`Tx_lease_recover`) -> reconciles expired `CLAIMED` (`0` `ExecutionRecord`s -> `FAILED/NOT_EXECUTED/True`) and `RUNNING` (`OUTCOME_UNCERTAIN/UNCERTAIN/False`), clears lease, runs `aggregate_batch_status()`.
  - `resolve_uncertain_item()` -> validates evidence -> appends `PlanningExecutionResolution` -> updates `PlanningExecutionItem` -> runs `aggregate_batch_status()`.

---

## 3. Exact Transaction Boundaries & Lock Order

| Operation | Transaction Boundary | Exact Lock Order |
| --- | --- | --- |
| `prepare_execution_batch` (`Tx1`) | Caller `db` session | `planning_input_fences` -> `planning_plans` |
| `resolve_execution_approval` (`Tx2`) | Caller `db` session | `planning_input_fences` -> `planning_execution_batches` -> `planning_plans` -> `approval_requests` -> `planning_execution_items` -> `workflows` |
| `create_retry_batch` | Caller `db` session | `planning_input_fences` -> `planning_execution_batches` -> `planning_plans` -> `planning_execution_items` |
| `cancel_execution_batch` | Caller `db` session | `planning_execution_batches` -> `planning_execution_items` (by `id`) -> `approval_requests` |
| `claim_next_ready_item` (`Tx3`) | Dedicated `session_factory()` | `planning_input_fences` -> `planning_execution_batches` -> `planning_plans` -> `planning_execution_items` |
| `start_dispatched_item` (`Tx4a_start`) | Dedicated `session_factory()` | `planning_input_fences` -> `planning_execution_batches` -> `planning_plans` -> `planning_execution_items` -> `workflows` |
| `invoke_registered_mock_tool` | **No DB session / zero locks** | *(none)* |
| `finish_dispatched_item` (`Tx4b_finish`) | Dedicated `session_factory()` | `planning_execution_batches` -> `planning_execution_items` -> `workflows` |
| `release_chunk_lease_and_aggregate` (`Tx_chunk_end`) | Dedicated `session_factory()` | `planning_execution_batches` -> `planning_execution_items` |
| `recover_expired_lease` (`Tx_lease_recover`) | Dedicated `session_factory()` | `planning_execution_batches` -> `planning_execution_items` (by `id`) |
| `resolve_uncertain_item` | Caller `db` session | `planning_execution_batches` -> `planning_execution_items` |

---

## 4. Authorization, Recovery, Retry & Evidence Validation

- **Authorization & Policy:** Reuses `evaluate_step_policy()`, `compute_step_payload_hash()`, `validate_approval_for_step()`, and `verify_and_consume_approval()`. `A0`/`A1` transition to `READY` (requiring explicit `run_execution_chunk()`), `A2` creates `ApprovalRequest` (`PENDING`), and `A3` / capability mismatch / unregistered tools are denied (`BLOCKED` / `ExecutionAuthorizationError`). Only `REGISTERED_MOCK_TOOLS` (`research.mock_search`, `workspace.mock_list`, `task.mock_create_or_update`, `artifact.mock_create`) can be invoked.
- **Recovery & Retry:** `CLAIMED` with `0` `ExecutionRecord`s recovers to `FAILED / NOT_EXECUTED / retry_eligible=True`; `RUNNING / DISPATCHED` recovers to `OUTCOME_UNCERTAIN / UNCERTAIN / retry_eligible=False`. `OUTCOME_UNCERTAIN` and `STILL_UNKNOWN` are never retryable. Retries require `FAILED / NOT_EXECUTED / retry_eligible=True` and fresh `APPROVED` plan validation, creating a new batch (`retry_of_batch_id`) and incremented `attempt_number`.
- **Evidence Validation:** `CONFIRMED_NOT_EXECUTED` fails closed if any `ExecutionRecord` exists for `workflow_id` (no external provider lookup adapters in Stage 2). `CONFIRMED_EXECUTED` requires an `ExecutionRecord` (and a passed `VerificationRecord` when `verification_passed=True`). Unsupported caller assertions are rejected (`ExecutionValidationError`).

---

## 5. Tests & Verification Results

- **Unit Tests (`tests/backend/test_phase6d3_execution_services.py` — 5 passed):** Eligibility, freshness, idempotency, `A0`/`A1`/`A2`/`A3` + unregistered tool denial, lease fencing (`Tx3`, `Tx4a`, `Tx4b`), expired-lease recovery, uncertain-outcome resolution, retry creation, batch aggregation, audit events, and zero auto-completion of `Task.status`.
- **PostgreSQL 16 Integration & Concurrency (`tests/integration/test_pg_phase6d3_execution_services.py` — 4 passed):**
  - `test_pg_concurrent_batch_preparation_and_idempotency` (`threading.Barrier(2)`)
  - `test_pg_competing_claims_and_tx4a_vs_recovery_race` (`threading.Barrier(2)` competing claims + `Tx4a_start` vs `recover_expired_lease` race + idempotent duplicate recovery)
  - `test_pg_tx4b_vs_recovery_and_concurrent_resolution` (`Tx4b_finish` returns `fenced_expired` after recovery + `threading.Barrier(2)` concurrent resolution)
  - `test_pg_chunking_cancel_terminal_partial_success_and_owner_isolation` (`max_items=1` chunking, cross-user `ExecutionNotFoundError`, `cancel` -> terminal `PARTIAL_SUCCESS` blocking further `run_execution_chunk`)

| Check | Command | Exit Code | Result |
| --- | --- | :---: | --- |
| **Stage 2 Unit Tests** | `.\backend\.venv\Scripts\python.exe -m pytest tests\backend\test_phase6d3_execution_services.py -v` | `0` | **5 passed** |
| **Stage 2 PG16 Integration Tests** | `.\backend\.venv\Scripts\python.exe -m pytest tests\integration\test_pg_phase6d3_execution_services.py -v` | `0` | **4 passed** |
| **Full Backend Suite** | `.\backend\.venv\Scripts\python.exe -m pytest tests\backend -q` | `0` | **116 passed, 2 skipped** (opt-in live Gemini eval tests skipped) |
| **Ruff** | `.\backend\.venv\Scripts\python.exe -m ruff check backend\app tests\backend\test_phase6d3_execution_services.py tests\integration\test_pg_phase6d3_execution_services.py` | `0` | **All checks passed** |
| **Mypy** | `.\backend\.venv\Scripts\python.exe -m mypy backend\app` | `0` | **Success: no issues found in 78 source files** |
| **Alembic Head** | `cd backend; .\.venv\Scripts\python.exe -m alembic heads` | `0` | **`0017_phase6d3_execution (head)`** |
| **Frontend Typecheck, Tests & Build** | `cd frontend; npm run typecheck; npm test; npm run build` | `0` | **Typecheck passed, 6 files / 20 tests passed, Vite build succeeded** |

---

## 6. Design Deviations & Known Limitations

- **Deviations from Design Prose (Preserving Existing Phase 2/3A & Stage 1 Constraints):**
  1. `engine.py` exposes `execute_ready_workflow` (not `execute_approved_workflow`) and `executor.py` runs `tool_fn` inside the caller's `db` session. To strictly enforce lock-free tool execution between `Tx4a_start` and `Tx4b_finish` without modifying Phase 2/3A `executor.py`, Stage 2 invokes `_MOCK_TOOL_REGISTRY` via `invoke_registered_mock_tool()` outside any DB session.
  2. `prepare_execution_batch()` computes `eligible_items`, `blocked_items`, and initial `batch.status` before inserting `PlanningExecutionBatch` to satisfy Stage 1's `trg_peb_immutable_snapshots` trigger, and inserts eligible `PlanningExecutionItem`s as `PENDING_ELIGIBILITY` before transitioning `-> WORKFLOW_CREATED -> READY|AWAITING_APPROVAL` to satisfy `trg_pei_initial_state_guard`.
- **Known Limitations / Deferred to Stage 3+:** REST API endpoints, `PlanningPage.tsx` UI, milestone evidence reconciliation (`Tx5` / `submit_milestone_evidence` wrapper), external provider lookup adapters, and background workers remain out of scope for Stage 2.

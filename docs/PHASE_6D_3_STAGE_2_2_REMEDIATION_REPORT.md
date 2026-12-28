# PAIOS Phase 6D.3 — Stage 2.2 Execution Integrity Remediation Report

**Status:** Stage 2.2 Complete — Awaiting Independent Review (Stage 3 NOT started)

## 1. Findings and Root Causes

| Finding | Severity | Root Cause | Resolution |
| --- | --- | --- | --- |
| 1. Timeout & invocation-error state handling | HIGH | `finish_dispatched_item()` previously marked `timed_out`, `tool_error`, or `tool_output is None` after `Tx4a_start` as `FAILED / EXECUTED / FAILED` with a fabricated failed `VerificationRecord` and `WorkflowState.FAILED`. | Separated completed verification pass/fail from timeout/invocation error: timeouts and invocation errors now transition the item to `OUTCOME_UNCERTAIN / UNCERTAIN / NOT_RUN` (`retry_eligible=False`), set `ExecutionRecord.status` (`timed_out` or `failed`) with `verification_status=None`, create **no** `VerificationRecord`, and leave `Workflow` in `RUNNING` until resolved. |
| 2. Uncertain-outcome evidence authenticity | HIGH | `resolve_uncertain_item()` accepted `CONFIRMED_EXECUTED` when `ExecutionRecord.status == 'started'` (dispatch-only), did not bind `plan_id` in `evidence_json`, and did not validate that `VerificationRecord.evidence_json` bound to the exact `ExecutionRecord` and attempt. `CONFIRMED_NOT_EXECUTED` checked for zero records regardless of `Tx4a_start` and lacked an authoritative provider adapter contract. | `CONFIRMED_EXECUTED` now rejects non-completed records (`status != 'succeeded'` or missing `output_json`), binds `evidence_json` to all 8 identity fields (`execution_record_id`, `workflow_id`, `plan_id`, `plan_step_id`, `tool_name`, `attempt_number`, `idempotency_key`, `input_payload_hash`), and validates `VerificationRecord.evidence_json` against the exact `ExecutionRecord` and attempt. `CONFIRMED_NOT_EXECUTED` rejects contradictory completed records and fails closed because no trusted provider non-execution evidence adapter is implemented in Stage 2. |
| 3. Atomic late-result settlement | HIGH | `resolve_uncertain_item()` updated `PlanningExecutionResolution`, `PlanningExecutionItem`, and `PlanningExecutionBatch`, leaving `Workflow`, `PlanStep`, `ExecutionRecord.finished_at`/`verification_status`, and missing failed `VerificationRecord` unsettled. | `CONFIRMED_EXECUTED` now atomically settles `ExecutionRecord`, `VerificationRecord` (validated or persisted if `verification_passed=False`), `PlanStep`, `Workflow` (via `transition_workflow` out of `RUNNING`), `PlanningExecutionResolution`, `PlanningExecutionItem`, and `PlanningExecutionBatch` in a single transaction. |
| 4. Deterministic tool verification | MEDIUM | `_verify_registered_tool_output()` did not validate `query` against `tool_args`, allowed empty `workspace.mock_list` entries, did not validate `title`/`kind` against `tool_args` for task/artifact tools, and did not explicitly bound the scope of `expected_output` / `verification_criteria` evaluation. | Strengthened all four registered mock tool verifiers to check `tool_args` and non-empty contracts, required non-empty `expected_output` and `verification_criteria`, and persisted `verification_mode: "deterministic_tool_contract_v1"`, `criteria_evaluated_scope: "fixed_tool_contract_only"`, exact check booleans, and full `ExecutionRecord`/attempt binding in `VerificationRecord.evidence_json`. |
| 5. Bounded timed-out worker accumulation | MEDIUM | `invoke_registered_mock_tool()` created a new `ThreadPoolExecutor(max_workers=1)` per call, allowing repeated timeouts to accumulate unbounded worker threads. | Replaced per-call executors with a shared `BoundedToolExecutor` (`MAX_TOOL_WORKERS = 4`, `MAX_OUTSTANDING_TOOL_INVOCATIONS = 4`) using a non-blocking `threading.Semaphore`. Excess invocations are rejected immediately without blocking or spawning additional threads. |

## 2. Files and Functions Changed

- `backend/app/services/planning_execution_errors.py`: Added `MAX_TOOL_WORKERS = 4` and `MAX_OUTSTANDING_TOOL_INVOCATIONS = 4`.
- `backend/app/services/planning_execution_runner.py`:
  - Added `BoundedToolExecutor`, `_BOUNDED_TOOL_EXECUTOR`, `get_tool_worker_stats()`, and updated `invoke_registered_mock_tool()`.
  - Updated `_verify_mock_search_output()`, `_verify_workspace_list_output()`, `_verify_task_create_output()`, `_verify_artifact_create_output()`, and `_verify_registered_tool_output()`.
  - Updated `finish_dispatched_item()` return type and Cases 1–5 handling.
  - Updated `resolve_uncertain_item()` for authoritative evidence binding, fail-closed `CONFIRMED_NOT_EXECUTED`, and atomic multi-table settlement for `CONFIRMED_EXECUTED`.
- `tests/backend/test_phase6d3_execution_services.py`: Updated `test_expired_lease_tx4b_fencing_recovery_and_resolution_rules` and added 4 Stage 2.2 unit tests (`test_stage22_*`).
- `tests/integration/test_pg_phase6d3_execution_services.py`: Updated `test_pg_tx4b_vs_recovery_and_concurrent_resolution` and added `test_pg_stage22_atomic_settlement_and_rollback_on_failure`.

## 3. Before / After State-Transition Behavior

| Case (post-`Tx4a_start`) | Before (Stage 2.1) | After (Stage 2.2) |
| --- | --- | --- |
| 1. Completed + verification pass | `VERIFIED / EXECUTED / PASSED`, `Workflow=SUCCEEDED` | `VERIFIED / EXECUTED / PASSED`, `Workflow=SUCCEEDED`, `VerificationRecord.evidence_json` bound to `ExecutionRecord` & attempt |
| 2. Completed + verification fail | `FAILED / EXECUTED / FAILED`, `Workflow=FAILED` | `FAILED / EXECUTED / FAILED`, `Workflow=FAILED`, `VerificationRecord.evidence_json` bound to `ExecutionRecord` & attempt |
| 3. Tool timeout | `FAILED / EXECUTED / FAILED` + fabricated failed `VerificationRecord` | `OUTCOME_UNCERTAIN / UNCERTAIN / NOT_RUN`, `retry_eligible=False`, `ExecutionRecord(status='timed_out', verification_status=None)`, no `VerificationRecord`, `Workflow=RUNNING` |
| 4. Tool exception / no output | `FAILED / EXECUTED / FAILED` + fabricated failed `VerificationRecord` | `OUTCOME_UNCERTAIN / UNCERTAIN / NOT_RUN`, `retry_eligible=False`, `ExecutionRecord(status='failed', verification_status=None)`, no `VerificationRecord`, `Workflow=RUNNING` |
| 5. Lease expired / recovery fenced | `fenced_expired` (preserved recovery state) | `fenced_expired` (preserved recovery state) |

## 4. Evidence Authenticity Rules and Unsupported Paths

- **`CONFIRMED_EXECUTED`:** Requires `ExecutionRecord.status == 'succeeded'`, non-null `dict` `output_json`, full 8-field identity match in `evidence_json` (`execution_record_id`, `workflow_id`, `plan_id`, `plan_step_id`, `tool_name`, `attempt_number`, `idempotency_key`, `input_payload_hash`), `str(er.id)` in `proof_ref`, and (when `verification_passed=True`) a `VerificationRecord(status='passed')` whose `evidence_json` binds to the exact `ExecutionRecord` and attempt with `verified_at >= started_at`.
- **`CONFIRMED_NOT_EXECUTED` (Unresolved/Unsupported in Stage 2):** Rejects contradictory completed `ExecutionRecord`s and **fails closed** with `ExecutionValidationError` because no trusted external provider non-execution evidence adapter tied to `idempotency_key` is implemented in Stage 2.
- **`STILL_UNKNOWN`:** Preserves `OUTCOME_UNCERTAIN / UNCERTAIN / NOT_RUN` with `retry_eligible=False`.

## 5. Atomic Settlement and Worker-Capacity Limitations

- **Atomic settlement:** Verified in PostgreSQL 16 (`test_pg_stage22_atomic_settlement_and_rollback_on_failure`): a forced exception mid-settlement rolls back all mutations across `ExecutionRecord`, `VerificationRecord`, `Workflow`, `PlanStep`, `PlanningExecutionResolution`, `PlanningExecutionItem`, and `PlanningExecutionBatch`; clean settlement commits all 7 consistently.
- **Worker capacity & timeout limitation:** `BoundedToolExecutor` caps active threads at `MAX_TOOL_WORKERS = 4` and outstanding invocations at `MAX_OUTSTANDING_TOOL_INVOCATIONS = 4`. Python threads blocked inside synchronous calls cannot be forcibly terminated; their semaphore slot remains held until the call returns, and lease fencing in `finish_dispatched_item()` prevents late-completing threads from mutating recovered or superseded DB state.

## 6. Verification Results

| Check | Command | Exit Code | Result |
| --- | --- | --- | --- |
| Stage 2.2 Unit Tests | `.\backend\.venv\Scripts\python.exe -m pytest tests\backend\test_phase6d3_execution_services.py -v` | 0 | `11 passed, 1 warning in 5.84s` |
| Stage 2.2 PG16 Integration Tests | `.\backend\.venv\Scripts\python.exe -m pytest tests\integration\test_pg_phase6d3_execution_services.py -v` | 0 | `6 passed, 2 warnings in 34.89s` |
| Full Backend Suite | `.\backend\.venv\Scripts\python.exe -m pytest tests\backend -q` | 0 | `122 passed, 2 skipped` (opt-in live Gemini eval tests skipped) |
| Ruff | `.\backend\.venv\Scripts\python.exe -m ruff check backend\app tests\backend\test_phase6d3_execution_services.py tests\integration\test_pg_phase6d3_execution_services.py` | 0 | `All checks passed!` |
| Mypy | `.\backend\.venv\Scripts\python.exe -m mypy backend\app` | 0 | `Success: no issues found in 78 source files` |
| Alembic Head | `cd backend; .\.venv\Scripts\python.exe -m alembic heads` | 0 | `0017_phase6d3_execution (head)` |
| Frontend Typecheck / Tests / Build | `cd frontend; npm run typecheck; if ($?) { npm test }; if ($?) { npm run build }` | 0 | `tsc -b --noEmit` passed; Vitest `6 files / 20 passed`; Vite built `dist/assets/index-cM_TMU1c.js` |

# PAIOS Phase 6D.3 — Stage 2.3 Late-Result Reconciliation and Verification Integrity Remediation Report

**Status:** Stage 2.3 Complete — Awaiting Independent Review (Stage 3 NOT started; no Stage 1 schema/migration/trigger changes)

## 1. Root Causes and Lifecycle Before / After

| Finding | Root Cause | Before (Stage 2.2) | After (Stage 2.3) |
| --- | --- | --- | --- |
| **S2.2-H01** (Late-result lifecycle) | `finish_dispatched_item()` marked timeouts as `ExecutionRecord(status='timed_out')` and `fenced_expired` discarded completed worker results, while `resolve_uncertain_item()` required `ExecutionRecord(status='succeeded')` with `output_json`. No production hook captured a timed-out/fenced worker's eventual completion. | Timed-out or lease-fenced worker completions were discarded; `CONFIRMED_EXECUTED` was unreachable without manual DB mutation. | `BoundedToolExecutor` returns a `BoundedSubmission(future, release_once)` and `invoke_registered_mock_tool()` attaches `late_result_callback` when a submitted invocation times out while still running. `run_execution_chunk()` also invokes `capture_late_tool_result()` on `fenced_expired` completions. `capture_late_tool_result()` durably records `ExecutionRecord(status='succeeded' \| 'failed', output_json=..., finished_at=..., verification_status=None)` + `AuditEvent(planning_execution.late_result_captured)` without mutating `PlanningExecutionItem`, `Workflow`, `PlanStep`, or `PlanningExecutionBatch`. `resolve_uncertain_item()` then reconciles the item atomically. |
| **S2.2-H02** (Verification integrity) | `resolve_uncertain_item()` trusted caller-supplied `verification_passed` for `CONFIRMED_EXECUTED` instead of running the deterministic verifier on `ExecutionRecord.output_json`. | Caller could supply `verification_passed=True` (or `False`) without re-verifying `ExecutionRecord.output_json`. | `resolve_uncertain_item()` always evaluates `ExecutionRecord.output_json` using `_verify_registered_tool_output()` with persisted `step.tool_name`, `step.tool_args_json`, `step.expected_output`, `step.verification_criteria`, and 8-field `execution_binding` (`criteria_evaluated_scope: "fixed_tool_contract_only"`). Any caller-supplied `verification_passed` that contradicts deterministic verification is rejected (`ExecutionValidationError`). |

## 2. Files and Functions Changed

- `backend/app/services/planning_execution_runner.py`:
  - Added `BoundedSubmission`, updated `BoundedToolExecutor.try_submit()` with idempotent single-release `release_once` accounting (preventing double-release or slot leaks on cancellation/callbacks).
  - Updated `invoke_registered_mock_tool()` with `late_result_callback` on still-running timeouts.
  - Added `capture_late_tool_result()` and `_ver_evidence_matches()`.
  - Updated `resolve_uncertain_item()` to run `_verify_registered_tool_output()` deterministically on persisted `ExecutionRecord.output_json`, validate/create `VerificationRecord`, and settle all 7 entities atomically.
  - Updated `run_execution_chunk()` to wire `settled_event`-synchronized `late_result_callback` and `fenced_expired` late capture.
- `tests/backend/test_phase6d3_execution_services.py`: Added `test_stage23_late_result_negative_adversarial_and_verification_integrity`, `test_stage23_late_result_rejected_when_newer_retry_batch_exists`, and `test_stage23_worker_callback_cannot_double_release_or_corrupt_accounting`.
- `tests/integration/test_pg_phase6d3_execution_services.py`: Added `test_pg_stage23_genuine_late_result_capture_and_reconciliation` and `test_pg_stage23_worker_completion_after_lease_expiry_captures_without_overwriting`.

## 3. Transaction and Lock Boundaries

- **Tool execution:** `invoke_registered_mock_tool()` executes completely outside any SQLAlchemy session or row lock.
- **`capture_late_tool_result()`:** Opens its own short-lived session, locks `PlanningExecutionItem` then `ExecutionRecord` (`FOR UPDATE` on PostgreSQL), validates all 8 immutable identity fields (`id`, `workflow_id`, `plan_id`, `plan_step_id`, `tool_name`, `attempt_number`, `idempotency_key`, `input_payload_hash`), rejects newer retry batches and already-settled items, writes `ExecutionRecord` + `AuditEvent`, and commits. It never modifies `PlanningExecutionItem`, `Workflow`, `PlanStep`, or `PlanningExecutionBatch`.
- **`resolve_uncertain_item()`:** Locks `PlanningExecutionBatch -> PlanningExecutionItem -> Workflow` (`FOR UPDATE` on PostgreSQL) and atomically settles `ExecutionRecord`, `VerificationRecord`, `PlanStep`, `Workflow`, `PlanningExecutionResolution`, `PlanningExecutionItem`, and `PlanningExecutionBatch` in one transaction.

## 4. Duplicate, Conflicting, and Unsupported Paths

- **Duplicate late-result delivery:** Identical `tool_output` (or identical `tool_error` on failed capture) returns `"duplicate_idempotent"` without mutation.
- **Conflicting late-result delivery:** Different `tool_output` or `tool_error` vs `succeeded` fails closed with `ExecutionConflictError`.
- **`CONFIRMED_NOT_EXECUTED`:** Remains fail-closed (`ExecutionValidationError`) after `Tx4a_start` because no external provider non-execution evidence adapter tied to `idempotency_key` is implemented in Stage 2.
- **Worker capacity limitation:** `BoundedToolExecutor` preserves `MAX_TOOL_WORKERS = 4` and `MAX_OUTSTANDING_TOOL_INVOCATIONS = 4`. Blocked synchronous Python threads cannot be forcibly killed and hold their capacity slot until they return; `release_once` guarantees a slot can never be released twice.

## 5. Verification Results

| Check | Command | Exit Code | Result |
| --- | --- | --- | --- |
| Stage 2.3 Unit Tests | `.\backend\.venv\Scripts\python.exe -m pytest tests\backend\test_phase6d3_execution_services.py -v` | 0 | `14 passed, 1 warning in 7.75s` |
| Stage 2.3 PG16 Integration Tests | `.\backend\.venv\Scripts\python.exe -m pytest tests\integration\test_pg_phase6d3_execution_services.py -v` | 0 | `8 passed, 2 warnings in 43.66s` |
| Full Backend Suite | `.\backend\.venv\Scripts\python.exe -m pytest tests\backend -q` | 0 | `125 passed, 2 skipped, 90 warnings in 147.33s` (opt-in live Gemini eval tests skipped) |
| Ruff | `.\backend\.venv\Scripts\python.exe -m ruff check backend\app tests\backend\test_phase6d3_execution_services.py tests\integration\test_pg_phase6d3_execution_services.py` | 0 | `All checks passed!` |
| Mypy | `.\backend\.venv\Scripts\python.exe -m mypy backend\app` | 0 | `Success: no issues found in 78 source files` |
| Alembic Head | `cd backend; .\.venv\Scripts\python.exe -m alembic heads` | 0 | `0017_phase6d3_execution (head)` |
| Frontend Typecheck / Tests / Build | `cd frontend; npm run typecheck; if ($?) { npm test }; if ($?) { npm run build }` | 0 | `tsc -b --noEmit` passed; Vitest `6 files / 20 passed`; Vite built `dist/assets/index-cM_TMU1c.js` |

# PAIOS Phase 3A — Human Approval and Controlled Execution

**Date:** 2026-12-10  
**Scope:** Complete human approval lifecycle, controlled explicit execution, durable execution attempt ledger, and frontend approval/execution workflow.

---

## 1. Approval Lifecycle (`backend/app/orchestration/approvals.py`)

### States (`ApprovalStatus`)
`PENDING`, `APPROVED`, `REJECTED`, `EXPIRED`, `REVOKED`, `CONSUMED`.

### Transition Table (`ALLOWED_APPROVAL_TRANSITIONS`)
| From | Allowed To |
| --- | --- |
| `PENDING` | `APPROVED`, `REJECTED`, `EXPIRED`, `REVOKED` |
| `APPROVED` | `CONSUMED`, `REVOKED`, `EXPIRED` |
| `REJECTED`, `EXPIRED`, `REVOKED`, `CONSUMED` | *(terminal — none)* |

All approval state transitions use atomic conditional updates (`WHERE id = ... AND status = current`) to prevent double-resolution or concurrent consumption races.

### Security Invariants Enforced
1. **Owner-only resolution & revocation:** `workflow.user_id == user.id` and `approval.user_id == user.id`.
2. **Single resolution:** `PENDING` can be resolved once; double resolution returns `409 Conflict`.
3. **Strict binding:** `ApprovalRequest` binds `user_id`, `workflow_id`, `plan_id`, `plan_step_id`, `capability`, `risk_class`, `action_payload_json`, `payload_hash` (SHA-256), and `expires_at`.
4. **Tamper detection:** Any change to `tool_name`, `required_capability`, or `tool_args_json` changes `compute_step_payload_hash(step)` and fails `resolve_approval` or `verify_and_consume_approval`.
5. **Separation of approval and execution:** Approving transitions `WAITING_APPROVAL -> READY` without executing. Execution requires a separate `POST /api/v1/workflows/{id}/execute` request.

---

## 2. Execution & Idempotency Semantics (`executor.py`, `engine.py`)

- **Registered mock tools only:** `research.mock_search`, `workspace.mock_list`, `task.mock_create_or_update`, `artifact.mock_create`.
- **Fresh policy revalidation:** `execute_ready_workflow()` re-evaluates `evaluate_step_policy()` immediately before each step.
- **Durable execution attempt ledger (`execution_records`):** Records `workflow_id`, `plan_id`, `plan_step_id`, `attempt_number`, `idempotency_key` (`{workflow_id}:{step_id}:attempt:{attempt_number}`), `input_payload_hash`, `status`, `verification_status`, `started_at`, `finished_at`, `output_json` / `error_message`.
- **Uniqueness:** DB `UniqueConstraint("plan_step_id", "attempt_number")` and `UNIQUE(idempotency_key)`.
- **Retry & duplicate semantics:**
  - **Already `succeeded` or in-flight `started`:** `execute_plan_step()` refuses to repeat the operation (`DuplicateExecutionError`).
  - **Failed or timed-out attempt:** A subsequent call to `execute_plan_step()` increments `attempt_number` and records a new attempt.
  - **Delivery guarantee:** At-most-once per `attempt_number` and no repeat of `succeeded` steps; not claimed as distributed exactly-once across external systems (mock tools only in Phase 3A).

---

## 3. API Endpoints (`/api/v1/workflows/{workflow_id}/...`)
- `GET /approvals` — list workflow approvals
- `GET /approvals/{approval_id}` — inspect approval
- `POST /approvals/{approval_id}/resolve` — `{"decision": "approve" | "reject"}` (`WAITING_APPROVAL -> READY` or `BLOCKED`)
- `POST /approvals/{approval_id}/revoke` — revoke `PENDING` or `APPROVED` approval (`-> BLOCKED`)
- `POST /execute` — explicitly execute a `READY` workflow (`READY -> RUNNING -> VERIFYING -> SUCCEEDED` or `FAILED`/`BLOCKED`)

---

## 4. Known Limitations & PostgreSQL Status
- **Live PostgreSQL:** **Not verified** in this environment (Docker Desktop daemon not running, no native PostgreSQL installed); migrations `0001`–`0004` and all tests ran on isolated SQLite (`PRAGMA foreign_keys=ON`).
- **Mock tools only:** No local worker, live LLM provider, or external connectors are implemented.


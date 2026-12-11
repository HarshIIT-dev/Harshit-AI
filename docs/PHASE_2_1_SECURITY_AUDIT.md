# PAIOS Phase 2.1 — Independent Orchestration Security and Reliability Audit

**Audit Date:** 2026-12-10  
**Scope:** State machine integrity, policy engine & agent trust boundaries, execution idempotency, plan completeness & verification integrity, approval security, API ownership isolation, database/migration integrity, and frontend correctness.

---

## 1. Executive Summary
The Phase 2 orchestration engine was independently audited against code paths (not documentation). Five genuine security and reliability weaknesses were identified and fixed: missing atomic compare-and-swap (CAS) enforcement on `workflows.state_version`, missing backend manifest binding between `tool_name` and `(required_capability, risk_class)`, missing DB-backed completeness verification before `SUCCEEDED`, missing `IntegrityError` handling on concurrent `ExecutionRecord` inserts, and missing `expires_at` / `(plan_id, step_key)` DB constraints.

**Recommendation:** **Phase 2.1 Accepted** for mock-provider orchestration on isolated SQLite; **not production-ready** until live PostgreSQL migrations and tests are executed.

---

## 2. Files Inspected
- `backend/app/orchestration/state_machine.py`, `agents.py`, `provider.py`, `plan_validator.py`, `policy.py`, `executor.py`, `engine.py`
- `backend/app/db/models.py`, `backend/alembic/versions/0002_phase2_orchestration.py`
- `backend/app/api/v1/workflows.py`, `backend/app/schemas/workflows.py`
- `frontend/src/pages/WorkflowsPage.tsx`, `frontend/src/api/client.ts`, `frontend/src/api/types.ts`
- `tests/backend/test_orchestration_phase2.py`

---

## 3. Findings & Fixes Implemented

| ID | Severity | Finding & Evidence | Fix Implemented |
| --- | --- | --- | --- |
| **AUD-201** | **High** | **Optimistic concurrency (`state_version`) not enforced at DB level:** `transition_workflow()` in `state_machine.py` incremented `workflow.state_version` in Python without a conditional `WHERE state_version = expected_version` update, allowing concurrent transitions (e.g., runner vs `cancel`) to silently overwrite each other. | Added atomic CAS `UPDATE workflows SET state=..., state_version=next_version WHERE id=... AND state_version=expected_version AND state=current` in `state_machine.py`, raising `ConcurrentWorkflowModificationError` (mapped to HTTP `409` in `workflows.py`). |
| **AUD-202** | **High** | **Policy-to-tool manifest binding gap:** `plan_validator.py` and `policy.py` validated `required_capability` and `tool_name` independently. A manipulated Planner output could pair a write tool (`task.mock_create_or_update`) with `research.read` / `A0` and receive `ALLOW`. | Added authoritative `TOOL_MANIFESTS` mapping in `plan_validator.py` and enforced exact `(required_capability, risk_class)` match in `validate_proposed_plan()`, `evaluate_step_policy()` (`POL-MANIFEST-MISMATCH`), and `execute_plan_step()`. |
| **AUD-203** | **High** | **Missing DB completeness gate before `SUCCEEDED`:** `engine.py` relied on in-loop variables without verifying from persisted DB records that every mandatory step had both a `succeeded` `ExecutionRecord` and a `passed` `VerificationRecord`. | Added explicit DB verification query in `engine.py` checking `plan.validation_status == "valid"`, non-empty steps, and `ExecutionRecord(status="succeeded")` + `VerificationRecord(status="passed")` for every `PlanStep` before `SUCCEEDED`. |
| **AUD-204** | **Medium** | **Concurrent duplicate execution race:** `execute_plan_step()` checked `ExecutionRecord` via `SELECT` before `INSERT`, which could raise an unhandled `IntegrityError` under concurrent races. | Wrapped `db.flush()` on `ExecutionRecord` creation in `try ... except IntegrityError` and raised `DuplicateExecutionError`. |
| **AUD-205** | **Medium** | **Approval expiry & DB unique step-key constraint:** `approval_requests` lacked `expires_at`, and `plan_steps` lacked a DB-level `UniqueConstraint("plan_id", "step_key")`. | Added migration `0003_phase2_1_hardening.py` with `approval_requests.expires_at` and `uq_plan_steps_plan_id_step_key`, plus `validate_approval_for_step()` in `policy.py` (verifying owner, workflow/step binding, expiry, and `payload_hash`). |

---

## 4. Approval & Frontend Verification
- **Interactive approval resolution:** Intentionally **not** implemented in Phase 2/2.1 (deferred to Phase 3). `WAITING_APPROVAL` workflows pause safely with `ApprovalRequest(status="pending", expires_at=...)` and can only be inspected or cancelled.
- **Frontend (`WorkflowsPage.tsx`):** Displays persisted backend states, failure/block reasons, plan steps, verification records, agent runs, and chronological events; transitions to Login on `401`.

---

## 5. Tests Added (`tests/backend/test_phase2_1_audit.py`)
- `test_concurrent_state_transition_rejected_by_cas`
- `test_terminal_states_cannot_transition_to_any_state`
- `test_manifest_mismatch_and_manipulated_risk_rejected`
- `test_approval_binding_ownership_expiry_and_payload_tampering`
- `test_unique_plan_step_key_constraint_and_migration_downgrade`
- `test_concurrent_duplicate_execution_blocked`

---

## 6. Remaining Limitations & PostgreSQL Status
- **Live PostgreSQL:** **Outstanding / Not verified.** Docker Desktop daemon is not running and no native PostgreSQL server is installed in this environment. All migration (`0001` -> `0002` -> `0003`) and concurrency/idempotency tests ran against isolated temporary SQLite databases (`PRAGMA foreign_keys=ON`).
- **Sequential workflow execution:** `POST /api/v1/workflows` executes synchronously within the request; background worker execution is deferred to Phase 3.

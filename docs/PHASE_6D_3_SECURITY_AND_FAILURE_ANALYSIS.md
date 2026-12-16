# PAIOS — Phase 6D.3: Execution Security & Failure Analysis

**Status:** Design Only

---

## 1. Execution Security Controls

- **Owner Isolation & Auth:** Every query, lock, and composite FK includes `user_id == current_user.id`; cross-user IDs return `404` without leaking existence. All mutating endpoints enforce CSRF validation.
- **Cryptographic Approval Binding:** `ApprovalRequest.action_payload_json` embeds `execution_binding = {"planning_plan_id", "planning_plan_version", "source_state_hash", "planning_plan_item_id", "task_id", "workflow_id"}`, covered by SHA-256 `payload_hash` (`compute_step_payload_hash()`). Any tampering or stale plan invalidates `validate_approval_for_step()`.
- **Pre-Execution Policy & Freshness Revalidation:** Immediately before `execute_approved_workflow()`, the coordinator acquires `_lock_input_fence()`, verifies `PlanningPlan.status == 'APPROVED'`, `now < expires_at`, and `build_planning_context().source_state_hash == batch.source_state_hash`, then evaluates `evaluate_step_policy()` per step (`A3` -> `DENY`, `A2` -> `REQUIRE_APPROVAL`, `A0`/`A1` -> `ALLOW` only within `TOOL_MANIFESTS`).
- **At-Most-Once Execution Guarantee (No Overclaiming):** Within PAIOS's DB-backed `ExecutionRecord` (`UNIQUE(idempotency_key)`, `UNIQUE(plan_step_id, attempt_number)`) and `ApprovalRequest` (`APPROVED -> CONSUMED` CAS), mock/internal steps are at-most-once per attempt. For future external side-effecting tools (Phase 6E/7), crash mid-HTTP-call cannot guarantee exactly-once without external idempotency keys, so `timed_out`/`started` records require explicit user inspection before retry.
- **Direct SQL / API Bypass Protection:** Composite owner FKs (`(planning_plan_id, user_id)`, `(planning_plan_item_id, user_id)`, `(workflow_id, user_id)`), partial unique index `uq_planning_exec_items_active_plan_item`, and `ExecutionRecord` unique constraints enforce invariants in PostgreSQL 16 even outside service code.

---

## 2. Failure & Edge-Case Analysis (14 Required Scenarios)

| # | Scenario | Expected Behavior & Recovery |
| --- | --- | --- |
| 1 | **User approves planning proposal, never requests execution** | `PlanningPlan` stays `APPROVED` (`execution_authorized=False`). Zero `PlanningExecutionBatch`, `Workflow`, or `ExecutionRecord` rows created. |
| 2 | **User requests execution twice** | Same `idempotency_key` returns existing `PlanningExecutionBatch`. Different `idempotency_key` for an already-active `PlanningPlanItem` is rejected (`409 Conflict`) by `uq_planning_exec_items_active_plan_item`. |
| 3 | **Two execution requests arrive concurrently** | `_lock_input_fence()` + `PlanningPlan FOR UPDATE` + `uq_planning_exec_items_active_plan_item` serialize requests; first succeeds, second receives idempotent hit or `409 Conflict`. |
| 4 | **Task becomes blocked after planning approval** | Source mutation bumps `planning_input_fences` and changes `source_state_hash`. Preparation or pre-execution revalidation detects staleness (`409`) and blocks execution; item is marked `BLOCKED` if previewed/prepared. |
| 5 | **Planning proposal becomes stale** | Pre-prep / pre-auth / pre-run `source_state_hash` check fails -> batch transitions to `SUPERSEDED_BLOCKED`, pending `ApprovalRequest`s are `REVOKED`, unstarted `Workflow`s are `CANCELLED`. User must regenerate & approve a new plan. |
| 6 | **Plan is superseded before execution begins** | Same as #5: `PlanningPlan.status == 'SUPERSEDED'` blocks preparation/run, revokes pending approvals, and marks unstarted batch `SUPERSEDED_BLOCKED`. |
| 7 | **Execution approval expires** | `verify_and_consume_approval()` detects `expires_at <= now()`, transitions `ApprovalRequest` to `EXPIRED`, transitions `Workflow` to `EXPIRED` and batch to `EXPIRED`. User must prepare a new batch/request. |
| 8 | **Execution fails after some tasks succeeded** | Item 1 (`WorkflowState.SUCCEEDED` + `VerificationRecord.passed`) stays `VERIFIED` and reconcilable; item 2 (`FAILED`) marks batch `PARTIAL_SUCCESS`. User can reconcile item 1 and explicitly retry item 2 (new `attempt_number` + new `Workflow`) after freshness check. |
| 9 | **Backend crashes during execution** | Uncommitted transaction rolls back; if a step committed `ExecutionRecord(status='started')`, `Workflow` remains `RUNNING` or times out, preventing silent duplicate execution (`DuplicateExecutionError`). Recovery requires explicit inspect/cancel/retry. |
| 10 | **Workflow interrupted after a tool call** | `ExecutionRecord` records `'started'`/`'timed_out'`/`'failed'`; `VerificationRecord` is absent or `'failed'`; reconciliation is blocked. User inspects recorded output and cancels or retries. |
| 11 | **Verification fails** | `execute_approved_workflow()` transitions `Workflow` to `FAILED` (`VerificationFailedError`), `VerificationRecord.status = 'failed'`, item to `FAILED`. `submit_milestone_evidence()` is **never** called. |
| 12 | **Task succeeds, milestone evidence insufficient** | `submit_milestone_evidence()` sets `evidence_status = 'ready_for_review'`, but `update_milestone_status(..., 'completed')` is not auto-invoked; milestone stays `in_progress`/`pending` until criteria & dependencies are met. |
| 13 | **User cancels a workflow / batch** | Pending `ApprovalRequest`s are `REVOKED`; non-terminal `Workflow`s transition to `CANCELLED`; already-`VERIFIED` items remain `VERIFIED` and auditable. |
| 14 | **User attempts to execute another user's plan** | Owner-scoped queries + composite FKs reject access with `404 Not Found` and zero state mutation. |

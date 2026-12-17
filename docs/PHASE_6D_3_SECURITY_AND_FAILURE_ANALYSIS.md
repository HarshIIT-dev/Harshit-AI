# PAIOS — Phase 6D.3: Execution Security & Failure Analysis

**Status:** Design Only (Remediated)

---

## 1. Execution Security & Concurrency Controls

- **Owner Isolation & Auth:** Every query, lock, and composite FK includes `user_id == current_user.id`; cross-user IDs return `404` without leaking existence. Mutating endpoints enforce CSRF validation.
- **Policy Matrix:**
  - `A0`/`A1` (`TOOL_MANIFESTS` match): `ALLOW` via `evaluate_step_policy()`, transitioning `PREPARED -> AUTHORIZED` without an `ApprovalRequest`, while still requiring explicit user `run()`.
  - `A2` (`external.draft` or approval-gated): `REQUIRE_APPROVAL` via existing `ApprovalRequest` (`PENDING -> APPROVED -> CONSUMED`), bound to `(user_id, workflow_id, plan_id, plan_step_id, attempt_number, planning_plan_id, planning_plan_version, source_state_hash, planning_plan_item_id, task_id)` via SHA-256 `payload_hash`. Batch authorization never elevates an item's permission.
  - `A3`, unknown capabilities, or manifest mismatches: unconditionally `DENY` (`POL-A3-FORBIDDEN`, `POL-MANIFEST-MISMATCH`, `POL-FAIL-CLOSED`).
- **Fence-Protected Execution Claim:** Tx3 acquires `_lock_input_fence(user_id)` -> `PlanningPlan FOR UPDATE` -> `PlanningExecutionBatch FOR UPDATE` -> `PlanningExecutionItem FOR UPDATE`, revalidates `PlanningPlan.status == 'APPROVED'`, `expires_at`, and `source_state_hash`, and commits `PlanningExecutionItem.execution_status = 'CLAIMED'` **before** invoking any tool.
- **Outcome Uncertainty & Durable Invocation Ordering:** Before invoking `tool_fn(args)`, `Tx4a_start` durably commits `ExecutionRecord(status='started')` and `execution_outcome = 'UNCERTAIN'`. `ExecutionRecord.status == 'failed'` does **not** automatically prove non-execution; any failure after `Tx4a_start` defaults to `OUTCOME_UNCERTAIN` unless authoritative evidence bound to `idempotency_key` proves `CONFIRMED_NOT_EXECUTED` (never a generic HTTP `404`, missing receipt, or user ack alone). Absence of `ExecutionRecord` while `CLAIMED` proves invocation never began. `executor.py` guarantees per-attempt DB at-most-once, not global external exactly-once.
- **PostgreSQL 16 Integrity Enforcement *(Proposed — Pending Execution)*:** Dual 3-column FKs `(batch_id, planning_plan_id, user_id)` and `(planning_plan_item_id, planning_plan_id, user_id)`, retry-lineage FK `fk_pei_retry_item_lineage` + `uq_pei_retried_from_item` + `trg_pei_retry_lineage_check` (`FOR SHARE` on batch then source item), `trg_pei_state_tuple_guard` (complete 7-field tuple transition & immutability guard), `trg_peb_terminal_no_active_items` + `trg_pei_block_active_in_terminal_batch` (`FOR SHARE` on `planning_execution_batches` serializes even concurrent direct SQL), `ck_pei_retry_safety`, `ck_pei_outcome_status_consistency`, `ck_pei_resolution_fields` (`evidence_type`/`proof_ref` structure), column-specific `ON DELETE SET NULL`, and `uq_planning_exec_items_active_plan_item`. *(Note: SQL enforces structural JSON/key presence and tuple immutability; semantic proof validity against `ExecutionRecord` or signed provider receipts is service-enforced.)*

---

## 2. Failure & Recovery Matrix (All Required Scenarios)

| # | Scenario | Expected Behavior & Recovery |
| --- | --- | --- |
| 1 | **User approves planning proposal, never requests execution** | `PlanningPlan` stays `APPROVED` (`execution_authorized=False`). Zero batches, workflows, or execution records created. |
| 2 | **User requests execution twice** | Same `idempotency_key` returns existing batch. Different key for active/uncertain/verified item fails with `409 Conflict` via `uq_planning_exec_items_active_plan_item`. |
| 3 | **Two execution requests arrive concurrently** | `_lock_input_fence()` + `PlanningPlan FOR UPDATE` + partial unique index serialize requests; one succeeds, second receives idempotent hit or `409 Conflict`. |
| 4 | **Task becomes blocked after planning approval** | Source edit bumps `planning_input_fences` and changes `source_state_hash`. Preparation or Tx3 claim detects staleness (`409`), cancels unstarted items, and blocks execution. |
| 5 | **Planning proposal becomes stale (incl. mid-batch between item 1 & item 2)** | Tx3 for item 2 detects `source_state_hash != batch.source_state_hash`, cancels remaining unstarted items (`CANCELLED`), revokes pending approvals, preserves item 1 (`VERIFIED`), and transitions batch to `PARTIAL_SUCCESS` (if item 1 verified) or `SUPERSEDED_BLOCKED`. Never executes item 2 from a stale plan. |
| 6 | **Plan is superseded before execution begins** | Tx2/Tx3 detects `PlanningPlan.status != 'APPROVED'`, revokes pending `ApprovalRequest`s, marks unstarted items `CANCELLED`, and transitions batch to `SUPERSEDED_BLOCKED`. |
| 7 | **Execution approval expires** | `verify_and_consume_approval()` transitions `ApprovalRequest` -> `EXPIRED`, `Workflow` -> `EXPIRED`, unstarted batch -> `EXPIRED`. User must prepare a new batch/request. |
| 8 | **Execution fails deterministically after some tasks succeeded** | Verified item stays `VERIFIED` (`EXECUTED` + `PASSED`); failed item is `FAILED` with `execution_outcome = 'NOT_EXECUTED'` (`retry_eligible = true`) **only** if proven pre-invocation, or `execution_outcome = 'EXECUTED'` + `verification_outcome = 'FAILED'` (`retry_eligible = false`). Batch becomes `PARTIAL_SUCCESS`; only `retry_eligible = true` items can create a new retry batch. |
| 9 | **Process termination BEFORE `Tx4a_start` (while `CLAIMED`, no `ExecutionRecord`)** | Absence of `ExecutionRecord` proves invocation never began. Enters `OUTCOME_UNCERTAIN`; `resolve-uncertain` establishes `CONFIRMED_NOT_EXECUTED` (`FAILED`, `NOT_EXECUTED`, `retry_eligible = true`). |
| 10 | **Process termination DURING tool call / timeout / `ExecutionRecord(status='failed')` after `Tx4a_start`** | `Tx4a_start` already committed; `ExecutionRecord(status='started'|'timed_out'|'failed')` defaults to `OUTCOME_UNCERTAIN` (`retry_eligible = false`). **Never auto-replayed.** Generic HTTP 404 or missing receipt is not proof of non-execution. |
| 11 | **Process termination AFTER tool call before persisting result / DB commit failure** | Tool side effect may have occurred while DB rolled back or stayed `started`. Enters `OUTCOME_UNCERTAIN`; **never auto-replayed**; user ack alone cannot unlock retry. |
| 12 | **Verification interrupted or verification fails** | Interrupted mid-verification (`ExecutionRecord.succeeded` without `VerificationRecord`): `OUTCOME_UNCERTAIN` (`CONFIRMED_EXECUTED` -> `VERIFIED` or `FAILED` w/ `retry_eligible = false`). If `VerificationRecord.failed`: `Workflow`/`Item` -> `FAILED`, `execution_outcome = 'EXECUTED'`, `verification_outcome = 'FAILED'`, `retry_eligible = false`. |
| 13 | **Task succeeds, milestone evidence insufficient** | Idempotent reconciliation sets `GoalMilestone.evidence_status = 'ready_for_review'`, but `update_milestone_status(..., 'completed')` is not auto-invoked; milestone stays open until criteria & dependencies are met. |
| 14 | **User cancels a batch / workflow** | `RUNNING -> CANCELLING` if any `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN`/`VERIFIED`/`RECONCILED`/`EXECUTED` item exists. Stops scheduling new items, cancels pre-claim items, revokes unconsumed approvals, preserves `VERIFIED`/`RECONCILED`, and exits `CANCELLING` only once 0 `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN` remain. |
| 15 | **User attempts to execute another user's plan** | Owner-scoped queries + composite FKs reject access with `404 Not Found` and zero state mutation. |

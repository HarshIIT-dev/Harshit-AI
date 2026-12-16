# PAIOS — Phase 6D.3: Integration State Machine & Progress Semantics

**Status:** Design Only (Final Safety & Integrity Remediation)

---

## 1. Six Distinct State Planes (Never Conflated)

| Plane | Model / Column | States |
| --- | --- | --- |
| 1. Planning Proposal | `PlanningPlan.status` | `DRAFT`, `READY_FOR_REVIEW`, `APPROVED`, `REJECTED`, `SUPERSEDED`, `EXPIRED`, `STALE` |
| 2. Execution Batch | `PlanningExecutionBatch.status` | `PREPARED`, `AWAITING_AUTHORIZATION`, `AUTHORIZED`, `RUNNING`, `CANCELLING`, `PARTIAL_SUCCESS`, `SUCCEEDED`, `FAILED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` |
| 3. Execution Item | `PlanningExecutionItem.execution_status` | `PENDING_ELIGIBILITY`, `BLOCKED`, `SKIPPED`, `WORKFLOW_CREATED`, `AWAITING_APPROVAL`, `READY`, `CLAIMED`, `RUNNING`, `OUTCOME_UNCERTAIN`, `VERIFIED`, `FAILED`, `CANCELLED`, `RECONCILED` |
| 4. Execution Approval | `ApprovalRequest.status` | `PENDING`, `APPROVED`, `REJECTED`, `EXPIRED`, `REVOKED`, `CONSUMED` |
| 5. Workflow Execution | `Workflow.state` | `CREATED`, `VALIDATING`, `PLANNING`, `WAITING_APPROVAL`, `READY`, `RUNNING`, `VERIFYING`, `SUCCEEDED`, `FAILED`, `CANCELLED`, `EXPIRED`, `BLOCKED` |
| 6. Task / Milestone / Goal | `Task.status`, `GoalMilestone.status`, `GoalMilestone.evidence_status`, `Goal.progress` | Governed by Phase 1 & Phase 6B deterministic rules |

---

## 2. Execution Batch State Transitions

| Current Status | Allowed Target Statuses | Trigger / Guard | Terminal? |
| --- | --- | --- | :---: |
| `PREPARED` | `AWAITING_AUTHORIZATION`, `AUTHORIZED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` | `AUTHORIZED` directly if all eligible items are `A0`/`A1` (`0` required `ApprovalRequest`s) | No |
| `AWAITING_AUTHORIZATION` | `AUTHORIZED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` | All required `A2` `ApprovalRequest`s `APPROVED` | No |
| `AUTHORIZED` | `RUNNING`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` | Explicit user `run()` after `_lock_input_fence()` + freshness revalidation | No |
| `RUNNING` | `SUCCEEDED`, `PARTIAL_SUCCESS`, `FAILED`, `CANCELLING`, `CANCELLED` | `CANCELLED` directly **only** if 0 items are `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN`/`VERIFIED`; otherwise `RUNNING -> CANCELLING` | No |
| `CANCELLING` | `CANCELLED`, `PARTIAL_SUCCESS`, `FAILED` | Stops scheduling new items, cancels unstarted items, revokes pending approvals. Exits `CANCELLING` only once 0 items remain `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN`: `PARTIAL_SUCCESS` if >=1 `VERIFIED`/`RECONCILED`; `FAILED` if 0 `VERIFIED` and >=1 item has `execution_outcome = 'EXECUTED'`; `CANCELLED` only if 0 items executed or remain uncertain. | No |
| `PARTIAL_SUCCESS` | `CANCELLING`, `CANCELLED` | **Non-terminal** for item reconciliation & `OUTCOME_UNCERTAIN` inspection; **retries** create a **new** linked `PlanningExecutionBatch` rather than mutating this batch's historical counters | **No** |
| `SUCCEEDED`, `FAILED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` | *(none)* | Terminal batch states (`SUCCEEDED` still permits idempotent evidence reconciliation of `VERIFIED` items) | **Yes** |

---

## 3. Execution Item State Transitions & Safe `OUTCOME_UNCERTAIN` Resolution

| Stage | Status | Allowed Next Statuses | Cancelable? | Retryable? | Reconcilable? |
| --- | --- | --- | :---: | :---: | :---: |
| Not started | `PENDING_ELIGIBILITY` | `BLOCKED`, `SKIPPED`, `WORKFLOW_CREATED`, `CANCELLED` | Yes | N/A | No |
| Not started (ineligible) | `BLOCKED`, `SKIPPED` | `CANCELLED` | Yes | No (must re-prepare) | No |
| Not started (mapped) | `WORKFLOW_CREATED` | `AWAITING_APPROVAL`, `READY`, `BLOCKED`, `CANCELLED` | Yes | N/A | No |
| Not started (gated) | `AWAITING_APPROVAL` | `READY`, `CANCELLED`, `FAILED` | Yes | N/A | No |
| Not started (ready) | `READY` | `CLAIMED`, `BLOCKED`, `CANCELLED` | Yes | N/A | No |
| Durably claimed | `CLAIMED` | `RUNNING`, `OUTCOME_UNCERTAIN`, `FAILED` | **No** | **No** | No |
| Executing | `RUNNING` | `VERIFIED`, `FAILED`, `OUTCOME_UNCERTAIN` | **No** | **No** | No |
| Outcome uncertain | `OUTCOME_UNCERTAIN` | `FAILED` *(only via `CONFIRMED_NOT_EXECUTED` or `CONFIRMED_EXECUTED` w/ failed verification)*, `VERIFIED` *(only via `CONFIRMED_EXECUTED` + passed verification)* | **No** | **Only if `CONFIRMED_NOT_EXECUTED`** | Only after `VERIFIED` |
| Outcome known (failed) | `FAILED` | *(terminal for this attempt; new batch + attempt via `retry` **only** when `execution_outcome == 'NOT_EXECUTED' AND retry_eligible == true`)* | No | **Only if `execution_outcome == 'NOT_EXECUTED'` and `retry_eligible == true`** | No |
| Outcome known & verified | `VERIFIED` | `RECONCILED` | No | **Never** | **Yes** |
| Reconciled | `RECONCILED` | *(terminal)* | No | **Never** | Idempotent no-op |
| Cancelled | `CANCELLED` | *(terminal)* | No | New preparation only | No |

### Three Evidence-Gated Outcomes for `resolve-uncertain`
1. **`CONFIRMED_NOT_EXECUTED`** -> sets `execution_status = 'FAILED'`, `execution_outcome = 'NOT_EXECUTED'`, `verification_outcome = 'NOT_RUN'`, `retry_eligible = true`, `resolution_outcome = 'CONFIRMED_NOT_EXECUTED'`. **Retry eligible** (via new linked batch/attempt).
   - *Mock tools:* DB confirms no `ExecutionRecord` exists (`CLAIMED` crash pre-call) or `ExecutionRecord.status == 'failed'` before state mutation.
   - *Future external tools:* Signed external provider lookup (`NOT_EXECUTED` / `404` for `idempotency_key`) stored in `resolution_evidence_json`. User acknowledgement alone without evidence is **rejected**.
2. **`CONFIRMED_EXECUTED`** -> sets `execution_outcome = 'EXECUTED'`, `retry_eligible = false`, `resolution_outcome = 'CONFIRMED_EXECUTED'`, and runs/checks `VerificationRecord`:
   - If verification passed: `execution_status = 'VERIFIED'`, `verification_outcome = 'PASSED'` (reconcilable; **retry strictly prohibited**).
   - If verification failed: `execution_status = 'FAILED'`, `verification_outcome = 'FAILED'` (**retry strictly prohibited**; `ck_pei_retry_safety` enforces `retry_eligible = false`).
   - *Mock tools:* `ExecutionRecord.status == 'succeeded'` exists (interrupted before/during `VERIFYING`).
   - *Future external tools:* Provider receipt confirms execution (`external_receipt_id`) stored in `resolution_evidence_json`.
3. **`STILL_UNKNOWN`** -> preserves `execution_status = 'OUTCOME_UNCERTAIN'`, `execution_outcome = 'UNCERTAIN'`, `retry_eligible = false`, `resolution_outcome = 'STILL_UNKNOWN'`. Remains locked in `uq_planning_exec_items_active_plan_item`; **retry strictly prohibited**.

*(Component Authority: Only the execution coordinator/verifier sets `execution_outcome` and `verification_outcome` during `Tx4` or evidence-validated `resolve-uncertain`; `retry_eligible` is derived strictly from `execution_outcome == 'NOT_EXECUTED' AND execution_status == 'FAILED'` and enforced by `ck_pei_retry_safety`.)*

---

## 4. Evidence-Based Goal & Milestone Progress Rules (Phase 6B Preservation)

1. **Batch Success != Milestone Acceptance:** A batch reaches `SUCCEEDED` when all eligible items reach `VERIFIED`, independent of milestone evidence acceptance.
2. **Idempotent Reconciliation (`VERIFIED -> RECONCILED`):**
   - Locks `PlanningExecutionItem FOR UPDATE`. If `evidence_submitted` is `True`, returns idempotently.
   - Uses `evidence_reference = f"workflow:{workflow_id};execution:{exec_record_id};verification:{ver_record_id}"` and checks `GoalMilestone.evidence_json` for duplicates before calling `submit_milestone_evidence()` (`evidence_status = 'ready_for_review'`, advances `goal.version`), recording `planning_execution.reconciled` in `audit_events`.
3. **No Silent Completion:** `update_milestone_status(..., 'completed')` is never auto-called; `Goal.progress` and `Goal.health` update solely via `compute_goal_progress()` and `compute_goal_health()`. `Task.status` is not auto-completed unless explicit task completion criteria permit it.

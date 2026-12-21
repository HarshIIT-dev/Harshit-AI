# PAIOS — Phase 6D.3: Integration Architecture

**Status:** Design Only (Remediated)

---

## 1. Verified Existing Interfaces Reused by Phase 6D.3

| Layer | File & Verified Symbols | Constraint / Guarantee Reused |
| --- | --- | --- |
| **Planning Lifecycle** | `backend/app/services/planning_service.py`: `_lock_input_fence()`, `refresh_planning_proposal_freshness()`, `PlanningPlan`, `PlanningPlanItem` | `APPROVED` plans are immutable (`trg_planning_plans_immutable`), unique per scope (`uq_planning_plans_one_approved_per_scope`), and serialized against source edits via `planning_input_fences`. |
| **Planning Context** | `backend/app/services/planning_context.py`: `build_planning_context()` | Deterministic `source_state_hash` over live `Task`, `Goal`, `GoalMilestone`, `GoalMilestoneDependency`, `Project`, and `PlanningCapacitySettings`. |
| **Goal Intelligence** | `backend/app/services/goal_intelligence.py`: `submit_milestone_evidence()`, `update_milestone_status()`; `goal_progress.py`: `validate_dependency_dag()`, `compute_goal_progress()`, `compute_goal_health()` | Milestones require `evidence_status` + dependency completion; `lock_goal_for_mutation()` + `advance_goal_version()` protect concurrent goal updates. |
| **Workflow State Machine** | `backend/app/orchestration/state_machine.py`: `WorkflowState`, `ALLOWED_TRANSITIONS`, `TERMINAL_STATES`, `transition_workflow()` | Optimistic `state_version` CAS + immutable `WorkflowEvent` log. |
| **Policy & Validation** | `backend/app/orchestration/plan_validator.py`: `TOOL_MANIFESTS`, `REGISTERED_MOCK_TOOLS`, `validate_proposed_plan()`; `policy.py`: `evaluate_step_policy()`, `compute_step_payload_hash()`, `validate_approval_for_step()` | Deterministic `ALLOW` (`A0`/`A1`), `REQUIRE_APPROVAL` (`A2`), `DENY` (`A3` / manifest mismatch). |
| **Approval Ledger** | `backend/app/orchestration/approvals.py`: `ApprovalStatus`, `resolve_approval()`, `revoke_approval()`, `verify_and_consume_approval()` | Atomic `UPDATE ... WHERE status = ...` single-use consumption (`APPROVED -> CONSUMED`), expiry check, and `payload_hash` verification. |
| **Executor & Engine** | `backend/app/orchestration/executor.py`: `execute_plan_step()`; `engine.py`: `execute_approved_workflow()` | Timeout-bounded execution, `ExecutionRecord` (`UNIQUE(idempotency_key)`, `UNIQUE(plan_step_id, attempt_number)`), and independent `verifier` -> `VerificationRecord`. |
| **Audit & Auth** | `backend/app/services/audit.py`: `record_audit_event()`; `core/security.py`: `get_current_user()`, CSRF | Owner-scoped isolation and transactional audit trail. |

---

## 2. Freshness, Lock Lifetime & End-to-End Integration Lifecycle

```mermaid
flowchart LR
    P["PlanningPlan (APPROVED)"] -->|"Tx1: _lock_input_fence + hash check -> Prepare"| B["Batch (PREPARED -> AWAITING_AUTH or AUTHORIZED)"]
    B -->|"Tx2: _lock_input_fence + resolve_approval() (A2 only)"| A["ApprovalRequest (APPROVED)"]
    A -->|"Tx3 (per item): _lock_input_fence + hash check -> CLAIMED"| C["PlanningExecutionItem (CLAIMED)"]
    C -->|"Tx4: execute_approved_workflow()"| E["VERIFIED / FAILED / OUTCOME_UNCERTAIN"]
    E -->|"Tx5: idempotent submit_milestone_evidence()"| R["RECONCILED"]
```

### Exact `_lock_input_fence()` Transaction & Lock Lifetime
1. **Tx1 — Execution Preparation (`prepare-execution`):**
   - Lock order: `_lock_input_fence(db, user_id)` -> `PlanningPlan FOR UPDATE` -> `PlanningPlanItem`s.
   - Verifies `PlanningPlan.status == 'APPROVED'`, `now < expires_at`, and `build_planning_context().source_state_hash == plan.source_state_hash`.
   - Creates `PlanningExecutionBatch`, `PlanningExecutionItem`s, `Workflow`s, `Plan`s, `PlanStep`s, and (for `A2` steps only) `ApprovalRequest`s.
   - Commits Tx1 and releases the fence lock.
2. **Tx2 — Execution Authorization (`resolve`, for `A2` items):**
   - Lock order: `_lock_input_fence(db, user_id)` -> `PlanningPlan FOR UPDATE` -> `PlanningExecutionBatch FOR UPDATE` -> `ApprovalRequest FOR UPDATE`.
   - Revalidates `PlanningPlan.status == 'APPROVED'` and `source_state_hash` before calling `resolve_approval()`. Commits Tx2.
   - *(Note: For `A0`/`A1`-only batches, `prepare-execution` transitions `PREPARED -> AUTHORIZED` directly with zero `ApprovalRequest`s, while still requiring explicit user `run()`.)*
3. **Tx3 — Durable Execution-Start Claim (per item inside `run()`):**
   - Lock order: `_lock_input_fence(db, user_id)` -> `PlanningPlan FOR UPDATE` -> `PlanningExecutionBatch FOR UPDATE` -> `PlanningExecutionItem FOR UPDATE`.
   - Revalidates `PlanningPlan.status == 'APPROVED'`, `expires_at`, `source_state_hash == batch.source_state_hash`, `batch.status IN ('AUTHORIZED', 'RUNNING')` (rejecting `CANCELLING` and all terminal batches including `PARTIAL_SUCCESS` with `409`), fenced chunk-lease ownership (`active_chunk_token`, `chunk_owner_id`, `chunk_lease_acquired_at`, `chunk_lease_expires_at` — acquiring on chunk start only if `NULL` or renewing only if `active_chunk_token == expected_token AND chunk_owner_id == runner_id AND chunk_lease_expires_at > now()`, returning `409 Conflict` to concurrent/stale runners), upstream item completion, and `ApprovalRequest` validity (`A2`).
   - Atomically transitions `PlanningExecutionItem.execution_status` from `READY` to **`CLAIMED`** (and `batch.status` to `'RUNNING'` if `'AUTHORIZED'`) and commits Tx3 **before** invoking any tool! Because the fence lock is held through the `CLAIMED` commit, no concurrent source mutation can slip between freshness validation and the durable execution claim.
   - **Mid-Batch Staleness:** If the planning source changed after item 1 finished (`VERIFIED`) but before item 2's Tx3 claim, Tx3 detects `source_state_hash != batch.source_state_hash`, cancels unstarted remaining items (`CANCELLED`), revokes pending `ApprovalRequest`s, marks the batch `SUPERSEDED_BLOCKED` (or `PARTIAL_SUCCESS` with remaining items `CANCELLED` if item 1 already `VERIFIED`), and **never** executes item 2 from a stale plan.
4. **Tx4 (`Tx4a_start` + `Tx4b_finish` via isolated `session_factory()`):**
   - **Before `Tx4a_start` commits:** `item` is `(execution_status='CLAIMED', execution_outcome='NOT_STARTED', verification_outcome='NOT_RUN', retry_eligible=false, resolution_outcome=NULL, resolved_at=NULL)` with `0` `ExecutionRecord`s.
   - **`Tx4a_start` (Lease-Fenced Dispatch Boundary):** Opens a **dedicated short-lived session** (`session_factory()`, never committing the caller's request-scoped `db`), acquires locks in global order (`planning_input_fences FOR UPDATE` -> `planning_plans FOR UPDATE` -> `planning_execution_batches FOR UPDATE` -> `planning_execution_items FOR UPDATE` -> `workflows FOR UPDATE`), and revalidates: (a) plan `APPROVED`, `now < expires_at`, `source_state_hash == batch.source_state_hash`; (b) `batch.status == 'RUNNING'`, `active_chunk_token == expected_token`, `chunk_owner_id == runner_id`, `chunk_lease_expires_at > now()`; (c) `item.execution_status == 'CLAIMED'`, consistent item/workflow identities, and `0` conflicting `ExecutionRecord`s. If any check fails, `Tx4a_start` aborts without creating an `ExecutionRecord` or invoking `tool_fn(args)`. If all pass, it atomically transitions `CLAIMED -> RUNNING / DISPATCHED`, inserts `ExecutionRecord(status='started')`, commits, and closes `tx_start`.
   - **Crash Recovery:** If `Tx4a_start` fails or crashes before commit (zero `ExecutionRecord`s), `item` stays `CLAIMED`/`NOT_STARTED`, `tool_fn(args)` is never invoked, and recovery transitions `CLAIMED -> FAILED / NOT_EXECUTED / retry_eligible = true` directly (never `CLAIMED -> OUTCOME_UNCERTAIN`). If the process crashes after `Tx4a_start` commits (before `tool_fn`, during `tool_fn`, or after `tool_fn` before `Tx4b_finish` commits — indistinguishable at the DB boundary without external evidence), `item` remains `RUNNING`/`DISPATCHED` (`retry_eligible=false`) and recovery marks `execution_status = 'OUTCOME_UNCERTAIN'`, `execution_outcome = 'UNCERTAIN'` (`retry_eligible=false`).
   - **`Tx4b_finish` (Lease-Expiry Fenced Completion):** Locks `batch FOR UPDATE -> item FOR UPDATE -> workflow FOR UPDATE`. Ordinary `RUNNING -> VERIFIED` or `RUNNING -> FAILED` completion requires **all** of: `batch.status == 'RUNNING'`, `active_chunk_token == expected_token`, `chunk_owner_id == runner_id`, `chunk_lease_expires_at > now()`, `item.execution_status == 'RUNNING'`, and matching `item.workflow_id` / `workflow.id`. Matching token and owner identity **never** override lease expiry. If any predicate fails (including `chunk_lease_expires_at <= now()`), `Tx4b_finish` **must not** use the ordinary completion path: it exits without overwriting item state, allowing `Tx_lease_recover` to establish `OUTCOME_UNCERTAIN`, and exits its chunk loop. Any later acceptance of a late result as `CONFIRMED_EXECUTED` runs in a single atomic resolution transaction (`Tx_resolve_late_executed`) that persists `ExecutionRecord` completion fields, `VerificationRecord` (where applicable), the append-only `planning_execution_resolutions` entry, and the materialized `planning_execution_items` state together (or preserves `OUTCOME_UNCERTAIN / STILL_UNKNOWN` with `retry_eligible = false` if evidence is insufficient). Outer `db.expire_all()` refreshes the view.
5. **Tx5 — Evidence Reconciliation:** Idempotently attaches `VerificationRecord` evidence via `submit_milestone_evidence()`.
6. **Retry (New Batch + Linked Attempt):** Retrying a `FAILED` item (`resolution_outcome` is `NULL` or `CONFIRMED_NOT_EXECUTED`) creates a **new** `PlanningExecutionBatch` (`retry_of_batch_id`) and **new** `PlanningExecutionItem` (`retried_from_item_id`, `attempt_number + 1`) bound to the **same** `PlanningPlan` (never rebasing onto a changed plan, never mutating historical batch counters, and requiring fresh policy + `A2` approval).

---

## 3. Dependency Semantics (Task Execution vs. Milestone Completion)

- **Task Execution Dependencies (Batch Topological Order):** `PlanningExecutionItem`s are ordered by `GoalMilestoneDependency` prerequisite order and `PlanningPlanItem.rank_position` (validated acyclic via Kahn's algorithm). Before claiming item `i`, all upstream items in the batch must be `VERIFIED` or `RECONCILED`. If an upstream item is `FAILED`, `CANCELLED`, or `OUTCOME_UNCERTAIN`, dependent downstream items are marked `BLOCKED` and not started.
- **Milestone Completion Dependencies (Phase 6B Rules):** Kept strictly separate. Passing a task workflow does **not** satisfy `GoalMilestone` completion; `update_milestone_status()` remains the sole deterministic gate enforcing `validate_dependency_dag()` and milestone success criteria.

---

## 4. Closed Product & Operational Decisions (Phase 6D.3 Scope)

1. **Task Completion Policy (No Auto-Completion):** Tool execution return, workflow verification, milestone evidence reconciliation (`submit_milestone_evidence()` -> `ready_for_review`), and `Task` completion remain strictly separate operations. `execute_approved_workflow()` and `reconcile` **never** automatically transition `Task.status` to `'completed'` or `GoalMilestone.status` to `'completed'` on tool return.
2. **Bounded Chunked Execution (No Background Workers):** `POST /api/v1/planning/executions/{batch_id}/run` executes synchronously in bounded chunks governed by a deterministic `max_items` cap (request parameter `1..10`, default `5`) and a bounded per-chunk execution duration budget.
   - **Per-Item Commit & Lock Discipline:** Each eligible item commits between phases (`Tx3` claim -> `Tx4a_start` dispatch -> `tool_fn(args)` with **zero DB transactions or row locks held** -> `Tx4b_finish` outcome). Single-runner chunk ownership is enforced via the 4-column fenced lease (`active_chunk_token`, `chunk_owner_id`, `chunk_lease_acquired_at`, `chunk_lease_expires_at`) acquired/renewed under `Batch FOR UPDATE` in `Tx3` and cleared in `Tx_chunk_end` (or reconciled on expiry via `Tx_lease_recover`).
   - **Resumption & Crash-Safe Lease Recovery:** If `READY` items remain when `max_items` or the chunk duration budget is reached, `Tx_chunk_end` clears all 4 lease columns while keeping `batch.status = 'RUNNING'` (returning `processed_in_chunk`, `remaining_ready_items`, `has_more_items = true`, and `next_ready_item_id`). Terminal batches (including `PARTIAL_SUCCESS`) never resume and always have `active_chunk_token IS NULL`. If a runner crashes mid-chunk, `Tx_lease_recover` acquires `Batch FOR UPDATE -> Items FOR UPDATE -> Workflow FOR SHARE`, reconciles `CLAIMED` (`0` `ExecutionRecord`s -> `FAILED/NOT_EXECUTED`) and `RUNNING` (`OUTCOME_UNCERTAIN`), clears the expired lease only after reconciliation, and finalizes `batch.status` if no `READY`/active/uncertain work remains. Phase 6D.3 does **not** introduce or claim background workers or async queues.
   - **Inter-Chunk & In-Flight Cancellation:** `POST /api/v1/planning/executions/{batch_id}/cancel` acquires `PlanningExecutionBatch FOR UPDATE` -> `PlanningExecutionItem FOR UPDATE` -> `ApprovalRequest FOR UPDATE`, cancels unstarted items, revokes unconsumed approvals, preserves `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN`/`VERIFIED`/`RECONCILED` items, and transitions `RUNNING -> CANCELLING` (or `PARTIAL_SUCCESS`/`FAILED`/`CANCELLED` if zero active/uncertain items remain). Any subsequent `run()` chunk sees `CANCELLING`/terminal status under `Batch FOR UPDATE` and rejects (`409`); an in-flight chunk finishes its current item's `Tx4b_finish` without losing its outcome and then exits cleanly at the next `Tx3` / `Tx_chunk_end`.
3. **Tool Scope (`REGISTERED_MOCK_TOOLS` Only):** Phase 6D.3 is strictly limited to the existing `REGISTERED_MOCK_TOOLS` (`research.mock_search`, `workspace.mock_list`, `task.mock_create_or_update`, `artifact.mock_create`). External HTTP, shell, filesystem-outside-sandbox, browser, email, and payment tools remain out of scope until Phase 6E/7.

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
   - Revalidates `PlanningPlan.status == 'APPROVED'`, `expires_at`, `source_state_hash == batch.source_state_hash`, upstream item completion, and `ApprovalRequest` validity (`A2`).
   - Atomically transitions `PlanningExecutionItem.execution_status` from `READY` to **`CLAIMED`** and commits Tx3 **before** invoking any tool! Because the fence lock is held through the `CLAIMED` commit, no concurrent source mutation can slip between freshness validation and the durable execution claim.
   - **Mid-Batch Staleness:** If the planning source changed after item 1 finished (`VERIFIED`) but before item 2's Tx3 claim, Tx3 detects `source_state_hash != batch.source_state_hash`, cancels unstarted remaining items (`CANCELLED`), revokes pending `ApprovalRequest`s, marks the batch `SUPERSEDED_BLOCKED` (or `PARTIAL_SUCCESS` with remaining items `CANCELLED` if item 1 already `VERIFIED`), and **never** executes item 2 from a stale plan.
4. **Tx4 — Execution & Verification:** Invokes `execute_approved_workflow()`, transitioning `CLAIMED -> RUNNING -> VERIFIED | FAILED | OUTCOME_UNCERTAIN`.
5. **Tx5 — Evidence Reconciliation:** Idempotently attaches `VerificationRecord` evidence via `submit_milestone_evidence()`.
6. **Retry (New Batch + Linked Attempt):** Retrying a `FAILED` item (`resolution_outcome` is `NULL` or `CONFIRMED_NOT_EXECUTED`) creates a **new** `PlanningExecutionBatch` (`retry_of_batch_id`) and **new** `PlanningExecutionItem` (`retried_from_item_id`, `attempt_number + 1`) bound to the **same** `PlanningPlan` (never rebasing onto a changed plan, never mutating historical batch counters, and requiring fresh policy + `A2` approval).

---

## 3. Dependency Semantics (Task Execution vs. Milestone Completion)

- **Task Execution Dependencies (Batch Topological Order):** `PlanningExecutionItem`s are ordered by `GoalMilestoneDependency` prerequisite order and `PlanningPlanItem.rank_position` (validated acyclic via Kahn's algorithm). Before claiming item `i`, all upstream items in the batch must be `VERIFIED` or `RECONCILED`. If an upstream item is `FAILED`, `CANCELLED`, or `OUTCOME_UNCERTAIN`, dependent downstream items are marked `BLOCKED` and not started.
- **Milestone Completion Dependencies (Phase 6B Rules):** Kept strictly separate. Passing a task workflow does **not** satisfy `GoalMilestone` completion; `update_milestone_status()` remains the sole deterministic gate enforcing `validate_dependency_dag()` and milestone success criteria.

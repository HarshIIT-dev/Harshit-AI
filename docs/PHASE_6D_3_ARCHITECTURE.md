# PAIOS — Phase 6D.3: Integration Architecture

**Status:** Design Only

---

## 1. Verified Existing Interfaces Reused by Phase 6D.3

| Layer | File & Verified Symbols | Constraint / Guarantee Reused |
| --- | --- | --- |
| **Planning Lifecycle** | `backend/app/services/planning_service.py`: `_lock_input_fence()`, `refresh_planning_proposal_freshness()`, `PlanningPlan`, `PlanningPlanItem` | `APPROVED` plans are immutable (trigger `trg_planning_plans_immutable`), unique per scope (`uq_planning_plans_one_approved_per_scope`), and serialized against source edits via `planning_input_fences`. |
| **Planning Context** | `backend/app/services/planning_context.py`: `build_planning_context()` | Deterministic `source_state_hash` over live `Task`, `Goal`, `GoalMilestone`, `GoalMilestoneDependency`, `Project`, and `PlanningCapacitySettings`. |
| **Goal Intelligence** | `backend/app/services/goal_intelligence.py`: `submit_milestone_evidence()`, `update_milestone_status()`; `goal_progress.py`: `compute_goal_progress()`, `compute_goal_health()` | Milestones require `evidence_status` + dependency completion; `lock_goal_for_mutation()` + `advance_goal_version()` protect concurrent goal updates. |
| **Workflow State Machine** | `backend/app/orchestration/state_machine.py`: `WorkflowState`, `ALLOWED_TRANSITIONS`, `TERMINAL_STATES`, `transition_workflow()` | Optimistic `state_version` CAS + immutable `WorkflowEvent` log. |
| **Policy & Validation** | `backend/app/orchestration/plan_validator.py`: `TOOL_MANIFESTS`, `REGISTERED_MOCK_TOOLS`, `validate_proposed_plan()`; `policy.py`: `evaluate_step_policy()`, `compute_step_payload_hash()`, `validate_approval_for_step()` | Deterministic `ALLOW` (`A0`/`A1`), `REQUIRE_APPROVAL` (`A2`), `DENY` (`A3` / manifest mismatch). |
| **Approval Ledger** | `backend/app/orchestration/approvals.py`: `ApprovalStatus`, `resolve_approval()`, `revoke_approval()`, `verify_and_consume_approval()` | Atomic `UPDATE ... WHERE status = ...` single-use consumption (`APPROVED -> CONSUMED`), expiry check, and `payload_hash` verification. |
| **Executor & Engine** | `backend/app/orchestration/executor.py`: `execute_plan_step()`; `engine.py`: `execute_approved_workflow()` | Timeout-bounded execution, `ExecutionRecord` (`UNIQUE(idempotency_key)`, `UNIQUE(plan_step_id, attempt_number)`), and independent `verifier` -> `VerificationRecord`. |
| **Audit & Auth** | `backend/app/services/audit.py`: `record_audit_event()`; `core/security.py`: `get_current_user()`, CSRF | Owner-scoped isolation and transactional audit trail. |

---

## 2. End-to-End Integration Lifecycle

```mermaid
flowchart LR
    P["PlanningPlan (APPROVED)"] -->|"1. Prepare Batch (lock fence + freshness check)"| B["PlanningExecutionBatch (PREPARED)"]
    B -->|"2. Map eligible items -> Workflow + Plan + PlanStep"| W["Workflow (PLANNING / WAITING_APPROVAL / READY)"]
    W -->|"3. Explicit Human Approval (ApprovalRequest)"| A["ApprovalRequest (APPROVED)"]
    A -->|"4. Pre-exec revalidation (plan still APPROVED & fresh) + Execute"| E["Workflow (RUNNING -> VERIFYING -> SUCCEEDED)"]
    E -->|"5. Verified ExecutionRecord + VerificationRecord"| R["Reconcile Task & submit_milestone_evidence()"]
```

### Step-by-Step Flow
1. **Plan Selection & Eligibility Gate:** User selects an `APPROVED` `PlanningPlan` (or specific `PlanningPlanItem`s in `must_do`/`should_do`/`optional` buckets). Backend acquires `_lock_input_fence()`, locks `PlanningPlan`, confirms `status == 'APPROVED'`, `now < expires_at`, and `build_planning_context().source_state_hash == plan.source_state_hash`.
2. **Item Filtering & Dependency Mapping:**
   - Items in `blocked` or `deferred` buckets, or tasks missing `estimated_effort_hours` or whose `Task.status` is already `completed`/`cancelled`, are marked `BLOCKED` or `SKIPPED` in `planning_execution_items` with explicit `blocker_reasons`.
   - Phase 6B `GoalMilestoneDependency` edges and task dependencies are translated into topological execution order across `PlanningExecutionItem`s (and `depends_on` inside each `Workflow`'s `PlanStep`s).
3. **Workflow Instantiation (`1:1` per eligible `PlanningExecutionItem`):**
   - Creates a `Workflow` (`goal_id` bound to item's `goal_id`), `Plan`, and `PlanStep`(s) validated by `validate_proposed_plan()`, plus policy evaluation via `evaluate_step_policy()`.
   - Even for `A0`/`A1` steps, if the user requests an execution approval gate (or for any `A2` step), an `ApprovalRequest` is created in `PENDING` with `action_payload_json` binding the `PlanningPlan` snapshot.
4. **Execution Authorization:** User resolves `ApprovalRequest` via `resolve_approval()` (`POST /api/v1/workflows/{id}/approvals/{approval_id}/resolve` or batch approval endpoint).
5. **Pre-Execution Revalidation & Execution:** When user triggers execution (`POST /api/v1/planning/executions/{batch_id}/run` or `/workflows/{id}/execute`), backend re-acquires `_lock_input_fence()`, verifies `PlanningPlan.status == 'APPROVED'` and `source_state_hash` is unchanged, consumes `ApprovalRequest` (`APPROVED -> CONSUMED`), and invokes `execute_approved_workflow()`.
6. **Verification & Evidence Reconciliation:** Only after `WorkflowState.SUCCEEDED` and all `VerificationRecord.status == 'passed'`, the reconciliation service:
   - Updates `PlanningExecutionItem.execution_status = 'RECONCILED'`.
   - Optionally transitions linked `Task.status` if configured by the step's verified outcome.
   - Calls `submit_milestone_evidence()` with structured references (`workflow_id`, `execution_record_id`, `verification_record_id`), setting `GoalMilestone.evidence_status = 'ready_for_review'` (never bypassing milestone completion criteria).

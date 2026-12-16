# PAIOS — Phase 6D.3: Integration State Machine & Progress Semantics

**Status:** Design Only

---

## 1. Six Distinct State Planes (Never Conflated)

| Plane | Model / Column | States |
| --- | --- | --- |
| 1. Planning Proposal | `PlanningPlan.status` | `DRAFT`, `READY_FOR_REVIEW`, `APPROVED`, `REJECTED`, `SUPERSEDED`, `EXPIRED`, `STALE` |
| 2. Execution Batch | `PlanningExecutionBatch.status` | `PREPARED`, `AWAITING_AUTHORIZATION`, `AUTHORIZED`, `RUNNING`, `PARTIAL_SUCCESS`, `SUCCEEDED`, `FAILED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` |
| 3. Execution Item | `PlanningExecutionItem.execution_status` | `PENDING_ELIGIBILITY`, `BLOCKED`, `SKIPPED`, `WORKFLOW_CREATED`, `AWAITING_APPROVAL`, `READY`, `RUNNING`, `VERIFIED`, `FAILED`, `CANCELLED`, `RECONCILED` |
| 4. Execution Approval | `ApprovalRequest.status` | `PENDING`, `APPROVED`, `REJECTED`, `EXPIRED`, `REVOKED`, `CONSUMED` |
| 5. Workflow Execution | `Workflow.state` | `CREATED`, `VALIDATING`, `PLANNING`, `WAITING_APPROVAL`, `READY`, `RUNNING`, `VERIFYING`, `SUCCEEDED`, `FAILED`, `CANCELLED`, `EXPIRED`, `BLOCKED` |
| 6. Task / Milestone / Goal | `Task.status`, `GoalMilestone.status`, `GoalMilestone.evidence_status`, `Goal.progress` | Governed by Phase 1 & Phase 6B deterministic rules |

---

## 2. Execution Batch & Item State Machine

```mermaid
stateDiagram-v2
    [*] --> PREPARED
    PREPARED --> AWAITING_AUTHORIZATION: request_authorization()
    PREPARED --> CANCELLED: cancel()
    PREPARED --> SUPERSEDED_BLOCKED: plan SUPERSEDED or STALE
    PREPARED --> EXPIRED: plan expired

    AWAITING_AUTHORIZATION --> AUTHORIZED: all required approvals APPROVED
    AWAITING_AUTHORIZATION --> CANCELLED: approval REJECTED or cancel()
    AWAITING_AUTHORIZATION --> SUPERSEDED_BLOCKED: plan SUPERSEDED or STALE
    AWAITING_AUTHORIZATION --> EXPIRED: approval or plan expired

    AUTHORIZED --> RUNNING: run() after pre-exec revalidation
    AUTHORIZED --> SUPERSEDED_BLOCKED: plan SUPERSEDED or STALE before run
    AUTHORIZED --> EXPIRED: approval or plan expired

    RUNNING --> SUCCEEDED: all eligible items VERIFIED
    RUNNING --> PARTIAL_SUCCESS: >=1 VERIFIED and >=1 FAILED/BLOCKED
    RUNNING --> FAILED: all eligible items FAILED/BLOCKED
    RUNNING --> CANCELLED: cancel() remaining items
```

**Terminal Batch States:** `SUCCEEDED`, `FAILED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED`.  
*(Note: `PARTIAL_SUCCESS` allows retrying failed items into a new attempt/batch or reconciling already-`VERIFIED` items.)*

---

## 3. Evidence-Based Goal & Milestone Progress Rules (Phase 6B Preservation)

1. **Scheduled != Complete:** A `PlanningPlanItem` in `APPROVED` status never changes `Task.status`, `GoalMilestone.status`, or `Goal.progress`.
2. **Executed != Verified:** `ExecutionRecord.status == 'succeeded'` is insufficient until `Workflow.state == 'SUCCEEDED'` and `VerificationRecord.status == 'passed'`.
3. **Verified != Goal Complete:**
   - Reconciliation calls `submit_milestone_evidence()` (`goal_intelligence.py`) with `summary` and `reference = "workflow:<id>;verification:<id>"`, setting `GoalMilestone.evidence_status = 'ready_for_review'`.
   - `GoalMilestone.status` transitions to `'completed'` **only** via `update_milestone_status()`, which enforces `validate_dependency_dag()` prerequisites and Phase 6B evidence/criteria rules.
   - `Goal.progress` and `Goal.health` remain computed strictly by `compute_goal_progress()` / `compute_goal_health()` (`goal_progress.py`).

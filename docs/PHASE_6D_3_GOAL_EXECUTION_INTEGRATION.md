# PAIOS — Phase 6D.3: Goal Execution Integration (Design Overview)

**Status:** Design Only (Remediated — Awaiting Explicit Human Approval)  
**Target Prerequisite:** Phase 6D.2 accepted (including 6D.2.1, 6D.2.2, 6D.2.3; migration head `0016_phase6d2_2_id_immutability`)  
**Strict Boundary:** Design documentation only — zero code, migration, model, API, or frontend changes in this phase.
*(See [PHASE_6D_3_DESIGN_REMEDIATION_REPORT.md](file:///d:/Harshit%20AI/docs/PHASE_6D_3_DESIGN_REMEDIATION_REPORT.md) for the independent architecture review remediation summary.)*

---

## 1. Mission & Core Architectural Principle

Phase 6D.3 bridges PAIOS's deterministic planning engine (`PlanningPlan` / `PlanningPlanItem`) and its existing Phase 2/3A controlled workflow execution infrastructure (`Workflow`, `Plan`, `PlanStep`, `ApprovalRequest`, `ExecutionRecord`, `VerificationRecord`).

PAIOS enforces strict separation across **five independent planes**:

1. **Planning Approval (`PlanningPlan.status = APPROVED`):** Approves a time-windowed schedule snapshot (`execution_authorized = False`). Never executes tasks, invokes tools, or mutates goal progress.
2. **Execution Preparation (`PlanningExecutionBatch` / `PlanningExecutionItem`):** Explicitly translates eligible scheduled items from an `APPROVED`, fresh plan into owner-scoped execution items and `Workflow` instances.
3. **Execution Authorization (`ApprovalRequest`):** Requires explicit human approval bound to `(user_id, planning_plan_id, source_state_hash, workflow_id, plan_id, plan_step_id, payload_hash)`.
4. **Workflow Execution & Verification (`WorkflowState` -> `RUNNING` -> `VERIFYING` -> `SUCCEEDED`):** Reuses the existing Phase 2/3A state machine (`state_machine.py`), policy engine (`policy.py`), executor (`executor.py`), and independent `verifier` agent (`engine.py`).
5. **Goal & Milestone Progress Reconciliation (`GoalMilestone`, `Goal`):** Attaches verified execution evidence (`submit_milestone_evidence()`) only after `WorkflowState.SUCCEEDED` and `VerificationRecord.status == "passed"`. Never auto-completes milestones or goals without Phase 6B criteria and confirmation.

---

## 2. Roadmap Resolution (Phase 6D.3 vs. Phase 6E)

Inspection of [PHASE_6_ROADMAP.md](file:///d:/Harshit%20AI/docs/PHASE_6_ROADMAP.md), [PHASE_6D_IMPLEMENTATION_PLAN.md](file:///d:/Harshit%20AI/docs/PHASE_6D_IMPLEMENTATION_PLAN.md), and [IMPLEMENTATION_ROADMAP.md](file:///d:/Harshit%20AI/docs/IMPLEMENTATION_ROADMAP.md) establishes:
- `PHASE_6_ROADMAP.md` tracks `6A` (Personal Context), `6B` (Goal Intelligence), `6C` (Domain Intelligence), and `6D` (Intelligent Planning & Prioritization). No `PHASE_6E_*` specification exists yet.
- `PHASE_6D_IMPLEMENTATION_PLAN.md` originally placed `PlanningPage.tsx` in `6D.3`, but `PlanningPage.tsx` was delivered and verified in `6D.2`.
- **Decision:** Define **Phase 6D.3 — Goal Execution Integration** as a **distinct integration stage** that connects `PlanningPlan` to the existing Phase 2/3A workflow engine using registered tools, while reserving **Phase 6E** (and `IMPLEMENTATION_ROADMAP.md` Phase 6/7) for expanded controlled execution capabilities (e.g., local worker execution, non-mock tool adapters, and multi-channel integrations). This avoids conflating the planning-to-workflow bridge with new tool/worker runtimes.

---

## 3. Architecture Review Questions (Critical Assessment)

1. **Can we reuse the existing Phase 2/3A workflow engine without creating a second execution system?**  
   **Yes, with targeted extensions.** `Workflow`, `Plan`, `PlanStep`, `ApprovalRequest`, `ExecutionRecord`, `VerificationRecord`, `transition_workflow()`, `evaluate_step_policy()`, `verify_and_consume_approval()`, and `execute_plan_step()` already provide deterministic state transitions, `FOR UPDATE`/optimistic concurrency, payload-hashed approvals, and independent verification. **Gap:** `execute_approved_workflow()` currently runs all steps synchronously in one call and lacks `PlanningPlan` staleness/supersession rechecks and post-verification `Task`/`GoalMilestone` reconciliation hooks. Phase 6D.3 adds a thin preparation/reconciliation coordinator over the existing engine rather than a second engine.
2. **How do we prevent a planning approval from being interpreted as execution authorization?**  
   `PlanningPlan.status = 'APPROVED'` records `execution_authorized: False` and has **no** foreign key or state transition into `ExecutionRecord`. Execution requires creating a `PlanningExecutionBatch` and, for any policy-gated (`A2` or batch-level) action, resolving an `ApprovalRequest` (`PENDING -> APPROVED -> CONSUMED`) via `resolve_approval()` + `verify_and_consume_approval()`.
3. **How do we prevent duplicate execution of the same plan item?**  
   `planning_execution_items` enforces a PostgreSQL partial unique index `uq_planning_exec_items_active_plan_item` on `(planning_plan_item_id) WHERE execution_status NOT IN ('CANCELLED', 'FAILED')`, plus `uq_planning_exec_batches_user_idem` on `(user_id, idempotency_key)` and `ExecutionRecord.idempotency_key` (`UNIQUE`).
4. **How do we bind execution approval to an exact plan and workflow snapshot?**  
   `compute_step_payload_hash()` (extended or wrapped with an `execution_binding` object in `action_payload_json`) includes `planning_plan_id`, `planning_plan_version`, `source_state_hash`, `planning_plan_item_id`, `task_id`, `workflow_id`, `plan_id`, `plan_step_id`, `tool_name`, `required_capability`, and `tool_args`. Any change to the plan, source hash, or step payload invalidates `payload_hash` and fails `validate_approval_for_step()`.
5. **How do we handle plan supersession after execution preparation?**  
   Before creating approvals or transitioning a `Workflow` to `RUNNING`, the coordinator acquires `_lock_input_fence()` and checks `PlanningPlan.status == 'APPROVED'` and `source_state_hash`. If the plan was `SUPERSEDED`, unstarted `PlanningExecutionBatch` / `PlanningExecutionItem` / `Workflow` records are transitioned to `SUPERSEDED_BLOCKED` / `CANCELLED` and pending `ApprovalRequest`s are `REVOKED`. Already-running or completed workflows finish or fail safely without retroactively mutating historical snapshots.
6. **How do we recover safely from partial execution?**  
   Each `PlanningPlanItem` maps to its own `Workflow` (`1:1` per active attempt). If item 1 succeeds and item 2 fails, item 1's `Workflow`, `ExecutionRecord`, `VerificationRecord`, and reconciled evidence remain durably committed; the batch enters `PARTIAL_SUCCESS` and item 2 can be explicitly retried (creating a new `Workflow` attempt after freshness revalidation) without re-executing item 1.
7. **How do we prevent unverified execution from advancing goal progress?**  
   Reconciliation reads only `VerificationRecord` rows with `status == 'passed'` and `Workflow.state == 'SUCCEEDED'`. Unverified, `FAILED`, `BLOCKED`, or `TIMED_OUT` steps cannot trigger `submit_milestone_evidence()` or `Task` completion. Even after verification passes, `GoalMilestone.evidence_status` becomes `'ready_for_review'` (Phase 6B rule), and `Goal.progress` only advances when milestone completion criteria are satisfied.
8. **Which operations require human approval?**  
   (a) Approving a `PlanningPlan` schedule (6D.2). (b) Authorizing execution of any `A2` (`external.draft`) step or batch execution authorization (`POL-A2-APPROVAL` / `POL-EXEC-GATE`). (c) Completing a `GoalMilestone` that requires user review/confirmation (`update_milestone_status()`). `A3` (`restricted.high_impact`) remains unconditionally `DENY`.
9. **Which operations can be safely automated under existing permissions?**  
   Read-only `A0` (`research.read`, `workspace.read`) and reversible internal `A1` (`task.write_internal`, `artifact.write_internal`) steps inside an explicitly prepared and user-initiated execution batch, subject to `evaluate_step_policy()`, `TOOL_MANIFESTS`, and `execute_approved_workflow()`. (Even for `A0`/`A1`, Phase 6D.3 requires explicit user initiation of the execution batch—never background auto-execution on plan approval.)
10. **What are the remaining architectural gaps before implementation?**  
    - No `PlanningPlan` <-> `Workflow` bridge tables (`planning_execution_batches`, `planning_execution_items`) exist yet.
    - `ApprovalRequest.action_payload_json` does not yet carry `planning_plan_id` / `source_state_hash` binding.
    - `execute_approved_workflow()` (`engine.py`) does not yet check `PlanningPlan.status` / `source_state_hash` or support batch-level execution orchestration.
    - No automated post-verification reconciliation service maps `VerificationRecord` -> `submit_milestone_evidence()`.
    - Only mock tools exist in `REGISTERED_MOCK_TOOLS` (`plan_validator.py`); real external/local tools remain deferred to Phase 6E/7.

---

## 4. Document Index

1. [PHASE_6D_3_GOAL_EXECUTION_INTEGRATION.md](file:///d:/Harshit%20AI/docs/PHASE_6D_3_GOAL_EXECUTION_INTEGRATION.md) — Overview, roadmap resolution, and architecture review Q&A.
2. [PHASE_6D_3_ARCHITECTURE.md](file:///d:/Harshit%20AI/docs/PHASE_6D_3_ARCHITECTURE.md) — Verified existing interfaces, component interactions, and integration lifecycle.
3. [PHASE_6D_3_DATA_MODEL.md](file:///d:/Harshit%20AI/docs/PHASE_6D_3_DATA_MODEL.md) — Proposed `planning_execution_batches` & `planning_execution_items` schema, constraints, and Mermaid ER diagram.
4. [PHASE_6D_3_API_DESIGN.md](file:///d:/Harshit%20AI/docs/PHASE_6D_3_API_DESIGN.md) — REST API contracts, idempotency, error semantics, and `PlanningPage.tsx` UI integration.
5. [PHASE_6D_3_STATE_MACHINE.md](file:///d:/Harshit%20AI/docs/PHASE_6D_3_STATE_MACHINE.md) — Multi-plane state machines, transitions, and evidence-based goal progress rules.
6. [PHASE_6D_3_SECURITY_AND_FAILURE_ANALYSIS.md](file:///d:/Harshit%20AI/docs/PHASE_6D_3_SECURITY_AND_FAILURE_ANALYSIS.md) — Security model, threat mitigations, and 14 failure/recovery scenarios.
7. [PHASE_6D_3_TEST_STRATEGY.md](file:///d:/Harshit%20AI/docs/PHASE_6D_3_TEST_STRATEGY.md) — Comprehensive test plan and measurable acceptance criteria.

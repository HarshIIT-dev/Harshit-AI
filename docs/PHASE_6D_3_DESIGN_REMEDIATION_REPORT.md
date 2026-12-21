# PAIOS — Phase 6D.3 Design Remediation Report

**Status:** Design Only (Remediated — Awaiting Explicit Human Review & Approval)  
**Scope:** Remediation of all findings from the independent architecture review of Phase 6D.3 Goal Execution Integration. Zero code, models, migrations, APIs, frontend components, or tests were created or modified.

---

## 1. Review Findings Resolution Summary

| # | Independent Review Finding | Status | Exact Documents & Sections Updated | Technical Reasoning |
| --- | --- | --- | --- | --- |
| 1 | `planning_execution_items` did not enforce that `planning_plan_item_id` belongs to `batch.planning_plan_id` | **Resolved** | `PHASE_6D_3_DATA_MODEL.md` §2.0–2.2, §3 | Added `planning_plan_id` to `planning_execution_items`, `uq_planning_items_id_plan_user` on `planning_plan_items`, `uq_planning_exec_batches_id_plan_user` on `planning_execution_batches`, and dual 3-column FKs `(batch_id, planning_plan_id, user_id)` and `(planning_plan_item_id, planning_plan_id, user_id)`. |
| 2 | Composite `ON DELETE SET NULL` on `(task_id, user_id)` / `(goal_id, user_id)` / `(milestone_id, user_id)` would attempt to null `user_id NOT NULL` | **Resolved** | `PHASE_6D_3_DATA_MODEL.md` §2.2, §3, §4 | Switched to PostgreSQL 15+/16 column-specific `ON DELETE SET NULL (task_id)`, `ON DELETE SET NULL (goal_id)`, `ON DELETE SET NULL (milestone_id)` (matching `0011_phase6d_planning.py` / `ADR-015`). |
| 3 | Task/goal/milestone consistency between `planning_execution_items` and `planning_plan_items` | **Resolved (with documented split)** | `PHASE_6D_3_DATA_MODEL.md` §2.2, §3 | DB-enforced `(milestone_id, goal_id, user_id) -> goal_milestones(id, goal_id, user_id)` (`MATCH SIMPLE` + `CHECK (milestone_id IS NULL OR goal_id IS NOT NULL)`); initial `(task_id, goal_id, milestone_id)` equality with `PlanningPlanItem` is service-enforced because nullable operational FKs can later be `SET NULL` independently. |
| 4 | Execution outcome uncertainty & crash/timeout recovery missing (`OUTCOME_UNCERTAIN`, `CLAIMED`, `ExecutionRecord` limits) | **Resolved** | `PHASE_6D_3_STATE_MACHINE.md` §3; `PHASE_6D_3_SECURITY_AND_FAILURE_ANALYSIS.md` §1–2; `PHASE_6D_3_API_DESIGN.md` §1 | Added `CLAIMED` (durable pre-tool claim) and `OUTCOME_UNCERTAIN` (crash/timeout/interrupted commit/verification), excluded `OUTCOME_UNCERTAIN` from partial-index retryability so it never auto-replays, and explicitly bounded `ExecutionRecord` as per-attempt DB at-most-once. |
| 5 | Batch authorization semantics unclear (`A0`/`A1` vs `A2` vs mixed vs `A3`/mismatch) | **Resolved** | `PHASE_6D_3_ARCHITECTURE.md` §2; `PHASE_6D_3_STATE_MACHINE.md` §2; `PHASE_6D_3_API_DESIGN.md` §1; `PHASE_6D_3_SECURITY_AND_FAILURE_ANALYSIS.md` §1 | Defined zero-approval `PREPARED -> AUTHORIZED` for `A0`/`A1`-only batches (still requiring explicit `run()`), `ApprovalRequest` binding for `A2` steps (`user_id`, `workflow_id`, `plan_id`, `plan_step_id`, `attempt_number`, `planning_plan_id`, `planning_plan_version`, `source_state_hash`, `planning_plan_item_id`, `task_id`), and `DENY` (`BLOCKED`) for `A3`/unknown/mismatch. |
| 6 | `_lock_input_fence()` transaction & lock lifetime + mid-batch staleness race | **Resolved** | `PHASE_6D_3_ARCHITECTURE.md` §2; `PHASE_6D_3_SECURITY_AND_FAILURE_ANALYSIS.md` §1–2 | Specified `Tx1` (prepare), `Tx2` (resolve), and per-item `Tx3` (`_lock_input_fence` -> `PlanningPlan` -> `Batch` -> `Item` `FOR UPDATE` -> commit `CLAIMED` before tool execution). Mid-batch staleness halts remaining items immediately. |
| 7 | `PARTIAL_SUCCESS` terminal-state contradiction & unsafe cancellation of in-flight items | **Resolved** | `PHASE_6D_3_STATE_MACHINE.md` §2–3; `PHASE_6D_3_SECURITY_AND_FAILURE_ANALYSIS.md` §2 | Defined `PARTIAL_SUCCESS` as **terminal** for its batch (resumption/retry requires a new linked batch); restricted `cancel()` strictly to pre-claim states (`PENDING_ELIGIBILITY`, `BLOCKED`, `WORKFLOW_CREATED`, `AWAITING_APPROVAL`, `READY`), preserving `VERIFIED`/`RECONCILED` and never cancelling `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN`. |
| 8 | Execution vs. Phase 6B progress reconciliation & idempotency | **Resolved** | `PHASE_6D_3_STATE_MACHINE.md` §4; `PHASE_6D_3_API_DESIGN.md` §1; `PHASE_6D_3_DATA_MODEL.md` §2.2 | Separated `VERIFIED` -> `RECONCILED` -> `update_milestone_status()` -> `compute_goal_progress()`; made batch `SUCCEEDED` independent of milestone acceptance; added `evidence_submitted` + stable `evidence_reference` for idempotency. |
| 9 | Task execution dependencies vs. Phase 6B milestone dependencies | **Resolved** | `PHASE_6D_3_ARCHITECTURE.md` §3; `PHASE_6D_3_STATE_MACHINE.md` §3 | Kept batch topological execution ordering distinct from Phase 6B milestone completion DAGs; upstream `FAILED`/`CANCELLED`/`OUTCOME_UNCERTAIN` blocks downstream batch items. |

---

## 2. Remaining Architectural Trade-offs

1. **Service-validated initial `(task_id, goal_id, milestone_id)` copy vs. DB trigger:** A `BEFORE INSERT` trigger could enforce initial equality with `planning_plan_items`, but keeping it in `prepare-execution` avoids trigger complexity while allowing subsequent `ON DELETE SET NULL (task_id|goal_id|milestone_id)` to function cleanly.
2. **Per-item `Tx3` commit before tool execution:** Committing `CLAIMED` before `execute_approved_workflow()` prevents holding `_lock_input_fence()` during slow tool execution, at the cost of requiring explicit `resolve-uncertain` if the worker crashes while `CLAIMED` or `RUNNING`.
3. **Synchronous `run()` vs. background worker:** Phase 6D.3 still executes within the API request lifecycle using registered mock tools; long-running external tools remain deferred to Phase 6E/7.

---

## 3. Updated Batch State-Transition Table

| Current Status | Allowed Next Statuses | Terminal? |
| --- | --- | :---: |
| `PREPARED` | `AWAITING_AUTHORIZATION`, `AUTHORIZED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` | No |
| `AWAITING_AUTHORIZATION` | `AUTHORIZED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` | No |
| `AUTHORIZED` | `RUNNING`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` | No |
| `RUNNING` | `SUCCEEDED`, `PARTIAL_SUCCESS`, `FAILED`, `CANCELLING`, `CANCELLED` | No |
| `CANCELLING` | `CANCELLED`, `PARTIAL_SUCCESS`, `FAILED` | No |
| `PARTIAL_SUCCESS` | *(none — terminal; new retry/continuation batch links via `retry_of_batch_id`)* | **Yes** |
| `SUCCEEDED`, `FAILED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` | *(none)* | **Yes** |

## 4. Updated Item State-Transition Table

| Status | Allowed Next Statuses | Cancelable? | Auto-Replay? |
| --- | --- | :---: | :---: |
| `PENDING_ELIGIBILITY` | `BLOCKED`, `SKIPPED`, `WORKFLOW_CREATED`, `CANCELLED` | Yes | No |
| `BLOCKED`, `SKIPPED` | `CANCELLED` | Yes | No |
| `WORKFLOW_CREATED` | `AWAITING_APPROVAL`, `READY`, `BLOCKED`, `CANCELLED` | Yes | No |
| `AWAITING_APPROVAL` | `READY`, `CANCELLED`, `FAILED` | Yes | No |
| `READY` | `CLAIMED`, `BLOCKED`, `CANCELLED` | Yes | No |
| `CLAIMED` | `RUNNING`, `OUTCOME_UNCERTAIN`, `FAILED` | **No** | **No** |
| `RUNNING` | `VERIFIED`, `FAILED`, `OUTCOME_UNCERTAIN` | **No** | **No** |
| `OUTCOME_UNCERTAIN` | `FAILED` *(via `CONFIRMED_NOT_EXECUTED` or `CONFIRMED_EXECUTED` w/ failed verif.)*, `VERIFIED` *(via `CONFIRMED_EXECUTED` + passed verif.)* | **No** | **Only if `CONFIRMED_NOT_EXECUTED`** |
| `FAILED` | *(terminal attempt; explicit `retry` creates new batch + `attempt_number + 1`)* | No | **No** |
| `VERIFIED` | `RECONCILED` | No | **Never** |
| `RECONCILED`, `CANCELLED` | *(none)* | No | **Never** |

---

## 5. Updated Entity Relationship Diagram

```mermaid
erDiagram
    users ||--o{ planning_plans : owns
    planning_plans ||--o{ planning_plan_items : contains
    planning_plans ||--o{ planning_execution_batches : "prepared into"
    planning_execution_batches ||--o{ planning_execution_items : "contains (id, planning_plan_id, user_id)"
    planning_plan_items ||--o{ planning_execution_items : "mapped to (id, plan_id, user_id)"
    tasks ||--o{ planning_execution_items : "targets (ON DELETE SET NULL task_id)"
    goals ||--o{ planning_execution_items : "scopes (ON DELETE SET NULL goal_id)"
    goal_milestones ||--o{ planning_execution_items : "receives evidence (ON DELETE SET NULL milestone_id)"
    workflows ||--o| planning_execution_items : "executes (ON DELETE RESTRICT)"
    workflows ||--o{ approval_requests : gates
    workflows ||--o{ execution_records : records
    workflows ||--o{ verification_records : verifies
```

---

## 6. Updated API Authorization Matrix

| Endpoint | Auth & CSRF | Owner Scope | Policy / Approval Requirement |
| --- | --- | :---: | --- |
| `POST .../prepare-execution` | Cookie + CSRF | `user.id` | Evaluates `evaluate_step_policy()` (`A3`/mismatch -> `BLOCKED`); `A0`/`A1`-only -> `AUTHORIZED`; `A2` -> `AWAITING_AUTHORIZATION` |
| `GET .../execution-preview` | Cookie | `user.id` | Read-only policy & eligibility preview |
| `POST .../approvals/{id}/resolve` | Cookie + CSRF | `user.id` | Revalidates `source_state_hash` under fence lock; resolves `A2` `ApprovalRequest` |
| `POST .../run` | Cookie + CSRF | `user.id` | Explicit user trigger required (even for `A0`/`A1`); per-item `Tx3` fence + hash + `A2` approval check before `CLAIMED` |
| `POST .../items/{id}/retry` | Cookie + CSRF | `user.id` | `FAILED` (`resolution_outcome` is `NULL` or `CONFIRMED_NOT_EXECUTED`) only; creates new batch + `attempt_number + 1` on original plan |
| `POST .../items/{id}/resolve-uncertain` | Cookie + CSRF | `user.id` | Evidence-gated `CONFIRMED_NOT_EXECUTED` / `CONFIRMED_EXECUTED` / `STILL_UNKNOWN` (user ack alone rejected) |
| `GET .../executions/{batch_id}` | Cookie | `user.id` | Read-only |
| `POST .../cancel` | Cookie + CSRF | `user.id` | `RUNNING -> CANCELLING` if in-flight/uncertain items exist; cancels pre-claim items only |
| `POST .../reconcile` | Cookie + CSRF | `user.id` | Requires `WorkflowState.SUCCEEDED` + `VerificationRecord.passed`; idempotent `submit_milestone_evidence()` |

---

## 7. Updated Failure & Recovery Matrix

*(Full 15-scenario matrix in [PHASE_6D_3_SECURITY_AND_FAILURE_ANALYSIS.md](file:///d:/Harshit%20AI/docs/PHASE_6D_3_SECURITY_AND_FAILURE_ANALYSIS.md#L20-L38).)*
- **Pre-tool / mid-tool / post-tool crash, timeout, or interrupted verification:** Enters `OUTCOME_UNCERTAIN`; **never auto-replayed**; requires explicit `resolve-uncertain` inspection.
- **Mid-batch staleness or supersession:** `Tx3` halts before claiming the next item, cancels unstarted items, revokes pending approvals, and preserves already-`VERIFIED` items.
- **Partial failure:** Batch enters non-terminal `PARTIAL_SUCCESS`; `VERIFIED` items remain reconcilable; `FAILED` items require explicit `retry` (`attempt_number + 1`).

---

## 8. Unresolved Decisions Requiring Human Approval

1. **Task Auto-Completion Policy:** Should `reconcile` ever transition `Task.status` to `'completed'` when a task has explicit completion criteria met, or should `Task.status` always remain user-confirmed alongside `GoalMilestone.evidence_status = 'ready_for_review'`?
2. **Synchronous vs. Chunked Batch Execution:** For large `PlanningPlan` batches, should `POST .../run` execute all eligible `READY` items synchronously in one request (with a max-items cap) or execute one item / step-window per request until background workers arrive in Phase 6E?
3. **External Idempotency Keys for Future Phase 6E/7 Tools:** Confirm that Phase 6D.3 remains strictly scoped to `REGISTERED_MOCK_TOOLS` (`plan_validator.py`), deferring external side-effect idempotency keys to Phase 6E/7.

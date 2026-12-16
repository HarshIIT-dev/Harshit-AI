# PAIOS Phase 6D.3 — Final Safety & Integrity Review Report

**Status:** Design Only (Awaiting Explicit Human Approval)  
**Scope:** Resolution of the four final independent-review findings. Zero application code, SQLAlchemy models, Alembic migrations, APIs, frontend components, or tests were created or modified.

---

## 1. Finding-by-Finding Resolution Matrix

| Finding | Summary of Defect | Resolution | Updated Documents & Sections | Verification / Reasoning |
| --- | --- | --- | --- | --- |
| **Finding 1: Safe resolution of `OUTCOME_UNCERTAIN`** | Allowing `OUTCOME_UNCERTAIN -> FAILED` via user acknowledgement alone could permit replaying an unknown side effect | **Resolved** | `PHASE_6D_3_STATE_MACHINE.md` §3; `PHASE_6D_3_DATA_MODEL.md` §2.2; `PHASE_6D_3_API_DESIGN.md` §1; `PHASE_6D_3_SECURITY_AND_FAILURE_ANALYSIS.md` §2; `PHASE_6D_3_TEST_STRATEGY.md` §1–2 | Replaced with 3 evidence-gated outcomes: `CONFIRMED_NOT_EXECUTED` (-> `FAILED`, retryable), `CONFIRMED_EXECUTED` (-> `VERIFIED` or `FAILED`, retry strictly prohibited), and `STILL_UNKNOWN` (stays `OUTCOME_UNCERTAIN`, locked in `uq_planning_exec_items_active_plan_item`, retry prohibited). User ack without DB/provider evidence is rejected (`422`). |
| **Finding 2: Goal deletion & composite foreign keys** | Immediate `CHECK (milestone_id IS NULL OR goal_id IS NOT NULL)` would fail during `DELETE FROM goals` if `ON DELETE SET NULL (goal_id)` fired before `goal_milestones` cascade `ON DELETE SET NULL (milestone_id)` | **Resolved** | `PHASE_6D_3_DATA_MODEL.md` §2.2, §3, §5; `PHASE_6D_3_TEST_STRATEGY.md` §1 | Removed the immediate `CHECK`; retained `fk_pei_milestone_goal_user` (`MATCH SIMPLE`), column-specific `ON DELETE SET NULL (task_id\|goal_id\|milestone_id)` (preserving `user_id NOT NULL`), `ON DELETE RESTRICT` on `planning_plans`/`planning_plan_items`/`workflows`, and a `DEFERRABLE INITIALLY DEFERRED` constraint trigger `trg_pei_milestone_goal_consistent` evaluated at `COMMIT` (consistent with `ADR-017`). |
| **Finding 3: Batch cancellation** | `RUNNING` could transition directly to `CANCELLED` while items were `CLAIMED`, `RUNNING`, or `OUTCOME_UNCERTAIN` | **Resolved** | `PHASE_6D_3_STATE_MACHINE.md` §2–3; `PHASE_6D_3_API_DESIGN.md` §1; `PHASE_6D_3_SECURITY_AND_FAILURE_ANALYSIS.md` §2 | Added non-terminal `CANCELLING` batch state. `cancel()` stops scheduling new items, cancels pre-claim items, revokes pending/unconsumed approvals, preserves `VERIFIED`/`RECONCILED`, and leaves `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN` untouched until resolved/finished. |
| **Finding 4: Retry & historical batch semantics** | In-batch retry risked mutating historical batch counters or rebasing onto a changed plan | **Resolved** | `PHASE_6D_3_DATA_MODEL.md` §2.1–2.2; `PHASE_6D_3_ARCHITECTURE.md` §2; `PHASE_6D_3_STATE_MACHINE.md` §2–3; `PHASE_6D_3_API_DESIGN.md` §1 | Adopted **New Batch + Linked Retry Attempt**: `retry` creates a new `PlanningExecutionBatch` (`retry_of_batch_id`) and new `PlanningExecutionItem` (`retried_from_item_id`, `attempt_number + 1`, `idempotency_key = retry:{plan_item_id}:attempt:{n}`), bound to the original `PlanningPlan` (rejecting stale/superseded plans with `409`), with fresh policy + `A2` approval, strictly prohibiting retry on `VERIFIED`, `RECONCILED`, `OUTCOME_UNCERTAIN`, or `CONFIRMED_EXECUTED`. |

---

## 2. Remaining Architectural Trade-offs

1. **Deferred Trigger Overhead on `planning_execution_items`:** Using a `DEFERRABLE INITIALLY DEFERRED` constraint trigger (`trg_pei_milestone_goal_consistent`) adds minimal commit-time overhead on `INSERT`/`UPDATE` of `planning_execution_items` in exchange for safe `DELETE FROM goals` cascading without weakening milestone-goal consistency.
2. **Manual Resolution Required for `STILL_UNKNOWN`:** While an item remains `OUTCOME_UNCERTAIN`, `uq_planning_exec_items_active_plan_item` blocks re-preparing or retrying that `PlanningPlanItem`. This is an intentional fail-closed safety trade-off to guarantee zero silent duplicate side effects.
3. **Synchronous vs. Chunked Execution & Task Auto-Completion:** Two product-level decisions remain open for human confirmation prior to implementation (see `PHASE_6D_3_DESIGN_REMEDIATION_REPORT.md` §8).

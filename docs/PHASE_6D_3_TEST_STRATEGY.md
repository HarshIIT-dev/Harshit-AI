# PAIOS — Phase 6D.3: Testing & Evaluation Strategy

**Status:** Design Only (Remediated)

---

## 1. Test Matrix

| Category | Required Coverage & Invariants Verified |
| --- | --- |
| **Unit Tests (`tests/backend/test_phase6d3_*.py`)** | Eligibility filtering, topological task-execution ordering vs Phase 6B milestone dependencies, `A0`/`A1` zero-approval `PREPARED -> AUTHORIZED`, `A2` approval gating, `A3`/manifest `DENY`, `execution_binding` payload-hash calculation, `OUTCOME_UNCERTAIN` state transitions, and idempotent evidence reconciliation. |
| **API & Auth Tests (`tests/backend/`)** | Auth (`401`), CSRF (`403`), unknown query params (`422`), `extra="forbid"` schemas, cross-user `404` isolation, `409` on unapproved/stale/superseded plans, `resolve-uncertain`, `retry` rejection on `VERIFIED`/`OUTCOME_UNCERTAIN`, and `cancel` preservation of `CLAIMED`/`VERIFIED`. |
| **PostgreSQL 16 Integration (`tests/integration/test_pg_phase6d3_*.py`)** | Migration reversibility; dual 3-column same-plan FKs; `DELETE FROM goals` cascade with column-specific `ON DELETE SET NULL (goal_id|milestone_id)` + `DEFERRABLE INITIALLY DEFERRED` trigger `trg_pei_milestone_goal_consistent` (without failing on intermediate `goal_id IS NULL`); `uq_planning_exec_items_active_plan_item` blocking duplicates including `OUTCOME_UNCERTAIN`; `retry_of_batch_id` / `retried_from_item_id` immutability of historical batch counters. |
| **PG16 Concurrency (`threading.Barrier(2)`)** | Concurrent `prepare-execution`, concurrent `resolve` + `run`, concurrent `cancel` + `run` (`RUNNING -> CANCELLING` when `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN` exists), concurrent reconciliation (`evidence_submitted` idempotency), and mid-batch source mutation between item 1 and item 2 (`_lock_input_fence()` -> `Tx3` staleness halt). |
| **Crash, Timeout & Outcome Uncertainty** | Simulated crash before/during/after tool call -> `OUTCOME_UNCERTAIN` (`execution_outcome = 'UNCERTAIN'`, `retry_eligible = false`); `resolve-uncertain` rejects user ack without evidence (`422`), `STILL_UNKNOWN` preserves `OUTCOME_UNCERTAIN` & blocks retry, `CONFIRMED_EXECUTED` w/ failed verification sets `FAILED` + `EXECUTED` + `retry_eligible = false` (prohibits retry), `CONFIRMED_NOT_EXECUTED` sets `FAILED` + `NOT_EXECUTED` + `retry_eligible = true` permitting explicit new-batch retry (`attempt_number = 2`) once (blocked from competing retry by `uq_pei_retried_from_item`). |
| **Evidence & Goal Progress Tests** | Unverified/failed/uncertain workflow cannot call `submit_milestone_evidence()`; `SUCCEEDED` + `passed` workflow sets `evidence_status = 'ready_for_review'` while preserving `GoalMilestone` dependency & completion gates; batch `SUCCEEDED` independent of milestone acceptance. |
| **Frontend (`PlanningPage.test.tsx`)** | Plan-approved-only banner, `A0`/`A1` vs `A2` vs `A3` policy badges, `ConfirmDialog` for `A2` approval and `run()`, `OUTCOME_UNCERTAIN` inspection UI, reconciliation button, and `AbortController` race safety. |

---

## 2. Measurable Acceptance Criteria

1. **Zero Unauthorized Executions:** 100% of `PlanningPlan` approvals leave `ExecutionRecord` count = 0 until explicit `prepare-execution` + (`A2` `ApprovalRequest` if gated) + explicit `run()`.
2. **Zero Duplicate or Stale Claims:** Concurrent `prepare-execution` / `run` / source-edit tests under PostgreSQL 16 `READ COMMITTED` produce at most 1 active/uncertain `PlanningExecutionItem` per `PlanningPlanItem` and halt immediately on mid-batch staleness.
3. **Zero Auto-Replay of Uncertain Outcomes:** 100% of crash/timeout/interrupted-commit scenarios enter `OUTCOME_UNCERTAIN` and reject automatic retry until explicit `resolve-uncertain`.
4. **100% Verification & Idempotent Reconciliation Gate:** 0 unverified/failed/uncertain workflows advance `GoalMilestone.evidence_status` or `Goal.progress`; repeated `reconcile` calls produce 1 evidence entry.
5. **All Existing Suites Green:** Ruff, Mypy, full backend unit/API, full PG16 integration, memory eval, and frontend typecheck/tests/build pass with 0 regressions.

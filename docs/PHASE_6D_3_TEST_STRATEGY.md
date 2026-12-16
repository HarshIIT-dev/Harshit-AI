# PAIOS — Phase 6D.3: Testing & Evaluation Strategy

**Status:** Design Only

---

## 1. Test Matrix

| Category | Required Coverage & Invariants Verified |
| --- | --- |
| **Unit Tests (`tests/backend/test_phase6d3_*.py`)** | Eligibility filtering (`blocked`/`deferred`/missing effort), topological dependency ordering, `execution_binding` payload-hash calculation, state-machine transition validation (`PREPARED -> ...`), and evidence-only reconciliation (never auto-completing goals). |
| **API & Auth Tests (`tests/backend/`)** | Auth required (`401`), CSRF required (`403`), unknown query params rejected (`422`), `extra="forbid"` schemas, cross-user `404` isolation on prepare/preview/authorize/run/cancel/reconcile, and `409` on unapproved/stale/superseded plans. |
| **PostgreSQL 16 Integration (`tests/integration/test_pg_phase6d3_*.py`)** | Migration upgrade/downgrade/re-upgrade reversibility; composite owner FKs; `uq_planning_exec_items_active_plan_item` partial unique index; `ON DELETE RESTRICT` on `planning_plans`. |
| **PG16 Concurrency (`threading.Barrier(2)`)** | Concurrent `prepare-execution` requests (idempotent / `409` single active item); concurrent `resolve` + `run` attempts; concurrent plan supersession / task mutation vs `run` (`_lock_input_fence` serialization). |
| **Replay & Tampering Tests** | Replaying a `CONSUMED`, `REVOKED`, `REJECTED`, or `EXPIRED` `ApprovalRequest`; tampering `source_state_hash`, `planning_plan_id`, or `tool_args` after approval -> `ApprovalValidationError` / `409`. |
| **Partial Execution, Retry & Crash Recovery** | 2-item batch where item 1 succeeds and item 2 fails -> `PARTIAL_SUCCESS`, item 1 reconciles cleanly, item 2 retries with `attempt_number = 2`; simulated `started` crash record blocks duplicate execution. |
| **Evidence & Goal Progress Tests** | Unverified or `FAILED` workflow cannot call `submit_milestone_evidence()`; `SUCCEEDED` + `passed` workflow sets `evidence_status = 'ready_for_review'` while preserving `GoalMilestone` dependency & completion gates. |
| **Frontend (`PlanningPage.test.tsx`)** | Plan-approved-only banner, execution preview, explicit execution approval `ConfirmDialog`, partial-success display, reconciliation button, and `AbortController` race safety. |

---

## 2. Measurable Acceptance Criteria

1. **Zero Unauthorized Executions:** 100% of `PlanningPlan` approvals leave `ExecutionRecord` count = 0 until explicit execution preparation + authorization + run.
2. **Zero Duplicate Active Executions:** Concurrent `prepare-execution` / `run` tests under PostgreSQL 16 `READ COMMITTED` produce at most 1 active `PlanningExecutionItem` per `PlanningPlanItem` and 1 `CONSUMED` `ApprovalRequest` per gated step.
3. **100% Staleness/Supersession Blocking:** Any source mutation or `PlanningPlan` supersession before `run` blocks execution with `409 Conflict` and revokes pending approvals.
4. **100% Verification Gate:** 0 unverified or failed workflows advance `GoalMilestone.evidence_status` or `Goal.progress`.
5. **All Existing Suites Green:** Ruff, Mypy, full backend unit/API, full PG16 integration, memory eval, and frontend typecheck/tests/build pass with 0 regressions.

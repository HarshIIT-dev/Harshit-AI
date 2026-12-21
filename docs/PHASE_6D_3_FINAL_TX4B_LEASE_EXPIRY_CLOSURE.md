# PAIOS Phase 6D.3 — Final `Tx4b_finish` Lease-Expiry Consistency Closure

**Status:** Design Only — Awaiting Human Approval  
**Mode:** Strictly Design-Only (zero code, models, migrations, APIs, frontend, tests, or database objects modified; no DDL executed).

---

## 1. Correction & Reasoning

Earlier `Tx4b_finish` prose required `item.execution_status = 'RUNNING'` and a matching lease (`active_chunk_token`, `chunk_owner_id`), without explicitly requiring `chunk_lease_expires_at > now()`. That left a window where a runner whose lease had already expired—before `Tx_lease_recover` acquired the batch lock—could still execute the ordinary `RUNNING -> VERIFIED | FAILED` path solely because `active_chunk_token` and `chunk_owner_id` still matched.

## 2. Explicit `Tx4b_finish` Lease-Expiry Fencing

Under `PlanningExecutionBatch FOR UPDATE -> PlanningExecutionItem FOR UPDATE -> Workflow FOR UPDATE`, the ordinary `Tx4b_finish` path (`RUNNING -> VERIFIED` or `RUNNING -> FAILED`) now requires **all** of:
- `batch.status = 'RUNNING'`
- `batch.active_chunk_token = :expected_token`
- `batch.chunk_owner_id = :expected_runner_id`
- `batch.chunk_lease_expires_at > now()`
- `item.execution_status = 'RUNNING'`
- `item.workflow_id IS NOT NULL` AND `workflow.id = item.workflow_id` (and `workflow.user_id = item.user_id`)

**Rule:** Matching `active_chunk_token` and `chunk_owner_id` **never** override lease expiry. If any predicate fails, ordinary `RUNNING -> VERIFIED` or `RUNNING -> FAILED` completion must not occur.

## 3. Default Late-Completion & Atomic Resolution Protocol

1. **Late Completion Default:** If `Tx4b_finish` discovers that the lease has expired (`chunk_lease_expires_at <= now()`) or been cleared/replaced, it does **not** use the ordinary completion path. It exits without overwriting the current item state, allowing `Tx_lease_recover` to establish `OUTCOME_UNCERTAIN` (`retry_eligible = false`), and the runner exits its chunk loop.
2. **Atomic Evidence & Resolution Persistence (`Tx_resolve_late_executed`):** When a late result is later settled as `CONFIRMED_EXECUTED`, a **single atomic transaction** (`PlanningExecutionBatch FOR UPDATE -> PlanningExecutionItem FOR UPDATE -> Workflow FOR UPDATE`) persists all four artifacts together:
   - The `ExecutionRecord` completion fields (`status`, output payload, completion timestamp — preserving immutable identity columns under `trg_er_immutable_identity`).
   - The `VerificationRecord` (where applicable).
   - The append-only `planning_execution_resolutions` entry (`CONFIRMED_EXECUTED`, `evidence_type`, `proof_ref`, `evidence_json`, `supersedes_resolution_id`).
   - The materialized `planning_execution_items` state (`VERIFIED / EXECUTED / PASSED / retry_eligible = false` or `FAILED / EXECUTED / FAILED / retry_eligible = false`, plus `resolution_outcome`, `resolution_evidence_json`, `resolved_at`).
3. **Failure / Insufficient Evidence:** Any failure rolls back the entire transaction (no partial confirmed resolution without evidence). If evidence is insufficient, `OUTCOME_UNCERTAIN / STILL_UNKNOWN` and `retry_eligible = false` are preserved.
4. **Deferred Constraint Satisfaction:** Inserting the `planning_execution_resolutions` row and updating `planning_execution_items` in the same transaction satisfies `trg_per_chain_integrity`, `trg_per_sync_with_item`, `trg_pei_require_resolution_history`, `uq_per_supersedes`, `ck_pei_resolution_fields`, and `ck_pei_retry_safety` at commit.

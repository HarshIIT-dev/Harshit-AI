# PAIOS — Phase 6D.3: Integration State Machine & Progress Semantics

**Status:** Design Only (Final Consistency Audit)

---

## 1. Six Distinct State Planes (Never Conflated)

| Plane | Model / Column | States |
| --- | --- | --- |
| 1. Planning Proposal | `PlanningPlan.status` | `DRAFT`, `READY_FOR_REVIEW`, `APPROVED`, `REJECTED`, `SUPERSEDED`, `EXPIRED`, `STALE` |
| 2. Execution Batch | `PlanningExecutionBatch.status` | `PREPARED`, `AWAITING_AUTHORIZATION`, `AUTHORIZED`, `RUNNING`, `CANCELLING`, `PARTIAL_SUCCESS`, `SUCCEEDED`, `FAILED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` |
| 3. Execution Item | `PlanningExecutionItem.execution_status` + `execution_outcome` + `verification_outcome` + `retry_eligible` | Status: `PENDING_ELIGIBILITY`, `BLOCKED`, `SKIPPED`, `WORKFLOW_CREATED`, `AWAITING_APPROVAL`, `READY`, `CLAIMED`, `RUNNING`, `OUTCOME_UNCERTAIN`, `VERIFIED`, `FAILED`, `CANCELLED`, `RECONCILED` |
| 4. Execution Approval | `ApprovalRequest.status` | `PENDING`, `APPROVED`, `REJECTED`, `EXPIRED`, `REVOKED`, `CONSUMED` |
| 5. Workflow Execution | `Workflow.state` | `CREATED`, `VALIDATING`, `PLANNING`, `WAITING_APPROVAL`, `READY`, `RUNNING`, `VERIFYING`, `SUCCEEDED`, `FAILED`, `CANCELLED`, `EXPIRED`, `BLOCKED` |
| 6. Task / Milestone / Goal | `Task.status`, `GoalMilestone.status`, `GoalMilestone.evidence_status`, `Goal.progress` | Governed by Phase 1 & Phase 6B deterministic rules |

---

## 2. Execution Batch State Transitions (Complete Table)

**Universal Terminal-State Invariant:** Every transition into a terminal batch state (`SUCCEEDED`, `FAILED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED`, `PARTIAL_SUCCESS`) requires **zero** items in `CLAIMED`, `RUNNING`, or `OUTCOME_UNCERTAIN`, and `active_chunk_token IS NULL`.

- **`PARTIAL_SUCCESS` (Terminal):** Some work completed (`VERIFIED`/`RECONCILED`) and some work was unsuccessful, skipped, or cancelled. Cannot return to `RUNNING` or claim further items; any retry/continuation must create a new batch (`retry_of_batch_id`). Permits separate, idempotent evidence reconciliation (`VERIFIED -> RECONCILED`) without changing batch status.
- **`FAILED` (Terminal):** Zero successfully completed work and at least one unsuccessful/failed outcome.
- **`CANCELLED` (Terminal):** Cancelled without any executed work (`0` `VERIFIED`/`RECONCILED`/`EXECUTED` items).
- **`CANCELLING` (Non-Terminal):** Transitional state while already-claimed, dispatched, or uncertain work is still being settled; cannot exit until `0` `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN` items remain.

| Current Status | Allowed Target Statuses | Trigger / Guard | Terminal? |
| --- | --- | --- | :---: |
| `PREPARED` | `AWAITING_AUTHORIZATION`, `AUTHORIZED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` | `AUTHORIZED` directly if all eligible items are `A0`/`A1`; `CANCELLED` only if 0 items `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN`/`VERIFIED`/`RECONCILED` | No |
| `AWAITING_AUTHORIZATION` | `AUTHORIZED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` | All required `A2` `ApprovalRequest`s `APPROVED` | No |
| `AUTHORIZED` | `RUNNING`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` | Explicit user `run()` after `_lock_input_fence()` + freshness revalidation + chunk-lease acquisition | No |
| `RUNNING` | `RUNNING` (inter-chunk), `SUCCEEDED`, `PARTIAL_SUCCESS`, `FAILED`, `CANCELLING`, `CANCELLED` | Bounded synchronous chunks (`max_items` cap & chunk duration budget) governed by fenced chunk lease (`active_chunk_token`, `chunk_owner_id`, `chunk_lease_acquired_at`, `chunk_lease_expires_at`); stays `RUNNING` between explicit `run()` chunks with lease cleared and zero DB locks held; `CANCELLED` directly **only** if `0` items are `CLAIMED`, `RUNNING`, `OUTCOME_UNCERTAIN`, `VERIFIED`, `RECONCILED`, or `execution_outcome = 'EXECUTED'`; otherwise `RUNNING -> CANCELLING` | No |
| `CANCELLING` | `CANCELLED`, `PARTIAL_SUCCESS`, `FAILED` | Stops scheduling new items, cancels unstarted items, revokes unconsumed approvals, preserves `VERIFIED`/`RECONCILED`. Exits `CANCELLING` **only** once `0` items remain `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN`: -> `PARTIAL_SUCCESS` if >=1 `VERIFIED`/`RECONCILED`; -> `FAILED` if 0 `VERIFIED`/`RECONCILED` and >=1 item has `execution_outcome = 'EXECUTED'`; -> `CANCELLED` only if 0 items executed or remain uncertain. | No |
| `PARTIAL_SUCCESS` | *(none — terminal)* | **Terminal batch result:** cannot return to `RUNNING` or claim further items; historical counters are immutable. Permits separate, idempotent evidence reconciliation (`VERIFIED -> RECONCILED`) without changing batch status. Retries/continuations **always** create a new linked batch (`retry_of_batch_id`). | **Yes** |
| `SUCCEEDED`, `FAILED`, `CANCELLED`, `SUPERSEDED_BLOCKED`, `EXPIRED` | *(none — terminal)* | Terminal batch states (`SUCCEEDED` permits separate idempotent evidence reconciliation of `VERIFIED` items) | **Yes** |

---

## 3. Invocation Lifecycle, Item Transitions & Retry Decision Table

### Explicit 4-Stage Tool Invocation Lifecycle
1. **Invocation Not Started (`CLAIMED`, `execution_outcome = 'NOT_STARTED'`, no `ExecutionRecord`):** Committed in `Tx3` after fence + freshness checks, before any tool invocation.
2. **Invocation Durably Dispatched (`RUNNING`, `execution_outcome = 'DISPATCHED'`, `ExecutionRecord.status = 'started'`):** `Tx4a_start` locks `fences -> plan -> batch -> item -> workflow`, revalidates freshness, `batch.status == 'RUNNING'`, active chunk lease (`active_chunk_token`, `chunk_owner_id`, `chunk_lease_expires_at > now()`), `item.execution_status == 'CLAIMED'`, workflow identity, and `0` conflicting `ExecutionRecord`s, then durably commits `ExecutionRecord(status='started')` and `execution_status = 'RUNNING'`, `execution_outcome = 'DISPATCHED'` **before** `tool_fn(args)` is called. If any check fails, `Tx4a_start` aborts without creating an `ExecutionRecord` or invoking `tool_fn(args)`. Once committed, the system cannot safely assume the tool was not invoked even if a crash occurs before `tool_fn(args)` executes; recovery marks `OUTCOME_UNCERTAIN` (`execution_outcome = 'UNCERTAIN'`, `retry_eligible = false`).
3. **Invocation Completed (`ExecutionRecord.status = 'succeeded'` or `'failed'`, `Tx4b_finish`):**
   - Ordinary `Tx4b_finish` (`RUNNING -> VERIFIED` or `RUNNING -> FAILED`) requires under `Batch FOR UPDATE -> Item FOR UPDATE -> Workflow FOR UPDATE`: `batch.status == 'RUNNING'`, `active_chunk_token == expected_token`, `chunk_owner_id == runner_id`, `chunk_lease_expires_at > now()`, `item.execution_status == 'RUNNING'`, and matching `item.workflow_id` / `workflow.id`. Matching token/owner never override lease expiry.
   - If any predicate fails (e.g. `chunk_lease_expires_at <= now()` or `Tx_lease_recover` already moved the item to `OUTCOME_UNCERTAIN`), `Tx4b_finish` exits without overwriting item state so `Tx_lease_recover` establishes `OUTCOME_UNCERTAIN`. A later evidence-backed resolution (`resolve-uncertain` / `Tx_resolve_late_executed`) settles `OUTCOME_UNCERTAIN` atomically via `planning_execution_resolutions` (`ExecutionRecord` completion + `VerificationRecord` + `planning_execution_resolutions` + `planning_execution_items` in one transaction), or retains `OUTCOME_UNCERTAIN / STILL_UNKNOWN` (`retry_eligible = false`) if evidence is insufficient.
   - `ExecutionRecord.status == 'failed'` does **not** automatically prove no side effect occurred; any failure after `Tx4a_start` defaults to `OUTCOME_UNCERTAIN` (`execution_outcome = 'UNCERTAIN'`) unless authoritative evidence proves non-execution.
   - For future external providers, a generic HTTP `404` or missing receipt is **not** proof of non-execution; an authoritative provider guarantee bound to the exact `idempotency_key` is required.
   - User acknowledgement alone can **never** resolve an uncertain operation as `CONFIRMED_NOT_EXECUTED`.
4. **Outcome Uncertain (`OUTCOME_UNCERTAIN`, `execution_outcome = 'UNCERTAIN'`):** Entered **only** from `RUNNING / DISPATCHED` whenever `Tx4a_start` committed without a verified completion (crash after `Tx4a_start`, during `tool_fn`, or before `Tx4b_finish` commit — indistinguishable at the DB boundary without external evidence). Absence of `ExecutionRecord` while `CLAIMED` (crash before `Tx4a_start` commits) proves invocation never began and recovers directly via `CLAIMED -> FAILED` (`NOT_EXECUTED`, `retry_eligible = true`); `CLAIMED -> OUTCOME_UNCERTAIN` is forbidden by `trg_pei_state_tuple_guard`.

### Compact Retry Eligibility & Resolution Decision Table

| `execution_status` | `execution_outcome` | `verification_outcome` | `retry_eligible` | `resolution_outcome` | Retry Allowed? |
| --- | --- | --- | :---: | --- | :---: |
| `PENDING_ELIGIBILITY`..`READY`, `CLAIMED`, `CANCELLED` | `NOT_STARTED` | `NOT_RUN` | `false` | `NULL` | No |
| `RUNNING` | `DISPATCHED` | `NOT_RUN` | `false` | `NULL` | No |
| `OUTCOME_UNCERTAIN` | `UNCERTAIN` | `NOT_RUN` | `false` | `NULL` \| `STILL_UNKNOWN` | **Never** |
| `FAILED` (pre-`Tx4a_start` failure) | `NOT_EXECUTED` | `NOT_RUN` | `true` | `NULL` | **Yes** (new batch + `attempt + 1`) |
| `FAILED` (`resolve-uncertain` w/ proof) | `NOT_EXECUTED` | `NOT_RUN` | `true` | `CONFIRMED_NOT_EXECUTED` | **Yes** (new batch + `attempt + 1`) |
| `FAILED` (post-exec / verif. failed) | `EXECUTED` | `FAILED` | `false` | `NULL` \| `CONFIRMED_EXECUTED` | **Never** |
| `VERIFIED` / `RECONCILED` | `EXECUTED` | `PASSED` | `false` | `NULL` \| `CONFIRMED_EXECUTED` | **Never** |

*(Note: `trg_pei_initial_state_guard` restricts `INSERT` strictly to `PENDING_ELIGIBILITY`/`BLOCKED`/`SKIPPED`; `trg_pei_state_tuple_guard` + `trg_er_serialize_with_pei` enforce `CLAIMED -> FAILED` pre-execution; `planning_execution_resolutions` (`trg_per_immutable`, `trg_per_chain_integrity`, `trg_per_sync_with_item`, `trg_pei_require_resolution_history`, `uq_per_supersedes`) enforces a single consecutive append-only resolution chain synchronized atomically with `planning_execution_items`. See [PHASE_6D_3_FINAL_RESOLUTION_CHAIN_AND_EXECUTION_BOUNDARY_REVIEW.md](PHASE_6D_3_FINAL_RESOLUTION_CHAIN_AND_EXECUTION_BOUNDARY_REVIEW.md).)*

---

## 4. Evidence-Based Goal & Milestone Progress Rules (Phase 6B Preservation)

1. **Batch Success != Milestone Acceptance:** A batch reaches `SUCCEEDED` or `PARTIAL_SUCCESS` independent of milestone evidence acceptance.
2. **Idempotent Reconciliation (`VERIFIED -> RECONCILED`):** Locks `PlanningExecutionItem FOR UPDATE`, checks `evidence_submitted`, uses `evidence_reference = f"workflow:{workflow_id};execution:{exec_record_id};verification:{ver_record_id}"`, calls `submit_milestone_evidence()` (`evidence_status = 'ready_for_review'`, advances `goal.version`), and logs `planning_execution.reconciled` in `audit_events`.
3. **No Silent Completion:** Neither `Task.status` nor `GoalMilestone.status` is ever auto-completed on tool return or reconciliation (`update_milestone_status(..., 'completed')` is never auto-called); `Goal.progress` and `Goal.health` update solely via `compute_goal_progress()` and `compute_goal_health()`.

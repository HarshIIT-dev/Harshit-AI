# PAIOS — Phase 6D.3: API & Frontend Integration Design

**Status:** Design Only (Remediated)

---

## 1. Proposed REST API Endpoints (`/api/v1/planning/...`)

All endpoints require `Depends(get_current_user)`, owner-scoped filtering (`user_id == user.id`), CSRF validation on mutating methods, `extra="forbid"` Pydantic schemas, and unknown-query-parameter rejection (`422`).

| Method & Path | Purpose | Authorization & Policy | Idempotency & State Transition | Expected Errors |
| --- | --- | --- | --- | --- |
| `POST /api/v1/planning/proposals/{proposal_id}/prepare-execution` | Validate `APPROVED` plan & create batch + workflows | Owner only; `evaluate_step_policy()` per step (`A3`/mismatch -> `BLOCKED`) | Idempotent on `(user_id, idempotency_key)`; `PREPARED -> AWAITING_AUTHORIZATION` (if `A2`) or `AUTHORIZED` (if `A0`/`A1` only) | `404`, `409` (not `APPROVED`, stale hash, expired, active item conflict), `422` |
| `GET /api/v1/planning/proposals/{proposal_id}/execution-preview` | Dry-run preview of eligible/blocked items & required `A2` approvals | Owner only; read-only | Read-only (`0` DB writes) | `404`, `409` (not `APPROVED`), `422` |
| `POST /api/v1/planning/executions/{batch_id}/approvals/{approval_id}/resolve` | Approve or reject `A2` `ApprovalRequest` | Owner only; revalidates `source_state_hash` under fence lock + `resolve_approval()` | Idempotent if already resolved with same decision; `AWAITING_AUTHORIZATION -> AUTHORIZED` or `CANCELLED` | `404`, `409` (hash mismatch, expired, superseded), `422` |
| `POST /api/v1/planning/executions/{batch_id}/run` | Claim & execute up to `max_items` (`1..10`, default `5`) `READY` items in a bounded synchronous chunk via `execute_approved_workflow()` (`REGISTERED_MOCK_TOOLS` only) | Owner only; explicit user initiation required even for `A0`/`A1` batches | Revalidates fence + hash + fenced chunk lease (`active_chunk_token`/`chunk_owner_id`/`chunk_lease_expires_at`) per item before `CLAIMED`; commits per item with no DB locks held during tool call; `AUTHORIZED -> RUNNING` (stays `RUNNING` if `has_more_items = true` for next chunk) `-> SUCCEEDED \| PARTIAL_SUCCESS \| FAILED \| SUPERSEDED_BLOCKED` (`PARTIAL_SUCCESS` is terminal) | `404`, `409` (not `AUTHORIZED`/`RUNNING`, `CANCELLING`, terminal incl. `PARTIAL_SUCCESS`, active/expired lease conflict, missing `A2` approval, stale/superseded), `422` |
| `POST /api/v1/planning/executions/{batch_id}/items/{item_id}/retry` | Create a **new** retry batch + linked item (`attempt_number + 1`) for a non-executed `FAILED` item | Owner only; requires `execution_status == 'FAILED'`, `execution_outcome == 'NOT_EXECUTED'`, `retry_eligible == true`, and original `PlanningPlan` still `APPROVED` & fresh; fresh `evaluate_step_policy()` + new `A2` `ApprovalRequest` | Rejects `VERIFIED`, `RECONCILED`, `OUTCOME_UNCERTAIN`, `EXECUTED` (even w/ failed verification), or already-retried items (`409` via `uq_pei_retried_from_item`); never restarts old batch or rebases onto a new plan | `404`, `409` (not retry-eligible, already retried, or plan stale/superseded), `422` |
| `POST /api/v1/planning/executions/{batch_id}/items/{item_id}/resolve-uncertain` | Evidence-gated resolution of `OUTCOME_UNCERTAIN` (`CONFIRMED_NOT_EXECUTED`, `CONFIRMED_EXECUTED`, `STILL_UNKNOWN`) | Owner only; backend validates authoritative DB/provider evidence bound to `idempotency_key` (generic HTTP 404, missing receipt, or user ack alone rejected) | `CONFIRMED_NOT_EXECUTED -> FAILED` (`NOT_EXECUTED`, retryable); `CONFIRMED_EXECUTED -> VERIFIED` or `FAILED` (`EXECUTED`, never retryable); `STILL_UNKNOWN -> OUTCOME_UNCERTAIN` | `404`, `409` (not `OUTCOME_UNCERTAIN`), `422` (insufficient evidence) |
| `GET /api/v1/planning/executions/{batch_id}` | Get batch, item statuses (`CLAIMED`/`OUTCOME_UNCERTAIN`/etc.), workflows, and verification | Owner only | Read-only | `404` |
| `POST /api/v1/planning/executions/{batch_id}/cancel` | Cancel unstarted items & revoke pending/unconsumed approvals | Owner only | `RUNNING -> CANCELLING` if any `CLAIMED`/`RUNNING`/`OUTCOME_UNCERTAIN`/`VERIFIED`/`RECONCILED`/`EXECUTED` item exists; never cancels in-flight/uncertain/verified items | `404`, `409` (already terminal, incl. `PARTIAL_SUCCESS`) |
| `POST /api/v1/planning/executions/{batch_id}/reconcile` | Reconcile `VERIFIED` items into milestone evidence | Owner only; requires `WorkflowState.SUCCEEDED` + `VerificationRecord.passed` | Idempotent via `evidence_submitted` + `evidence_reference`; `VERIFIED -> RECONCILED` | `404`, `409` (unverified/failed/uncertain) |

---

## 2. Frontend Integration (`PlanningPage.tsx` & Workflow UI)

Extend `PlanningPage.tsx` with a clearly separated **Execution Preparation & Tracking** panel visible **only** when `plan.status === "APPROVED"`:
1. **Plan vs. Execution Separation Banner:** *"Plan Approved (Schedule Only) — Tasks do not run until you prepare and run execution."*
2. **Readiness & Policy Badges:** Shows `Ready (A0/A1 Auto-Policy)`, `Requires Approval (A2)`, `Policy Denied (A3/Mismatch)`, `Blocked`, and `Outcome Uncertain (Inspection Required)`.
3. **Explicit Confirmation Dialogs:** Separate `ConfirmDialog`s for `A2` approval (`source_state_hash` + `payload_hash` summary), `run()` initiation, and `resolve-uncertain`.
4. **Live Progress & Evidence Reconciliation:** Displays per-item `WorkflowState`, `VerificationRecord` pass/fail, chunk resumption controls when `has_more_items === true` (`"Run Next Chunk"`), and a **"Submit Verified Evidence to Milestone"** button (`ready_for_review`), never silently completing tasks or goals. Uses `AbortController` on all tab/batch switches.

### Bounded Chunked Execution & Resumption Contract
- `POST /api/v1/planning/executions/{batch_id}/run` accepts an optional JSON body `{ "max_items": 5 }` (`1 <= max_items <= 10`, `extra="forbid"`) and enforces a bounded per-chunk duration budget.
- Between chunks (while `has_more_items = true` and batch is `RUNNING`), no background worker is running and no DB locks are held; `POST /api/v1/planning/executions/{batch_id}/cancel` transitions `RUNNING -> CANCELLING` (or `CANCELLED` if 0 items executed/uncertain) and blocks any subsequent `run()` chunk from claiming remaining items.
- Only `REGISTERED_MOCK_TOOLS` (`research.mock_search`, `workspace.mock_list`, `task.mock_create_or_update`, `artifact.mock_create`) are permitted in Phase 6D.3; `Task.status` is never auto-completed on tool return.

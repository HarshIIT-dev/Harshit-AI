# PAIOS — Phase 6D.3: API & Frontend Integration Design

**Status:** Design Only

---

## 1. Proposed REST API Endpoints (`/api/v1/planning/...`)

All endpoints require `Depends(get_current_user)`, owner-scoped filtering (`user_id == user.id`), CSRF validation on mutating methods, `extra="forbid"` Pydantic schemas, and unknown-query-parameter rejection (`422`).

| Method & Path | Purpose | Request Schema | Response Schema | Idempotency & State Transition | Expected Errors |
| --- | --- | --- | --- | --- | --- |
| `POST /api/v1/planning/proposals/{proposal_id}/prepare-execution` | Validate `APPROVED` plan & create execution batch + workflows | `ExecutionPrepareRequest` (`item_ids: list[UUID] \| None`, `idempotency_key: str`) | `ExecutionBatchResponse` | Idempotent on `(user_id, idempotency_key)`; transitions batch to `PREPARED` / `AWAITING_AUTHORIZATION` | `404` (not found), `409` (not `APPROVED`, stale hash, expired, active batch conflict), `422` (invalid params) |
| `GET /api/v1/planning/proposals/{proposal_id}/execution-preview` | Dry-run preview of eligible vs blocked items & required approvals (zero writes) | Query: optional `item_ids` | `ExecutionPreviewResponse` | Read-only (`0` DB writes) | `404`, `409` (not `APPROVED`), `422` |
| `POST /api/v1/planning/executions/{batch_id}/request-authorization` | Create `ApprovalRequest`s for gated/batch workflows | `ExecutionAuthRequest` (`expected_source_hash: str`) | `ExecutionBatchResponse` | Idempotent if pending approvals already exist; `PREPARED -> AWAITING_AUTHORIZATION` | `404`, `409` (stale/superseded/expired), `422` |
| `POST /api/v1/planning/executions/{batch_id}/approvals/{approval_id}/resolve` | Approve or reject execution `ApprovalRequest` | `ApprovalResolveRequest` (`decision: 'approve' \| 'reject'`, `expected_source_hash: str`, `note: str \| None`) | `ExecutionBatchResponse` | Delegates to `resolve_approval()` + revalidates plan hash; `AWAITING_AUTHORIZATION -> AUTHORIZED` or `CANCELLED` | `404`, `409` (hash mismatch, expired, already resolved, superseded), `422` |
| `POST /api/v1/planning/executions/{batch_id}/run` | Revalidate plan & run authorized workflows via `execute_approved_workflow()` | `ExecutionRunRequest` (`expected_source_hash: str`) | `ExecutionBatchResponse` | Consumes approvals atomically (`APPROVED -> CONSUMED`); `AUTHORIZED -> RUNNING -> SUCCEEDED \| PARTIAL_SUCCESS \| FAILED` | `404`, `409` (missing/expired approval, stale/superseded plan), `422` |
| `GET /api/v1/planning/executions/{batch_id}` | Get batch, per-item workflow status, execution & verification records | *(none)* | `ExecutionBatchResponse` | Read-only | `404` |
| `POST /api/v1/planning/executions/{batch_id}/cancel` | Cancel unstarted/waiting workflows & revoke pending approvals | `ExecutionCancelRequest` (`reason: str \| None`) | `ExecutionBatchResponse` | Safe idempotent cancel on non-terminal items | `404`, `409` (already terminal) |
| `POST /api/v1/planning/executions/{batch_id}/reconcile` | Reconcile verified (`SUCCEEDED` + `passed`) workflows into milestone evidence | `ExecutionReconcileRequest` (`item_ids: list[UUID] \| None`) | `ExecutionReconcileResponse` | Idempotent via `evidence_submitted` flag; calls `submit_milestone_evidence()` | `404`, `409` (unverified or failed workflow) |

*(Note: Individual workflow status and step verification remain readable through existing `GET /api/v1/workflows/{workflow_id}`, `GET /api/v1/workflows/{workflow_id}/events`, and `GET /api/v1/workflows/{workflow_id}/approvals`.)*

---

## 2. Frontend Integration (`PlanningPage.tsx` & Workflow UI)

Extend `PlanningPage.tsx` (without removing existing plan-only review/approval) with a clearly separated **Execution Preparation & Tracking** panel visible **only** when `plan.status === "APPROVED"`:

1. **Plan vs. Execution Visual Separation:** Explicit banner: *"Plan Approved (Schedule Only) — Tasks do not run until you prepare and authorize execution."*
2. **Execution Preview & Readiness Badges:**
   - **Ready to Execute:** Eligible `must_do`/`should_do`/`optional` items with valid effort & unblocked dependencies.
   - **Needs Info / Blocked:** Items missing `estimated_effort_hours` or blocked by incomplete milestone dependencies (with deep link to `GoalsPage` / `Tasks`).
3. **Explicit Execution Authorization Modal (`ConfirmDialog`):** Lists exact items, capabilities/risk classes (`A0`/`A1`/`A2`), and `source_state_hash`, requiring explicit user confirmation to resolve `ApprovalRequest`s.
4. **Live Batch & Workflow Progress View:** Shows per-item `WorkflowState`, `ExecutionRecord` outcome, `VerificationRecord` pass/fail evidence, and a **"Submit Verified Evidence to Milestone"** action (`ready_for_review`) rather than silently marking goals complete.
5. **Cancellation & Abort Protection:** All tab/batch switches use `AbortController` to prevent stale responses.

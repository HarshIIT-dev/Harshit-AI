# Autonomy and Approval Policy

## 1. Policy principle
High autonomy applies only to explicitly authorized, bounded and reversible routine work. It does not mean blanket authority.

## 2. Action classes
### A0 — Read-only
Examples: search approved public sources, read user-authorized project files, summarize a document. May run autonomously within scope.

### A1 — Reversible internal writes
Examples: create a task, update a draft, write generated files inside an approved project workspace, create a local report. May run autonomously if scope, backup/versioning and budget checks pass.

### A2 — External or consequential writes
Examples: send email/message, publish content, submit job application, schedule an event with invitees, share a file externally. Require explicit approval of exact action and payload in v1.

### A3 — High-impact or irreversible
Examples: payment, purchase, investment, legal/medical action, delete important data, change account security, accept job offer, resign, disclose sensitive data. Human-led; PAIOS may research or prepare but must not execute in v1.

## 3. Approval binding
Approval record binds:
- user ID
- action ID
- tool and operation
- exact normalized payload hash
- requested scopes
- expiry
- one-time nonce
- approver and timestamp

Any payload change invalidates approval. Approval cannot be reused for a different action.

## 4. Autonomous eligibility checks
All must be true:
1. Tool is registered and enabled.
2. User granted required scope.
3. Action class is allowed autonomously.
4. Target resource is within configured boundary.
5. Payload passes schema and safety validation.
6. Budget, rate and time limits remain.
7. Idempotency is supported or duplicate risk is otherwise controlled.
8. Workflow is not cancelled or expired.
9. Policy engine is healthy.

## 5. Stop conditions
Pause and escalate on ambiguous target, conflicting instructions, low confidence, unexpected external content, sensitive data, policy failure, repeated errors, verification failure, budget exhaustion or any unexpected side effect.

## 6. User controls
Global pause, per-domain pause, per-tool disable, revoke local worker, revoke connector, cancel run, approve/reject action, configure budget and inspect audit history.

## 7. Phase 3A Implemented Approval Controls
- Implemented in `backend/app/orchestration/approvals.py` (`PENDING`, `APPROVED`, `REJECTED`, `EXPIRED`, `REVOKED`, `CONSUMED`).
- Approval binds `user_id`, `workflow_id`, `plan_id`, `plan_step_id`, `capability`, `risk_class`, `action_payload_json`, `payload_hash`, and `expires_at`.
- Approval (`WAITING_APPROVAL -> READY`) and execution (`POST /workflows/{id}/execute`: `READY -> RUNNING -> VERIFYING -> SUCCEEDED`) are strictly separated user actions.

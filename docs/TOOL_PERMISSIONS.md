# Tool Registry and Permission Model

## 1. Tool manifest
Every tool must declare:
```yaml
name: workspace.read_file
version: 1
description: Read a file within an approved workspace
input_schema: schemas/workspace_read.json
output_schema: schemas/tool_result.json
risk_class: A0
execution_location: local
required_scopes:
  - workspace.read
allowed_agents:
  - researcher
  - executor
idempotent: true
network_access: false
side_effects: []
timeout_seconds: 10
```

## 2. Initial tool allowlist
Start with the smallest useful set:
- `web.search.read` — read-only public research; external provider must be configured.
- `workspace.list` — list files in approved workspace.
- `workspace.read_file` — read text files in approved workspace.
- `workspace.write_file` — write new/updated file within approved workspace; A1, versioned.
- `workspace.run_tests` — run predefined test command from project configuration; sandboxed.
- `task.create_or_update` — internal database task changes.
- `artifact.create` — create report/document artifact.

Do not expose generic `shell.exec`, `browser.click_anywhere`, unrestricted email send, or arbitrary HTTP request tools in the first release.

## 3. Permission evaluation
Input: user, agent, tool, operation, normalized arguments, resource, requested scopes, risk class, approval token, job context.
Output: `ALLOW`, `REQUIRE_APPROVAL`, or `DENY`, with policy ID and reason.
The model cannot change this output.

## 4. Tool execution contract
1. Validate manifest and arguments.
2. Normalize target and payload.
3. Evaluate policy.
4. Confirm approval if required.
5. Check idempotency ledger.
6. Dispatch to correct worker.
7. Enforce timeout/resource limits.
8. Capture result and evidence.
9. Record audit event.
10. Return typed result.

## 5. Error taxonomy
`INVALID_INPUT`, `NOT_AUTHORIZED`, `APPROVAL_REQUIRED`, `RESOURCE_OUT_OF_SCOPE`, `DUPLICATE_ACTION`, `WORKER_UNAVAILABLE`, `TIMEOUT`, `RATE_LIMITED`, `EXTERNAL_ERROR`, `VERIFICATION_FAILED`, `CANCELLED`.

## 6. Connector policy
Email/calendar and other account connectors are optional. Connection requires explicit user action, provider scopes must be minimal, tokens are stored outside application database in a secret store, and write operations remain approval-gated in v1.

## 7. Phase 2 Registered Mock Tools & Policy Rules
- Registered mock tools (`backend/app/orchestration/executor.py`): `research.mock_search`, `workspace.mock_list`, `task.mock_create_or_update`, `artifact.mock_create`.
- Authoritative `TOOL_MANIFESTS` (`backend/app/orchestration/plan_validator.py`) binds each tool to its exact `(required_capability, risk_class)` so write tools cannot be disguised as read-only (`A0`) steps.
- Deterministic policy engine (`backend/app/orchestration/policy.py`) evaluates outside the LLM:
  - `A0` (`research.read`, `workspace.read`) → `ALLOW`
  - `A1` (`task.write_internal`, `artifact.write_internal`) → `ALLOW`
  - `A2` (`external.draft`) → `REQUIRE_APPROVAL` (creates `approval_requests` row)
  - `A3` (`restricted.high_impact`) or any unrecognized capability/risk combination → `DENY` (fail closed)
- Executor enforces `workflow.state == RUNNING`, `step.policy_decision == ALLOW`, timeout handling, and `ExecutionRecord` idempotency.

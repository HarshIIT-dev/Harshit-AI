# PAIOS Orchestration Engine (Phase 2)

## 1. Architecture Decision
Phase 2 implements an **explicit, deterministic workflow state machine** (`backend/app/orchestration/state_machine.py`) without LangGraph. The backend owns all state transitions, plan validation, policy evaluation, execution gating, and verification outcomes. LLM outputs are treated strictly as untrusted data and validated against `extra="forbid"` Pydantic schemas.

## 2. Workflow State Machine (`WorkflowState`)

### States
`CREATED`, `VALIDATING`, `PLANNING`, `WAITING_APPROVAL`, `READY`, `RUNNING`, `VERIFYING`, `SUCCEEDED`, `FAILED`, `CANCELLED`, `EXPIRED`, `BLOCKED`.

Terminal states: `SUCCEEDED`, `FAILED`, `CANCELLED`, `EXPIRED`, `BLOCKED`.

### Transition Table (`ALLOWED_TRANSITIONS`)
| From State | Allowed Next States |
| --- | --- |
| `CREATED` | `VALIDATING`, `CANCELLED`, `EXPIRED`, `FAILED` |
| `VALIDATING` | `PLANNING`, `BLOCKED`, `FAILED`, `CANCELLED`, `EXPIRED` |
| `PLANNING` | `WAITING_APPROVAL`, `READY`, `BLOCKED`, `FAILED`, `CANCELLED`, `EXPIRED` |
| `WAITING_APPROVAL` | `READY`, `BLOCKED`, `CANCELLED`, `EXPIRED` |
| `READY` | `RUNNING`, `BLOCKED`, `CANCELLED`, `EXPIRED` |
| `RUNNING` | `VERIFYING`, `FAILED`, `BLOCKED`, `CANCELLED`, `EXPIRED` |
| `VERIFYING` | `SUCCEEDED`, `FAILED`, `BLOCKED`, `CANCELLED` |
| Terminal states | *(none)* |

Every transition increments `workflows.state_version`, updates `workflows.state`, sets `completed_at` on terminal states, and appends an immutable `workflow_events` row.

## 3. Pipeline Stages
1. **Validating (`orchestrator`):** Classifies intent (`OrchestratorClassifyOutput`).
2. **Planning (`researcher` -> `strategist` -> `planner`):** Produces structured findings, options/risks, and a proposed plan (`PlannerOutput`).
3. **Plan Validation (`plan_validator.py`):** Rejects empty plans, `> 12` steps, duplicate `step_key`s, unknown capabilities/tools, invalid risk classes, missing dependencies, self-dependencies, and circular dependencies (Kahn's topological sort).
4. **Policy Engine (`policy.py`):** Evaluates each `PlanStep` deterministically:
   - `A0` (`research.read`, `workspace.read`) -> `ALLOW`
   - `A1` (`task.write_internal`, `artifact.write_internal`) -> `ALLOW`
   - `A2` (`external.draft`) -> `REQUIRE_APPROVAL` (creates `approval_requests` row, pauses workflow in `WAITING_APPROVAL`)
   - `A3` (`restricted.high_impact`) or unknown combinations -> `DENY` (transitions workflow to `BLOCKED`)
5. **Executor (`executor.py`):** Runs only registered mock tools (`research.mock_search`, `workspace.mock_list`, `task.mock_create_or_update`, `artifact.mock_create`) when `workflow.state == RUNNING` and `step.policy_decision == ALLOW`, enforcing timeouts and `ExecutionRecord` idempotency.
6. **Verifier (`verifier`):** Evaluates each executed step and persists `VerificationRecord`. A workflow enters `SUCCEEDED` **only** if all mandatory steps pass verification.

## 4. Known Limitations (Phase 2)
- Uses `DeterministicMockProvider` and registered mock tools only; no live LLM vendor or external integrations are connected.
- `WAITING_APPROVAL` workflows can be inspected and cancelled in Phase 2; interactive approval resolution (`/approvals/{id}/approve`) is deferred to Phase 3.

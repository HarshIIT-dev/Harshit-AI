# Implementation Roadmap

Delivery is milestone-based. Dates are intentionally omitted until hardware, budget, provider and developer capacity are confirmed.

## Phase 0 — Engineering foundation
Deliverables:
- Repository, coding standards, environment configuration.
- PRD and architecture decisions reviewed.
- Threat model and data classification.
- CI, linting, type checking, unit test skeleton.
Exit: clean build, documented setup, no secrets in repository.

## Phase 1 — Core application
Deliverables:
- FastAPI backend and React/TypeScript dashboard.
- Authentication for single user.
- PostgreSQL schema and migrations.
- Goals, projects, tasks and audit events.
Exit: CRUD works; authorization and migrations tested.

## Phase 2 — Orchestration vertical slice
Deliverables:
- Workflow state machine.
- Agent adapter and typed schemas.
- Researcher, Planner and Verifier.
- Mock model/tool providers for deterministic tests.
Exit: workflow survives restart; malformed output cannot execute.

## Phase 3 — Policy and safe execution
Deliverables:
- Tool manifest registry.
- Deterministic policy engine.
- Approval workflow with payload binding.
- Idempotency ledger.
- Workspace-scoped local worker with read-only tools first.
Exit: deny-by-default and security suite passes.

## Phase 4 — Controlled routine autonomy
Deliverables:
- Internal task updates and report/artifact creation.
- Sandboxed test runner for approved projects.
- Scheduler/queue, cancellation and budgets.
- Verification evidence and run history.
Exit: benchmark release thresholds met; pilot limited to low-risk actions.

## Phase 5 — Memory and identity
Deliverables:
- Editable identity profile.
- Provenance-aware memory.
- Memory retrieval and user correction/deletion.
- Retention and export controls.
Exit: memory does not override current instructions; deletion tests pass.

## Phase 6 — Hybrid deployment
Deliverables:
- Cloud control plane.
- Authenticated local worker connection.
- Signed, expiring, scoped jobs.
- Offline/reconnect behavior.
Exit: replay, token revocation and worker outage tests pass.

## Phase 7 — Domain integrations
Deliverables:
- Optional calendar/email integrations, read-only first.
- Draft creation and explicit approval for external writes.
- Domain-specific workflows for career, learning, personal and projects.
Exit: provider scopes documented; integration-specific tests pass.

## Phase 8 — Hardening and release
Deliverables:
- Observability, backup/restore, incident runbook.
- Cost dashboard and rate limits.
- 50+ scenario benchmark and red-team report.
- User guide and versioned release.
Exit: security, reliability and acceptance criteria signed off.

## Build order recommendation
Do not start with all seven agents, vector database, browser automation and cloud deployment simultaneously. First prove one end-to-end workflow with typed contracts, policy enforcement and evidence-based verification.

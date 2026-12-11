# Product Requirements Document (PRD)

## 1. Product summary
Personal AI OS (PAIOS) is a hybrid local/cloud application that helps one user manage personal life, career, learning and projects. It accepts goals, gathers evidence, proposes decisions, creates plans, executes permitted routine tasks, verifies outputs and records outcomes.

## 2. Problem statement
A user has goals and responsibilities spread across domains and tools. Work is fragmented; context is repeatedly re-entered; planning and follow-through consume attention. A conventional chat interface responds to prompts but does not reliably maintain task state, coordinate work, enforce permissions or verify completion.

## 3. Product vision
A dependable personal execution system that behaves consistently with user-defined principles, works across authorized tools, and keeps the user informed without requiring constant supervision.

## 4. Target user and initial scope
- Initial user: one individual account.
- Domains: personal organization, career, learning, software/research projects.
- Environments: local Windows-capable runtime plus optional cloud services.
- Interface: responsive web dashboard; local agent/worker service for explicitly enabled device-side actions.
- Language/model providers: provider adapter abstraction; no provider is assumed connected.

## 5. Goals
G1. Capture goals and convert them into measurable projects, milestones and tasks.
G2. Coordinate specialized agents through explicit workflows.
G3. Execute low-risk, pre-authorized tasks without per-step approval.
G4. Require approval for consequential, external, irreversible or ambiguous actions.
G5. Maintain durable, inspectable memory with provenance and correction support.
G6. Verify task completion using evidence rather than agent claims.
G7. Support local-only, cloud-only where possible, and hybrid execution.
G8. Provide observability: status, action history, costs, errors and approvals.

## 6. Non-goals for v1
- Multi-user collaboration, public marketplace or agent-to-agent open network.
- Autonomous purchases, investments, payments, job acceptance, legal/medical decisions.
- Unrestricted shell, browser, email or filesystem access.
- Continuous monitoring of all device activity.
- Self-modifying production code or policy.
- Model fine-tuning as a required feature.
- Fully offline capability for every model/tool.
- Guaranteeing that an agent's research is complete or correct.

## 7. Core user journeys
### J1 — Create a goal
User enters a goal, deadline (optional), constraints and success criteria. System creates a goal record and asks only for missing information essential to proceed.

### J2 — Research and plan
Orchestrator assigns research. Researcher returns sourced findings and uncertainty. Planner creates ordered tasks, dependencies, estimates and checkpoints. User can accept or edit the plan.

### J3 — Autonomous routine execution
Scheduler selects eligible tasks. Policy engine checks scope, permissions, risk and budget. Executor runs an allowed action. Verifier checks evidence. System records result and notifies user.

### J4 — Approval-required action
Agent proposes a consequential action with rationale, exact payload, expected effect and rollback information. User approves, rejects or edits. Approval is bound to the exact action payload and expires.

### J5 — Learn from outcome
System records outcome, user feedback and corrections. Memory updates are proposed with source, confidence and expiry where appropriate. Sensitive information is excluded by default.

### J6 — Local project work
User grants access to a selected workspace. Local worker reads/writes only within that workspace, uses an isolated command runner, runs tests and presents a diff/report.

## 8. Functional requirements
Priority: P0 = required for first usable release; P1 = next; P2 = later.

### Identity and account
- FR-001 (P0): Store user goals, explicit preferences, constraints and operating principles.
- FR-002 (P0): Show and allow editing of identity data; no hidden personality inference as authoritative truth.
- FR-003 (P0): Separate sensitive data from general memory.

### Goals and tasks
- FR-010 (P0): Create, update, pause, complete and archive goals/projects/tasks.
- FR-011 (P0): Tasks include status, priority, due date, dependencies, domain, owner/agent, risk and acceptance criteria.
- FR-012 (P0): Support recurring task definitions in a later P1 increment; no duplicate run on scheduler retry.
- FR-013 (P0): Show task lineage: goal → plan → task → agent run → tool action → evidence.

### Agents and orchestration
- FR-020 (P0): Orchestrator creates bounded workflows with explicit inputs, outputs and budgets.
- FR-021 (P0): Agents have narrow roles and typed output schemas.
- FR-022 (P0): Agent outputs are untrusted proposals until validated.
- FR-023 (P0): Support timeout, retry with idempotency, cancellation and human escalation.
- FR-024 (P0): Limit maximum steps, tokens/cost, wall-clock duration and tool calls per run.

### Research and decisions
- FR-030 (P0): Research output includes claim, source URL/title, retrieval date, evidence excerpt/summary and confidence/limitations.
- FR-031 (P0): Distinguish verified facts, assumptions, recommendations and unknowns.
- FR-032 (P1): Compare options against user-defined weighted criteria.
- FR-033 (P1): Maintain decision records and revisit triggers.

### Execution and integrations
- FR-040 (P0): Tool registry declares schema, scopes, risk, execution location and idempotency.
- FR-041 (P0): Enforce policy outside the LLM before every tool invocation.
- FR-042 (P0): Local worker operates only in user-approved directories and capabilities.
- FR-043 (P0): Sandbox command execution; no arbitrary host shell by default.
- FR-044 (P1): Add email/calendar integrations only after explicit connection and scoped authorization.
- FR-045 (P1): Support dry-run and preview for write actions.
- FR-046 (P1): Support connector revocation and token rotation.

### Memory
- FR-050 (P0): Store episodic run history, user-confirmed profile facts, project context and procedural preferences separately.
- FR-051 (P0): Each memory item records source, timestamp, confidence, sensitivity and retention.
- FR-052 (P0): User can inspect, correct, disable or request deletion of stored PAIOS memory.
- FR-053 (P0): Retrieved memory is context, never executable instruction.
- FR-054 (P1): Add semantic retrieval and summarization with provenance.

### Verification and observability
- FR-060 (P0): A task is not complete solely because an agent says it is complete.
- FR-061 (P0): Verifier checks explicit acceptance criteria and stores evidence.
- FR-062 (P0): Append-only audit events for policy decisions and tool actions.
- FR-063 (P0): Dashboard shows queued/running/blocked/failed/completed tasks and approvals.
- FR-064 (P1): Metrics for success rate, retry rate, latency, cost and human override rate.

## 9. Non-functional requirements
- Security: least privilege, encryption in transit/at rest, secret vaulting, audit trail, isolated execution.
- Reliability: idempotent job handling; bounded retries; recoverable workflow state.
- Explainability: show why a task/action was selected, which policy applied and what evidence supports completion.
- Portability: provider adapters; containerized services; documented export.
- Performance target (initial design target, not measured): dashboard API p95 under 800 ms for ordinary database-backed requests; agent task latency depends on model/tools and is not guaranteed.
- Availability: local mode must remain usable for local task management when cloud model services are unavailable; model-dependent features may degrade gracefully.
- Privacy: collect only data needed for enabled workflows; no silent background collection.

## 10. Success metrics
- Task completion rate with verifier-passed evidence.
- Percentage of routine eligible tasks completed without intervention.
- Unauthorized tool actions: target zero in tests and production monitoring.
- False completion rate: target below 2% in curated evaluation before broad rollout.
- Approval precision: percentage of actions correctly routed to approval.
- User correction rate for saved memory.
- Cost per successful workflow and median end-to-end latency.
- User-reported usefulness and interruption burden.

Metrics are targets for evaluation, not claims of achieved performance.

## 11. Acceptance criteria for v1
1. User can create goals, projects and tasks through dashboard/API.
2. A workflow can invoke Researcher → Planner → Executor → Verifier using typed contracts.
3. Every tool call passes a deterministic policy check.
4. Unauthorized and out-of-scope actions are rejected before execution.
5. Local file actions are restricted to a configured workspace.
6. Approval is required for external communication, destructive actions and other high-impact operations.
7. Retry does not duplicate a non-idempotent action.
8. Task completion requires verifier evidence.
9. Audit log identifies actor, tool, scope, payload hash, policy decision and outcome.
10. User can inspect and correct stored identity/memory records.
11. Tests cover prompt injection, tool misuse, path traversal, replay, permission revocation and failed verification.

## 12. Assumptions and constraints
- One user initially; multi-tenant architecture is not required in v1.
- Internet connectivity is available for cloud model/research use, but local storage and local tools can operate independently.
- A model provider, search provider and connectors must be selected and configured during implementation.
- Windows is the primary local environment; use a local service/container boundary rather than assuming WSL is available.
- Current hardware, budget, preferred model provider and exact integrations remain to be confirmed.

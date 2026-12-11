# System Architecture

## 1. Architectural style
Modular monolith for the control plane plus independently deployable workers. Event-driven workflow execution. Avoid microservices until measured scaling or isolation requirements justify them.

## 2. Logical components
1. Web UI: dashboard, goals, task board, approvals, memory controls, run history.
2. API gateway/backend: authentication, request validation, domain services.
3. Orchestrator: state machine for bounded agent workflows.
4. Agent runtime: role-specific prompts, model adapter, structured output validation.
5. Policy engine: deterministic authorization and risk evaluation; runs before tool calls.
6. Tool registry: declared schemas, scopes, risk labels, idempotency and execution target.
7. Execution workers:
   - Cloud worker for cloud-safe connectors and jobs.
   - Local worker for explicitly granted local capabilities.
8. Memory service: profile, semantic/episodic memory, retrieval and lifecycle.
9. Persistence: relational database, object storage for artifacts, optional vector index.
10. Observability: structured logs, traces, metrics, audit events.

## 3. Recommended implementation choices
These are proposed defaults, not existing integrations:
- Backend: Python + FastAPI.
- Workflow orchestration: LangGraph or a small explicit state-machine abstraction. Choose one after a proof-of-concept; do not mix orchestration frameworks in v1.
- Database: PostgreSQL.
- Queue/cache: Redis only when background concurrency requires it; begin with PostgreSQL-backed jobs if practical.
- Frontend: React + TypeScript.
- Local worker: Python service with an authenticated local API and capability allowlist.
- Packaging: Docker Compose for backend/database in development; local worker may run natively on Windows.
- Vector search: defer until keyword/relational retrieval is insufficient; evaluate pgvector before adding a separate vector database.
- Model provider: adapter interface; choose provider after quality, privacy, latency and cost evaluation.

## 4. Deployment topology
### Local
- Web UI served locally or accessed through localhost.
- API and database in local containers or native processes.
- Local worker runs as a user-level process.
- Workspace access limited to configured folders.
- Secrets stored in OS credential manager or a dedicated secret store; never committed to source.

### Cloud
- API and orchestrator hosted in a private application environment.
- Managed PostgreSQL and encrypted object storage.
- Cloud workers execute only cloud-approved tools.
- Secrets stored in managed secret storage.
- Authenticated, outbound-only connection from local worker to cloud control plane where possible.

### Hybrid
Cloud schedules and coordinates jobs; local worker receives signed, scoped jobs over an authenticated channel and returns results. If the local worker is offline, the job remains queued or is marked unavailable; it must not silently switch to broader cloud permissions.

## 5. Workflow lifecycle
`CREATED → VALIDATING → PLANNING → WAITING_APPROVAL (optional) → READY → RUNNING → VERIFYING → SUCCEEDED`
Alternative terminal states: `FAILED`, `CANCELLED`, `EXPIRED`, `BLOCKED`.
Transitions are explicit and persisted. A retry creates an attempt record under the same workflow, not a second logical task.

## 6. Trust boundaries
- User/browser ↔ API.
- Cloud control plane ↔ local worker.
- Agent/model output ↔ deterministic policy engine.
- Tool worker ↔ host operating system.
- External connector ↔ application.
Treat all model output, retrieved webpages, files, emails and tool results as untrusted data.

## 7. Key design rules
- The model never directly executes tools; it emits a typed proposed action.
- Policy engine evaluates user, capability, scope, risk, budget and approval.
- Execution service validates schema again and records immutable action metadata.
- Tool output is data, not instructions.
- All write operations use idempotency keys where supported.
- Local worker uses an allowlist, not a general-purpose remote shell.
- No secrets in prompts, logs, memory embeddings or source code.
- Use least-privilege service identities and short-lived job tokens.
- Workflow state must survive process restart.

## 8. Initial sequence
1. User creates goal.
2. API persists goal and emits `goal.created`.
3. Orchestrator starts workflow and loads only relevant memory.
4. Researcher returns structured evidence.
5. Planner emits tasks and dependencies.
6. Policy engine checks each proposed action.
7. Executor invokes allowed tool through worker.
8. Verifier checks acceptance criteria against evidence.
9. API persists result, audit events and memory proposals.
10. User sees summary and any required approvals.

## 9. Failure handling
- Model timeout: bounded retry with backoff; then `BLOCKED` or `FAILED`.
- Invalid structured output: one repair attempt; never execute malformed output.
- Worker unavailable: queue job until expiry; no permission escalation.
- Connector revoked: fail closed and request reconnection.
- Verification failure: mark failed/needs review, not completed.
- Budget exceeded: stop workflow and report.
- Policy service unavailable: fail closed for writes; read-only fallback only if explicitly permitted.

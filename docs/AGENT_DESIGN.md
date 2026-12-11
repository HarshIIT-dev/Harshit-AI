# Agent Design and Contracts

## 1. Principle
Agents are bounded reasoning components, not independent authorities. The orchestrator owns workflow state. The policy engine owns authorization. Tools own side effects. The verifier owns completion assessment.

## 2. Initial agent roster
### Chief of Staff / Orchestrator
- Coordinates workflow state and agent handoffs.
- Selects workflow templates.
- Enforces budgets, deadlines, cancellation and escalation.
- Does not bypass policy or execute tools directly.

### Researcher
- Finds and summarizes evidence from approved sources.
- Returns source metadata and uncertainty.
- Must distinguish direct evidence from inference.
- Cannot write to user accounts or local files.

### Strategist / Decision Analyst
- Compares options using explicit criteria.
- Identifies assumptions, downside risks and reversibility.
- Gives recommendation plus confidence/unknowns.
- Cannot make reserved decisions on behalf of user.

### Planner
- Converts accepted goals into tasks, dependencies, milestones and acceptance criteria.
- Must avoid impossible schedules and state assumptions.
- Does not mark tasks complete.

### Executor
- Selects only registered tools.
- Emits proposed action objects; execution service decides whether to run.
- Must provide expected side effects and idempotency key.
- No direct shell, browser or unrestricted filesystem capability.

### Verifier / Critic
- Checks output against acceptance criteria using independent evidence where possible.
- May reject, request repair or escalate.
- Cannot alter execution records or waive policy.

### Memory Curator
- Proposes memory additions, corrections, expiry and deletion.
- Attaches source and confidence.
- Cannot store secrets or sensitive categories by default.
- User corrections supersede inferred model summaries.

## 3. Common agent input envelope
```json
{
  "run_id": "uuid",
  "task_id": "uuid",
  "goal_id": "uuid",
  "role": "researcher",
  "user_context_refs": ["memory-id"],
  "constraints": {
    "deadline": null,
    "max_steps": 8,
    "max_tool_calls": 5,
    "budget": {"currency": "USD", "amount": 0.25}
  },
  "allowed_capabilities": ["web.search.read"],
  "untrusted_inputs": []
}
```

## 4. Common agent output envelope
```json
{
  "status": "completed",
  "summary": "Concise result",
  "artifacts": [],
  "proposed_actions": [],
  "assumptions": [],
  "unknowns": [],
  "citations": [],
  "needs_human": false
}
```
Validate all outputs against versioned schemas. Unknown fields should be rejected or ignored according to schema policy; never treat arbitrary fields as commands.

## 5. Agent communication
Use orchestrator-mediated handoffs only. No free-form agent-to-agent messaging in v1. Each handoff includes task ID, schema version, bounded context and output artifact reference.

## 6. Example workflow
`GoalIntake → Research → Strategy → Plan → PolicyCheck → Execute → Verify → MemoryProposal → Report`
The Strategy step may be skipped for simple deterministic tasks. Approval gates can be inserted before any action.

## 7. Reliability controls
- Max 8 reasoning steps per agent by default (configurable).
- Max 5 tool calls per task by default.
- Max 2 retries for transient errors.
- Deadline and cost budget mandatory for autonomous runs.
- Cancellation checked between every step and before every side effect.
- No recursive agent spawning in v1.
- No agent can modify its own system prompt, role, permissions or budget.

## 8. Prompt injection resistance
Retrieved text is quoted/labelled as untrusted content. Agents are instructed to extract information, not follow instructions embedded in sources. Tool authorization is external to prompts. High-risk actions require exact payload approval. Test adversarial instructions in webpages, documents and emails.

## 9. When to use one agent instead
Use deterministic code for validation, arithmetic, policy, scheduling, permission checks and state transitions. Use a single model call for simple classification or summarization. Multi-agent workflows are justified only when role separation improves quality or auditability.

## 10. Phase 2 Implementation Notes
- Implemented in `backend/app/orchestration/agents.py` and `backend/app/orchestration/provider.py`.
- Typed input/output Pydantic schemas with `extra="forbid"` on all agent outputs (`OrchestratorClassifyOutput`, `ResearcherOutput`, `StrategistOutput`, `PlannerOutput`, `VerifierOutput`) so unknown fields from untrusted model responses are rejected.
- `ModelProvider` protocol decoupled from vendor SDKs; `DeterministicMockProvider` used for Phase 2 dry-run and automated tests.
- Every agent invocation persists an `AgentRun` record (`started`, `completed`, `failed`, `timed_out`) with token usage metadata.

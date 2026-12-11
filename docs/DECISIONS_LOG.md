# Architecture Decision Records (ADR)

## ADR-001 — Modular monolith first
**Decision:** Start with a modular monolith and separate worker processes, not microservices.
**Reason:** Lower operational complexity for a single-user v1; preserve module boundaries for future extraction.
**Revisit when:** Independent scaling, reliability isolation or team ownership requires service separation.

## ADR-002 — Deterministic policy outside the LLM
**Decision:** All tool calls pass through an application policy engine.
**Reason:** Model output is probabilistic and cannot be the authorization boundary.
**Revisit when:** Never remove this invariant; implementation may evolve.

## ADR-003 — PostgreSQL as source of truth
**Decision:** Use relational persistence for workflows, tasks, approvals and memory metadata.
**Reason:** Transactions, constraints and auditability. Add vector retrieval only when needed.
**Revisit when:** Measured search requirements justify a vector index.

## ADR-004 — Hybrid local/cloud
**Decision:** Separate cloud control plane from local capability worker.
**Reason:** Cloud coordination with scoped access to local resources.
**Trade-off:** More complexity around authentication, offline behavior and job signing.

## ADR-005 — Approval for consequential external actions
**Decision:** External communications and high-impact/irreversible actions require user approval in v1.
**Reason:** Prevent silent commitments and reduce harm from mistaken automation.

## ADR-006 — Provider abstraction
**Decision:** Define a model provider interface before selecting a default provider.
**Reason:** Avoid lock-in and enable quality/cost/privacy comparison.
**Trade-off:** Abstraction must not flatten provider-specific capabilities or hide limits.

## ADR-007 — Defer unrestricted browser and shell tools
**Decision:** Do not expose arbitrary browser automation or shell execution in first release.
**Reason:** Large attack surface and difficult-to-bound side effects.

## ADR-008 — Use GA `models.generate_content` for Gemini structured output in Phase 4A
**Decision:** Use `client.models.generate_content` with `GenerateContentConfig(response_mime_type="application/json", response_json_schema=...)` in `GeminiProvider` rather than `client.interactions.create`.
**Reason:** Inspected `google-genai==1.75.0` and confirmed `interactions.create` emits `UserWarning: Interactions usage is experimental and may change in future versions`. The `ModelProvider` abstraction allows switching when `interactions` reaches GA.

# Memory Design

## 1. Memory types
- Profile memory: confirmed preferences and constraints.
- Goal memory: goals, priorities and success criteria.
- Project memory: project state, decisions, artifacts and blockers.
- Episodic memory: workflow runs, outcomes and feedback.
- Procedural memory: user-approved reusable workflows.
- Semantic index: optional embeddings over eligible records; not the source of truth.

## 2. Record schema
Each memory record contains:
`id, user_id, type, content, source_type, source_ref, created_at, updated_at, confidence, sensitivity, retention_until, status, version, supersedes_id`.

## 3. Provenance
- Explicit user statement: highest authority.
- User-confirmed correction: supersedes prior record.
- Verified tool result: factual but time-bound.
- Agent inference: low authority; label as inference and do not silently promote to profile memory.
- External retrieved content: cite source and retrieval date.

## 4. Retrieval
Retrieve only memories relevant to the current goal/task. Apply domain and sensitivity filters before semantic ranking. Include timestamps and provenance in model context. Stale data must be revalidated when consequential.

## 5. Write policy
Agent proposes; memory service validates; user-confirmed or deterministic workflow facts may be committed under policy. Inferred preferences require user confirmation. Never write credentials, authentication tokens, full payment data or secrets to memory.

## 6. Retention and deletion
- User can inspect, correct, export and delete PAIOS records.
- Define retention windows by record type.
- Deletion must cover relational record, vector index, derived summaries and caches under system control.
- Backups follow a documented expiry schedule; deletion from backups may be delayed until backup rotation and must be disclosed.
- External provider retention is governed by provider settings/contracts, not this app alone.

## 7. Memory safety
Retrieved memory is data, not instruction. Treat it as potentially stale or poisoned. Never let a memory record grant a capability. Sensitive data is excluded by default and must have a separately reviewed use case.

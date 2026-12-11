# PAIOS Phase 5A — Memory Security, Privacy & Lifecycle Policy

**Status:** Design-Only Specification (Phase 5A)  
**Baseline:** [SECURITY_POLICY.md](SECURITY_POLICY.md), [PHASE_2_1_SECURITY_AUDIT.md](PHASE_2_1_SECURITY_AUDIT.md)

---

## 1. Threat Model & Mitigations

| Threat | Mitigation in Phase 5 Design |
| --- | --- |
| **Cross-User Memory Leakage** | Every memory table includes `user_id` FK; all SQL queries and retrieval filters mandate `WHERE user_id = current_user.id`. No global/shared memory pool. |
| **Prompt Injection via Stored Memory** | Stored memories are framed inside `<untrusted_memory_context>` tags with XML delimiter escaping (`_escape_delimiters()`), and system prompts explicitly forbid treating retrieved memory as instructions or policy overrides. |
| **Sensitive Data Persistence** | Deterministic pre-admission regex & keyword scanner blocks credentials, API keys, JWTs, private keys, payment card/bank numbers, and SSNs/government IDs from automatic storage. |
| **Memory Poisoning** | AI-inferred memories start as `unconfirmed`, cannot overwrite `user_stated` facts, trigger `contradicts` relationships on conflict, and are fully reversible via `memory_revisions`. |
| **Privilege Escalation via Procedural Memory** | Procedural memories are descriptive preferences only; `policy.py` and `TOOL_MANIFESTS` remain the sole authority for capabilities, risk classes, and approvals. |
| **Audit Log Leakage** | `audit_events` logs `memory_id`, `category`, `provenance_type`, and action type (`memory.created`, `memory.confirmed`, `memory.deleted`) — **never** raw memory content or secrets. |

---

## 2. Memory Lifecycle (14 Stages)

```mermaid
flowchart TD
    S1["1. Acquisition"] --> S2["2. Candidate Extraction (Curator)"]
    S2 --> S3["3. Relevance & Durability Filter"]
    S3 --> S4["4. Deterministic Sensitivity Screening"]
    S4 -->|Blocked Secret/PII| DROP["Reject & Do Not Store"]
    S4 -->|Clean| S5["5. Confidence & Provenance Tagging"]
    S5 --> S6["6. Content-Hash & Semantic Deduplication"]
    S6 --> S7["7. Conflict Detection"]
    S7 -->|User Policy Allows A0-Safe| S9["9. Persist Active"]
    S7 -->|Inferred or Conflict| S8["8. Persist Candidate / Await User Confirmation"]
    S8 -->|User Confirms| S9
    S9 --> S10["10. Owner-Scoped Retrieval"]
    S9 --> S11["11. Revisioned Update"]
    S9 --> S12["12. Working-Memory TTL Expiration"]
    S9 --> S13["13. Soft Archival (Excluded from Retrieval)"]
    S9 --> S14["14. Hard Deletion Cascade"]
```

---

## 3. Admission Policy (What May Be Stored)

| Class | Rule | Examples |
| --- | --- | --- |
| **Never Store Automatically** | Rejected at deterministic gate (`S4`) | Passwords, `GEMINI_API_KEY`, bearer tokens, bank/card numbers, health/medical records, unverified third-party accusations, raw full chat logs. |
| **Require Explicit User Confirmation** | Stored as `status='candidate'`, `confirmation_status='unconfirmed'`; **excluded** from high-trust identity decisions until confirmed | AI-inferred preferences, detected contradictions with existing `user_stated` facts, imported integration summaries. |
| **Eligible for User-Approved Auto-Admission** | Only if user enables auto-capture for low-sensitivity `episodic`/`project` facts derived from completed workflows | Completed workflow milestone summary, accepted project ADR. |
| **Temporary (`working`)** | Mandatory `expires_at` (`<= 7 days` default); auto-purged on expiry | Current task scratchpad, short-lived session constraint ("focus on Rust today"). |

---

## 4. Deletion Completeness & Cascade Policy

When a user triggers **Delete Memory** (`DELETE /api/v1/memories/{id}`), PAIOS must distinguish **Archive** (reversible, `status='archived'`, excluded from default retrieval) from **Hard Delete** (irreversible removal):

1. **Primary record:** Delete row from `memory_items`.
2. **History & links:** Cascade-delete `memory_revisions`, `memory_relationships` (both `source_memory_id` and `target_memory_id`), `memory_access_logs`, and `memory_feedback` via `ON DELETE CASCADE`.
3. **Search indexes & future embeddings:** PostgreSQL `TSVECTOR` / GIN index entries (and any future `embedding` column) reside on `memory_items` and are removed atomically in the same transaction.
4. **Derived references & caches:** Any in-memory/request-scoped retrieval cache is cleared; `audit_events` retains only a non-sensitive tombstone (`entity_type='memory_item'`, `entity_id=<uuid>`, `event_type='memory.hard_deleted'`, no content).
5. **Verification:** Post-delete integration tests must assert zero remaining rows in `memory_items`, `memory_revisions`, `memory_relationships`, `memory_access_logs`, and `memory_feedback` for the deleted `memory_id`.

# PAIOS Phase 5A — Identity Architecture & Persistent Memory System Design

**Status:** Design-Only Specification (Phase 5A — No implementation yet)  
**Baseline:** Phases 0, 1, 1.1, 2, 2.1, 3A, 3B, 4A  
**Source Documents:** [IDENTITY_SPECIFICATION.md](IDENTITY_SPECIFICATION.md), [DATA_MODEL.md](DATA_MODEL.md), [PHASE_4A_GEMINI_INTEGRATION.md](PHASE_4A_GEMINI_INTEGRATION.md)

---

## 1. Purpose & Design Principles

PAIOS Phase 5 introduces a **selective, provenance-aware, user-controlled** personal identity and persistent memory layer. Its purpose is to give PAIOS continuity across conversations and workflows without treating every user utterance or model inference as permanent truth.

Core architectural invariants:
1. **Selectivity over hoarding:** Do not store raw conversation transcripts indefinitely or auto-persist every message.
2. **Untrusted data separation:** Retrieved memories are contextual *data*, never executable instructions and never a replacement for system prompts, `TOOL_MANIFESTS`, or `policy.py`.
3. **Conflict precedence (`IDENTITY_SPECIFICATION.md` §5):** Law/security policy > explicit hard constraints & reserved decisions > current explicit user instruction > confirmed identity principles > domain preferences > agent defaults. **Memory never overrides a current explicit instruction.**
4. **No silent promotion of assumptions:** Inferred attributes carry explicit confidence scores (`0.0–1.0`) and `confirmation_status='unconfirmed'` until explicitly confirmed by the user.
5. **Reuse existing entities:** Extend existing `users`, `goals`, `projects`, `tasks`, `workflows`, and `audit_events` tables rather than duplicating them.

---

## 2. System Context Diagram

```mermaid
flowchart LR
    U["Authenticated User"] -->|Reads & Controls| UI["React Memory & Identity UI"]
    UI -->|HTTPS + Session + CSRF| API["FastAPI Memory & Identity API"]
    API -->|Owner-Scoped SQL| PG["PostgreSQL 16"]
    WF["Orchestration Engine"] -->|1. Retrieve Context| RET["Deterministic Retrieval Pipeline"]
    RET -->|Owner + Sensitivity Filter| PG
    RET -->|Untrusted Context Block| AG["Agents via ModelProvider"]
    WF -->|2. Propose Candidates| CUR["Memory Curator Agent"]
    CUR -->|Structured Pydantic Proposal| ADM["Deterministic Admission Gate"]
    ADM -->|Auto-Admit or Pending Confirmation| PG
```

---

## 3. Identity Architecture

PAIOS separates **Identity** (relatively stable, user-governed profile, principles, constraints, goals, and active projects) from **Memory** (episodic experiences, semantic facts, procedural preferences, project context, and expiring working memory).

### 3.1 Identity Categories

| Category | Storage Strategy | Mutability & Governance |
| --- | --- | --- |
| **A. Core Profile** | `users` + `identity_profiles` (`version`, `display_name`, bio/background, skills, communication preferences) | User-edited or user-confirmed; versioned snapshots for audit/rollback. |
| **B. Goals & Aspirations** | Existing `goals` table + new `goal_milestones` table | Supports creation, updates, prioritization, progress (`0..100`), completion, archival/cancellation, and milestone history. |
| **C. Preferences & Constraints** | `identity_profiles` (`preferences_json`, `constraints_json`, `reserved_decisions_json`, `principles_json`) | Permanent preferences & hard constraints live in `identity_profiles`; task-specific instructions live on `workflows` / `working` memory and expire. |
| **D. Project Identity** | Existing `projects` table + new `project_contexts` & `project_decisions` | Tracks purpose, stack, architecture decisions, milestones, blockers, next actions, and artifacts; distinguishes `active` vs `completed`/`archived`. |
| **E. User Context Confidence** | `confidence` (`0.0..1.0`), `provenance_type`, `confirmation_status` | Any AI-inferred attribute starts as `unconfirmed` and cannot overwrite a `user_stated` or `user_confirmed` attribute. |

---

## 4. Persistent Memory Taxonomy

| Memory Category | Code | Durability | Examples | Default Retention |
| --- | --- | --- | --- | --- |
| **Semantic Memory** | `semantic` | Long-term | Preferred language (Python), academic degree, career objective | Until updated/archived/deleted |
| **Episodic Memory** | `episodic` | Medium/Long-term | Interview prep session outcome, completed milestone, key decision | Linked to `workflow_id` / timestamp; archivable |
| **Procedural Memory** | `procedural` | Long-term | Preferred documentation structure, study routine, review checklist | User-approved routines; **never** grants tool permissions |
| **Project Memory** | `project` | Project-scoped | Repo layout, ADR summary, known bug, next dev step | Tied to `project_id`; archived when project closes |
| **Goal Memory** | `goal` | Goal-scoped | Milestone progress, deadline shifts, completion reflections | Tied to `goal_id` + `goal_milestones` |
| **Working Memory** | `working` | Short-term / Ephemeral | Active workflow scratchpad, temporary session constraints | **Mandatory `expires_at`** (e.g., 24h–7d TTL) |

> [!IMPORTANT]
> **Procedural Memory Boundary:** Procedural memory describes *how the user likes work structured* (e.g., "write concise ADR summaries before coding"). It **never** bypasses `TOOL_MANIFESTS`, `policy.py`, or `ApprovalRequest` gates.

---

## 5. Gemini Integration Design

1. **Preserve `ModelProvider` & Existing 5 Agent Contracts:** `Orchestrator`, `Researcher`, `Strategist`, `Planner`, and `Verifier` keep their existing `extra="forbid"` Pydantic schemas.
2. **Separate Retrieval from Creation:**
   - *Before planning/reasoning:* The backend's deterministic retrieval pipeline fetches owner-scoped, sensitivity-filtered memories and injects them into `build_untrusted_user_prompt(context_data=...)` inside `<untrusted_memory_context>` tags with explicit provenance and confidence labels.
   - *After workflow completion (or explicit curation):* A dedicated **Memory Curator** agent role (invoked via `ModelProvider.generate_structured()`) receives the sanitized workflow summary and outputs a typed `MemoryCurationProposal` (proposed new memories, updates, duplicate/conflict flags, expiration candidates, and relationships).
3. **No Direct DB Write Access:** Gemini / Memory Curator **never** writes to, updates, or deletes PostgreSQL records directly. Every proposal passes through a deterministic **Backend Admission Gate** that enforces sensitivity screening, provenance rules, confidence thresholds, and user-confirmation requirements.
4. **No Hidden Reasoning Storage:** Chain-of-thought is never persisted; only structured outputs, provenance, and sanitized `agent_runs.metadata_json` are stored.

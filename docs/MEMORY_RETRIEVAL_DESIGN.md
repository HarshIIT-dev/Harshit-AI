# PAIOS Phase 5A — Memory Retrieval Architecture

**Status:** Design-Only Specification (Phase 5A)

---

## 1. Retrieval Backend Comparison & Recommendation

| Option | Pros | Cons | Recommendation |
| --- | --- | --- | --- |
| **PostgreSQL 16 Relational + Native FTS (`TSVECTOR` + GIN)** | Zero new extensions or containers; atomic transactions & `CASCADE` deletes; deterministic ranking; fits `postgres:16-alpine` immediately. | Lexical/stemming match only (less effective for pure synonym recall without query expansion). | **RECOMMENDED for Phase 5B–5D** |
| **PostgreSQL + `pgvector`** | Single DB for relational + semantic similarity (`HNSW`/`IVFFlat` index); atomic deletes. | Requires switching Docker image (`pgvector/pgvector:pg16`), embedding API calls/costs, and vector re-indexing on model change. | **Defer to Phase 5D+ optional enhancement** only if FTS recall proves insufficient in evals. |
| **External Vector DB (Qdrant/Pinecone/etc.)** | High-scale ANN search. | Split source of truth, eventual-consistency deletion risk, extra infra/ops burden for a single-user app. | **REJECTED** |

---

## 2. Deterministic Retrieval Pipeline

```mermaid
flowchart LR
    R["1. Request Context (query, project_id, goal_id)"] --> F["2. SQL Filter (user_id, active, not expired, not excluded)"]
    F --> S["3. Hybrid Score (FTS + metadata match + recency + trust)"]
    S --> D["4. Deduplicate & Resolve Superseded Links"]
    D --> B["5. Enforce Context Token Budget (e.g. 1200 tokens max)"]
    B --> L["6. Write memory_access_logs"]
    L --> P["7. Format as <untrusted_memory_context> with Provenance"]
```

### 2.1 Filtering Rules (Mandatory Before Ranking)
1. `user_id = current_user.id`
2. `status = 'active'` (excludes `candidate`, `outdated`, `archived`, `deleted`)
3. `confirmation_status = 'confirmed'` (or user-opted `workflow_derived` with `confidence >= 0.7`)
4. `sensitivity_level != 'excluded'`
5. `expires_at IS NULL OR expires_at > NOW()`

### 2.2 Composite Scoring Formula
$$\text{score} = 0.45 \cdot \text{fts\_rank} + 0.25 \cdot \text{scope\_boost} + 0.15 \cdot \text{trust\_weight} + 0.15 \cdot \text{recency\_decay}$$
- `scope_boost`: `1.0` if `project_id` or `goal_id` matches the active workflow, else `0.0`.
- `trust_weight`: derived from provenance (`user_stated=1.0`, `user_confirmed=0.95`, `workflow_derived=0.70`, `ai_inferred=0.50`).
- `recency_decay`: exponential decay on `COALESCE(last_accessed_at, updated_at)`.

### 2.3 Context Token Budget & Agent Scoping
- **Token Budget:** Cap injected memory block at **1,200 tokens** (configurable, e.g. `MEMORY_MAX_CONTEXT_TOKENS=1200`) and top-`K` items (`K <= 10`).
- **Role Scoping:**
  - `Orchestrator` & `Planner`: receive active `identity_profiles` constraints + top `goal`/`project`/`procedural` memories.
  - `Researcher` & `Strategist`: receive relevant `semantic`, `episodic`, and `project` memories.
  - `Verifier`: receives **only** the current step's expected output, verification criteria, and `execution_records` output (no broad memory injection, preventing memory bias during verification).
- **Untrusted Framing:** Every injected item includes `[id, category, provenance_type, confidence, updated_at]` inside `<untrusted_memory_context>`.

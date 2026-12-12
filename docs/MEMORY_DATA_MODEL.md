# PAIOS Phase 5A — Memory & Identity Data Model Design

**Status:** Phase 5B Implemented (`0006_phase5b_memory_persistence`); `search_vector` (`TSVECTOR` + GIN) deferred to Phase 5D  
**Target Database:** PostgreSQL 16 (with SQLAlchemy 2.x ORM compatibility for isolated SQLite unit tests)

---

## 1. Entity Consolidation & Reuse Analysis

Per [DATA_MODEL.md](DATA_MODEL.md) and `backend/app/db/models.py`, PAIOS already implements `users`, `goals`, `projects`, `tasks`, `audit_events`, and `workflows`. To avoid duplication:

| Candidate Concept | Phase 5 Decision | Rationale |
| --- | --- | --- |
| `UserProfile` | **Implement as `identity_profiles`** | Planned in `DATA_MODEL.md`; provides versioned principles, preferences, constraints, and reserved decisions without bloating `users`. |
| `UserGoal` | **Reuse existing `goals` table** | `goals` already stores `title`, `description`, `category`, `status`, `priority`, `target_date`, `progress`. |
| `GoalMilestone` | **Add `goal_milestones`** | Extends `goals` with granular ordered milestones and completion timestamps. |
| `ProjectContext` | **Add `project_contexts`** | Extends existing `projects` with structured stack, repo/workspace notes, blockers, and next actions. |
| `ProjectDecision` | **Add `project_decisions`** | Tracks project-level architecture/design decisions linked to `projects.id`. |
| `MemoryCategory` | **Enforce via `CHECK` constraint / enum on `memory_items`** | Fixed 6-value taxonomy (`semantic`, `episodic`, `procedural`, `project`, `goal`, `working`); avoids an unnecessary lookup table join. |
| `MemorySource` | **Normalize into columns on `memory_items` + `memory_revisions`** | `provenance_type`, `source_workflow_id`, `source_ref` directly on the record keep queries simple and atomic. |
| `MemoryItem` | **Add `memory_items`** | Core normalized memory record with ownership, category, provenance, confidence, confirmation, sensitivity, status, and TTL. |
| `MemoryRevision` | **Add `memory_revisions`** | Immutable revision history for edits, corrections, conflicts, and rollbacks. |
| `MemoryRelationship` | **Add `memory_relationships`** | Typed directed edges (`supports`, `contradicts`, `supersedes`, `relates_to`, `derived_from`). |
| `MemoryAccessLog` | **Add `memory_access_logs`** | Records *which* memories were retrieved for *which* workflow/request ("why was this retrieved?") without duplicating content. |
| `MemoryFeedback` | **Add `memory_feedback`** | Captures user signals (`correct`, `incorrect`, `outdated`, `not_useful`, `do_not_use`). |

---

## 2. Entity-Relationship Diagram

```mermaid
erDiagram
    users ||--o{ identity_profiles : "has versions"
    users ||--o{ goals : "owns"
    goals ||--o{ goal_milestones : "tracks"
    users ||--o{ projects : "owns"
    projects ||--o| project_contexts : "has context"
    projects ||--o{ project_decisions : "records"
    users ||--o{ memory_items : "owns"
    goals ||--o{ memory_items : "linked"
    projects ||--o{ memory_items : "linked"
    workflows ||--o{ memory_items : "originates"
    memory_items ||--o{ memory_revisions : "has history"
    memory_items ||--o{ memory_relationships : "links"
    memory_items ||--o{ memory_access_logs : "retrieved in"
    memory_items ||--o{ memory_feedback : "receives"
```

---

## 3. Detailed Table Specifications

All tables use **UUID primary keys**, **UTC `DateTime(timezone=True)`** timestamps, explicit **`ForeignKey`** constraints, and **`user_id`** ownership scoping.

### 3.1 `identity_profiles`
- **Purpose:** Versioned user identity policy, bio/skills summary, preferences, hard constraints, and reserved decisions.
- **Columns:**
  - `id` (`UUID`, PK)
  - `user_id` (`UUID`, FK -> `users.id` `ON DELETE CASCADE`, NOT NULL)
  - `version` (`Integer`, NOT NULL)
  - `is_active` (`Boolean`, NOT NULL, default `True`)
  - `preferred_name` (`String(120)`, nullable)
  - `background_summary` (`Text`, NOT NULL, default `""`)
  - `skills_json` (`JSONType`, NOT NULL, default `list`)
  - `principles_json` (`JSONType`, NOT NULL, default `list`)
  - `preferences_json` (`JSONType`, NOT NULL, default `dict`)
  - `constraints_json` (`JSONType`, NOT NULL, default `dict`)
  - `reserved_decisions_json` (`JSONType`, NOT NULL, default `list`)
  - `created_at`, `updated_at` (`DateTime(timezone=True)`, NOT NULL)
- **Constraints & Indexes:** `UniqueConstraint("user_id", "version")`, partial unique index (PostgreSQL) on `(user_id)` where `is_active = true`, `Index("ix_identity_profiles_user_active", "user_id", "is_active")`.
- **Retention:** User-owned; hard-deleted on account deletion or version-pruned by user request.

### 3.2 `goal_milestones`
- **Purpose:** Ordered milestones under existing `goals`.
- **Columns:** `id` (`UUID` PK), `user_id` (`UUID` FK -> `users.id` CASCADE), `goal_id` (`UUID` FK -> `goals.id` CASCADE), `title` (`String(200)`), `status` (`pending|in_progress|completed|skipped`), `target_date` (`Date`, nullable), `completed_at` (`DateTime(timezone=True)`, nullable), `order_index` (`Integer`), `created_at`, `updated_at`.
- **Indexes:** `Index("ix_goal_milestones_goal_order", "goal_id", "order_index")`, `Index("ix_goal_milestones_user", "user_id")`.

### 3.3 `project_contexts` & `project_decisions`
- **`project_contexts`:** `id` (`UUID` PK), `user_id` (`UUID` FK -> `users.id` CASCADE), `project_id` (`UUID` FK -> `projects.id` CASCADE, UNIQUE), `purpose` (`Text`), `tech_stack_json` (`JSONType`), `repo_notes` (`Text`), `blockers_json` (`JSONType`), `next_actions_json` (`JSONType`), `artifacts_json` (`JSONType`), `updated_at`.
- **`project_decisions`:** `id` (`UUID` PK), `user_id` (`UUID` FK -> `users.id` CASCADE), `project_id` (`UUID` FK -> `projects.id` CASCADE), `title` (`String(200)`), `decision` (`Text`), `rationale` (`Text`), `status` (`proposed|accepted|superseded|deprecated`), `source_workflow_id` (`UUID` FK -> `workflows.id` SET NULL, nullable), `decided_at`, `created_at`.
- **Indexes:** `Index("ix_project_decisions_project_status", "project_id", "status")`.

### 3.4 `memory_items`
- **Purpose:** Primary normalized persistent memory store.
- **Columns:**
  - `id` (`UUID`, PK)
  - `user_id` (`UUID`, FK -> `users.id` `ON DELETE CASCADE`, NOT NULL)
  - `category` (`String(32)`, NOT NULL) — `semantic | episodic | procedural | project | goal | working`
  - `title` (`String(200)`, NOT NULL)
  - `content` (`Text`, NOT NULL)
  - `content_hash` (`String(64)`, NOT NULL) — SHA-256 of normalized content for exact deduplication
  - `provenance_type` (`String(32)`, NOT NULL) — `user_stated | user_confirmed | document_derived | workflow_derived | ai_inferred | external_import`
  - `source_workflow_id` (`UUID`, FK -> `workflows.id` `ON DELETE SET NULL`, nullable)
  - `source_ref` (`String(255)`, nullable) — e.g. document ID or step key
  - `project_id` (`UUID`, FK -> `projects.id` `ON DELETE SET NULL`, nullable)
  - `goal_id` (`UUID`, FK -> `goals.id` `ON DELETE SET NULL`, nullable)
  - `confidence` (`Float`, NOT NULL) — `0.0 <= confidence <= 1.0`
  - `confirmation_status` (`String(32)`, NOT NULL) — `confirmed | unconfirmed | rejected`
  - `sensitivity_level` (`String(32)`, NOT NULL, default `'normal'`) — `normal | sensitive_restricted | excluded`
  - `status` (`String(32)`, NOT NULL, default `'active'`) — `candidate | active | outdated | archived | deleted`
  - `current_revision` (`Integer`, NOT NULL, default `1`)
  - `search_vector` (`TSVECTOR` on PostgreSQL, nullable/omitted on SQLite) — generated or trigger-maintained for FTS
  - `last_accessed_at` (`DateTime(timezone=True)`, nullable)
  - `expires_at` (`DateTime(timezone=True)`, nullable) — **required when `category = 'working'`**
  - `created_at`, `updated_at` (`DateTime(timezone=True)`, NOT NULL)
- **Constraints:**
  - `CheckConstraint("confidence >= 0.0 AND confidence <= 1.0")`
  - `CheckConstraint("category != 'working' OR expires_at IS NOT NULL", name="working_memory_requires_ttl")`
  - Category, provenance, confirmation_status, sensitivity_level, and status `CHECK` constraints.
- **Indexes:**
  - `Index("ix_memory_items_user_cat_status", "user_id", "category", "status")`
  - `Index("ix_memory_items_user_hash", "user_id", "content_hash")`
  - `Index("ix_memory_items_expires", "expires_at")`
  - GIN index on `search_vector` (PostgreSQL migration only).

### 3.5 `memory_revisions`
- **Purpose:** Immutable audit & rollback trail for memory content/status changes.
- **Columns:** `id` (`UUID` PK), `memory_id` (`UUID` FK -> `memory_items.id` CASCADE), `user_id` (`UUID` FK -> `users.id` CASCADE), `revision_number` (`Integer`), `content` (`Text`), `confidence` (`Float`), `confirmation_status` (`String(32)`), `change_reason` (`String(255)`), `changed_by` (`String(32)`: `user|system|curator`), `created_at`.
- **Constraints:** `UniqueConstraint("memory_id", "revision_number")`.

### 3.6 `memory_relationships`
- **Purpose:** Explicit graph links between memories.
- **Columns:** `id` (`UUID` PK), `user_id` (`UUID` FK -> `users.id` CASCADE), `source_memory_id` (`UUID` FK -> `memory_items.id` CASCADE), `target_memory_id` (`UUID` FK -> `memory_items.id` CASCADE), `relation_type` (`supports|contradicts|supersedes|relates_to|derived_from`), `created_at`.
- **Constraints:** `CheckConstraint("source_memory_id != target_memory_id")`, `UniqueConstraint("source_memory_id", "target_memory_id", "relation_type")`.

### 3.7 `memory_access_logs` & `memory_feedback`
- **`memory_access_logs`:** `id` (`UUID` PK), `user_id` (`UUID` FK -> `users.id` CASCADE), `memory_id` (`UUID` FK -> `memory_items.id` CASCADE), `workflow_id` (`UUID` FK -> `workflows.id` SET NULL, nullable), `retrieval_score` (`Float`), `retrieval_reason` (`String(255)`), `accessed_at`. (Retention: pruned after 90 days or on memory hard-deletion.)
- **`memory_feedback`:** `id` (`UUID` PK), `user_id` (`UUID` FK -> `users.id` CASCADE), `memory_id` (`UUID` FK -> `memory_items.id` CASCADE), `feedback_type` (`correct|incorrect|outdated|not_useful|do_not_use`), `comment` (`Text`, nullable), `created_at`.

---

## 4. Provenance Trust Hierarchy

| Provenance (`provenance_type`) | Default Confidence | Default Confirmation | Can Auto-Overwrite `user_stated`? |
| --- | --- | --- | --- |
| `user_stated` | `1.0` | `confirmed` | Yes (user edit) |
| `user_confirmed` | `0.95` | `confirmed` | Yes (user confirmed) |
| `document_derived` | `0.75` | `unconfirmed` | **No** (creates conflict flag) |
| `workflow_derived` | `0.70` | `unconfirmed` | **No** |
| `external_import` | `0.65` | `unconfirmed` | **No** |
| `ai_inferred` | `0.50` | `unconfirmed` | **No** |

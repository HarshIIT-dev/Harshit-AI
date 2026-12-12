# PAIOS Phase 5B — Core Identity and Persistent Memory Data Layer

**Date:** 2026-12-11  
**Migration:** `0006_phase5b_memory_persistence` (revises `0005_phase4a_agent_metadata`)  
**Status:** Implemented & verified against SQLite unit tests and live PostgreSQL 16 (`paios_test`)

---

## 1. Implemented Tables (`backend/app/db/models.py`)

1. **`identity_profiles`**: Versioned snapshots (`version >= 1`, `UniqueConstraint("user_id", "version")`, partial unique index `ix_identity_profiles_one_active_per_user` enforcing one active profile per user). Stores `preferred_name`, `background_summary`, `skills_json`, `principles_json`, `preferences_json`, `constraints_json`, `reserved_decisions_json`.
2. **`goal_milestones`**: Extends existing `goals` via composite FK `(goal_id, user_id) -> (goals.id, goals.user_id) ON DELETE CASCADE`. Tracks `title`, `description`, `status` (`pending|in_progress|completed|skipped`), `target_date`, `completed_at`, `position >= 0`.
3. **`project_contexts`**: Extends existing `projects` via composite FK `(project_id, user_id) -> (projects.id, projects.user_id) ON DELETE CASCADE` and `context_version >= 1` optimistic concurrency.
4. **`project_decisions`**: Records project architecture decisions (`proposed|accepted|superseded|deprecated`) with `rationale`, `alternatives_considered_json`, `decided_at`, `source_ref`, and composite FK `(project_id, user_id)`. Never grants execution permissions.
5. **`memory_items`**: Central owner-scoped memory table (`semantic|episodic|procedural|project|goal|working`). Keeps **provenance** (`provenance_type`), **source trust** (`source_trust`: `high|medium|low|untrusted`), and **confidence** (`0.0..1.0`, uncalibrated ordinal score) as separate columns. Enforces `category != 'working' OR expires_at IS NOT NULL`.
6. **`memory_revisions`**: Immutable historical revision log (`UniqueConstraint("memory_id", "revision_number")`, composite FK `(memory_id, user_id) ON DELETE CASCADE`, and SQLAlchemy `before_update` guard raising `ImmutableRevisionError`).
7. **`memory_relationships`**: Directed links (`related_to|derived_from|contradicts|supersedes|belongs_to_project|supports_goal`) with **two composite FKs** `(source_memory_id, user_id)` and `(target_memory_id, user_id)` preventing cross-user links, plus `source_memory_id != target_memory_id` and uniqueness checks.
8. **`memory_access_logs`**: Content-free access log (`retrieval|creation|update|confirmation|archive|deletion|feedback`) with `correlation_id`, optional `workflow_id`, and composite FK `(memory_id, user_id) ON DELETE CASCADE`.
9. **`memory_feedback`**: User feedback (`correct|incorrect|outdated|not_useful|do_not_use`) with composite FK `(memory_id, user_id) ON DELETE CASCADE`. Never auto-mutates `MemoryItem`.

---

## 2. Ownership, Concurrency & Deletion Semantics

- **Database-Level Ownership:** Parent tables `goals`, `projects`, `workflows`, and `memory_items` carry `UniqueConstraint("id", "user_id")` so child tables enforce same-owner references at the PostgreSQL/SQLite FK level.
- **Optimistic Concurrency:** `upsert_identity_profile()`, `upsert_project_context()`, and `update_memory()` enforce `expected_version` / `expected_revision` conditional updates and raise `ConcurrentMemoryUpdateError` on conflict.
- **Deletion Semantics:**
  - `archive_memory()` sets `status = 'archived'` while preserving revision history.
  - `delete_memory_permanently()` deletes the `MemoryItem`, cascading cleanly to `memory_revisions`, `memory_relationships`, `memory_access_logs`, and `memory_feedback`, and writes only a content-free `audit_events` tombstone (`event_type='memory.deleted'`, `metadata={'category': ..., 'permanent': True}`).

---

## 3. Persistence Service (`backend/app/services/memory.py`)

Internal service operations (no public REST APIs in Phase 5B):
- `get_active_identity_profile`, `list_identity_profile_versions`, `upsert_identity_profile`
- `create_goal_milestone`, `list_goal_milestones`
- `upsert_project_context`, `create_project_decision`
- `create_memory`, `get_memory_by_id`, `list_memories`, `update_memory`, `confirm_memory`, `archive_memory`, `delete_memory_permanently`
- `create_memory_relationship`, `record_memory_feedback`

---

## 4. Verification & Known Limitations

- **PostgreSQL 16 (`paios_test`):** `0006_phase5b_memory_persistence` verified via full `base -> head -> base -> head` Alembic cycle, composite FK rejection tests, cascade deletion tests, and concurrent threaded `MemoryItem` & `IdentityProfile` updates (**15 passed** in `tests/integration`).
- **Unit Tests (`tests/backend`):** **71 passed, 1 skipped** (opt-in live Gemini smoke test).
- **Explicitly Deferred (Phases 5C–5E):** Memory Curator agent, automatic extraction/admission, sensitivity regex gate, PostgreSQL FTS (`TSVECTOR` + GIN) retrieval ranking, public `/api/v1/memories` REST APIs, and `MemoryPage.tsx` UI.
- **SQLite vs PostgreSQL Note:** Both dialects support the partial unique index (`sqlite_where` / `postgresql_where`) and composite FKs (`PRAGMA foreign_keys=ON` in tests), though PostgreSQL 16 remains the authoritative production target.

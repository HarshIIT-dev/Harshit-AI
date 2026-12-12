# PAIOS Phase 5B — Independent Persistence Integrity Audit

**Date:** 2026-12-12  
**Scope:** Independent adversarial audit of Phase 5B (`identity_profiles`, `goal_milestones`, `project_contexts`, `project_decisions`, `memory_items`, `memory_revisions`, `memory_relationships`, `memory_access_logs`, `memory_feedback`, `backend/app/services/memory.py`, and migration `0006_phase5b_memory_persistence`).

---

## 1. Mechanisms Inspected
- `backend/app/db/models.py` (`IdentityProfile`, `MemoryItem`, `MemoryRevision`, `MemoryRelationship`, `GoalMilestone`, `ProjectContext`, `ProjectDecision`, `MemoryAccessLog`, `MemoryFeedback`)
- `backend/app/services/memory.py` (`upsert_identity_profile`, `get_active_identity_profile`, `list_identity_profile_versions`, `create_memory`, `update_memory`, `delete_memory_permanently`, etc.)
- `backend/alembic/versions/0006_phase5b_memory_persistence.py`
- `tests/backend/test_phase5b_memory.py` & `tests/integration/test_pg_phase5b_memory.py`

---

## 2. Audit Findings & Severity

### Finding 1 — `MemoryRevision` Immutability Only Enforced at ORM Layer (**High**)
- **Evidence:** `backend/app/db/models.py` relied solely on `@event.listens_for(MemoryRevision, "before_update")`, which intercepts dirty ORM object flushes but **did not block** SQLAlchemy bulk `update(MemoryRevision)` or direct SQL `UPDATE memory_revisions` statements.
- **Fix Implemented (`0007_phase5b_audit_hardening.py`):** Added database-level `BEFORE UPDATE` triggers (`trg_memory_revisions_immutable` + `prevent_memory_revision_update()` on PostgreSQL; `RAISE(ABORT, ...)` on SQLite) while preserving `INSERT` and cascading `DELETE`.

### Finding 2 — Nullable `MemoryItem` Foreign Keys (`project_id`, `goal_id`, `source_workflow_id`) Lacked DB-Level Owner Enforcement (**High**)
- **Evidence:** In `0006_phase5b_memory_persistence.py`, `memory_items.project_id`, `goal_id`, and `source_workflow_id` used single-column FKs (`ON DELETE SET NULL`), relying only on service-level checks in `memory.py`. Direct SQL or raw ORM inserts bypassing `memory.py` could associate User B's memory with User A's project, goal, or workflow.
- **Fix Implemented (`0007_phase5b_audit_hardening.py`):**
  - On **PostgreSQL 16**: Added native column-specific composite FKs `fk_memory_items_project_user`, `fk_memory_items_goal_user`, and `fk_memory_items_workflow_user` referencing `(id, user_id)` with `ON DELETE SET NULL (<col>)` so deleting a parent project/goal/workflow clears only that nullable column without touching `user_id`.
  - On **SQLite**: Added `BEFORE INSERT` and `BEFORE UPDATE` triggers (`trg_memory_items_owner_links_insert`, `trg_memory_items_owner_links_update`) enforcing the same-owner invariant.

### Finding 3 — Identity Profile Versioning (**Confirmed Sound — No Vulnerability**)
- **Verification:** `upsert_identity_profile()` deactivates the prior active row (`is_active = False`) and inserts a new snapshot row (`version = current.version + 1`), protected by `UniqueConstraint("user_id", "version")` and partial unique index `ix_identity_profiles_one_active_per_user`. Historical versions remain intact and retrievable via `list_identity_profile_versions()`. Concurrent updates are serialized/rejected via `ConcurrentMemoryUpdateError`.

---

## 3. Verification Results (Actual Counts)

| Check | Result | Notes |
| --- | --- | --- |
| Backend unit & security tests (`tests/backend`) | **71 passed, 1 skipped** | Includes bulk/raw SQL `MemoryRevision` immutability, historical `IdentityProfile` preservation, and cross-user nullable FK trigger tests on SQLite (`0007_phase5b_audit_hardening`). Live Gemini smoke test skipped without opt-in flag. |
| PostgreSQL 16 integration & concurrency (`tests/integration`) | **16 passed** | Verified against live `PostgreSQL 16.16` (`paios-postgres-dev` on `127.0.0.1:15432`, `paios_test`): full `base -> head -> base -> head` migration (`0007_phase5b_audit_hardening`), catalog inspection (`trg_memory_revisions_immutable`, `fk_memory_items_project_user`, `fk_memory_items_goal_user`, `fk_memory_items_workflow_user`), ORM/bulk/raw SQL revision update blocking, cross-user nullable FK rejection, independent `ON DELETE SET NULL (<col>)` behavior, and concurrent threaded updates. |
| Backend Ruff (`ruff check app ../tests`) | **Passed** | All checks passed after final edit. |
| Backend Mypy (`mypy app`) | **Passed** | 0 issues in 49 source files. |
| Frontend (`typecheck`, `vitest`, `vite build`) | **Passed** | `tsc` 0 errors, `5 passed` Vitest, production bundle built in 1.49s. |

---

## 4. Remaining Limitations & Recommendation

- **Known Limitations:** Working-memory TTL expiration is enforced on reads/edits (`list_memories`, `update_memory`, `confirm_memory`); scheduled background purging of expired rows is not yet implemented (deferred to later worker phases).
- **Recommendation:** **ACCEPT PHASE 5B** — All Phase 5B audit findings are resolved, hardened via migration `0007_phase5b_audit_hardening`, and verified end-to-end against live PostgreSQL 16.16. Ready for human review before beginning Phase 5C.

# PAIOS Phase 6D.1.2 — Final Migration Reversibility Verification

**Audit Date:** 2026-12-15  
**Scope:** Migration `0013_phase6d1_2_cascade` only (`backend/alembic/versions/0013_phase6d1_2_cascade_integrity.py`)  
**PostgreSQL Version:** `PostgreSQL 16.16 on x86_64-pc-linux-musl`  
**Disposable Database:** `paios_mig_0013_audit` *(created fresh on `127.0.0.1:15432` and dropped after verification; `paios` development database untouched)*  
**Verdict:** **PASS**

---

## 1. Step-by-Step Alembic & Catalog Evidence

| Step | Operation | Alembic Revision | `pg_trigger` (`NOT tgisinternal`) | `pg_proc` (`%milestone%`) |
| :--- | :--- | :--- | :--- | :--- |
| **1. Baseline `0012`** | `upgrade 0012_phase6d1_1_remediation` | `0012_phase6d1_1_remediation` | `trg_memory_revisions_immutable` (`False, False`), `trg_task_goal_links_milestone_integrity` (`tgtype=25, False, False`), `trg_tasks_milestone_goal_match` (`tgtype=23, False, False`) | `enforce_link_change_keeps_milestone_valid`, `enforce_task_milestone_goal_match` |
| **2. Upgrade `0013`** | `upgrade 0013_phase6d1_2_cascade` | `0013_phase6d1_2_cascade` | `trg_memory_revisions_immutable` (`False, False`), `trg_projects_goal_milestone_integrity` (`tgtype=25, True, True`), `trg_task_goal_links_milestone_integrity` (`tgtype=29, True, True`), `trg_tasks_milestone_goal_match` (`tgtype=21, True, True`) | `enforce_*` + `trg_fn_links_milestone_deferred`, `trg_fn_projects_milestone_deferred`, `trg_fn_tasks_milestone_deferred`, `validate_task_milestone_invariant` |
| **3. Downgrade `0012`** | `downgrade 0012_phase6d1_1_remediation` | `0012_phase6d1_1_remediation` | **Identical to Step 1** (`assert s_0012_b["triggers"] == s_0012_a["triggers"]`) | **Identical to Step 1** (`assert s_0012_b["procs"] == s_0012_a["procs"]`) |
| **4. Re-upgrade `0013`** | `upgrade 0013_phase6d1_2_cascade` | `0013_phase6d1_2_cascade` | **Identical to Step 2** (`assert s_0013_b["triggers"] == s_0013_a["triggers"]`) | **Identical to Step 2** (`assert s_0013_b["procs"] == s_0013_a["procs"]`) |

- `pg_constraint` on `tasks`, `task_goal_links`, and `projects` remained identical across Steps 1–4 (`assert s_0012_b["constraints"] == s_0012_a["constraints"]` and `s_0013_b["constraints"] == s_0013_a["constraints"]`).
- Execution command: `backend\.venv\Scripts\python.exe "...\scratch\verify_0013_reversibility.py"` -> `MIGRATION_REVERSIBILITY_OK` (exit `0`).

---

## 2. Objects Added & Removed

- **Added on `upgrade` to `0013`:**
  - Functions: `validate_task_milestone_invariant(UUID)`, `trg_fn_tasks_milestone_deferred()`, `trg_fn_links_milestone_deferred()`, `trg_fn_projects_milestone_deferred()`.
  - Deferred constraint triggers (`tgdeferrable=True, tginitdeferred=True`): `trg_tasks_milestone_goal_match`, `trg_task_goal_links_milestone_integrity`, `trg_projects_goal_milestone_integrity`.
- **Removed on `downgrade` to `0012`:**
  - All 3 `0013` deferred constraint triggers and all 4 `0013` functions; `0012` immediate triggers (`trg_tasks_milestone_goal_match`, `trg_task_goal_links_milestone_integrity`) restored cleanly.

---

## 3. Limitations & Verdict

- **Limitation:** SQLite does not support PostgreSQL PL/pgSQL constraint triggers; `0013` is a PostgreSQL-only DDL migration (`if dialect != "postgresql": return`).
- **Verdict:** **PASS** — Migration `0013_phase6d1_2_cascade` is cleanly reversible and idempotently re-applicable.

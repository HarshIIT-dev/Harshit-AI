# PAIOS — Phase 6D.0: API & Frontend Design

**Status:** Design Only (Phase 6D.0 — no routes or UI implemented)

---

## 1. Security & Ownership Rules

- Every endpoint requires `get_current_user` (unauthenticated -> `401`).
- Every state-changing endpoint (`POST`, `PUT`, `PATCH`) enforces session-bound `X-CSRF-Token`.
- All queries and mutations are strictly scoped by `user_id == current_user.id` (`404` on foreign or missing IDs).
- Unknown query parameters and extra request body fields are rejected (`extra="forbid"` -> `422`).
- Approving a plan authorizes **only** the `APPROVED` planning snapshot (`audit_events` logged); it **never** triggers task execution.

---

## 2. Proposed REST Endpoints (`/api/v1/planning`)

| Method & Path | Purpose | Request / Query | Response & Status |
| :--- | :--- | :--- | :--- |
| `GET /api/v1/planning/capacity` | View user capacity settings & today/week workload summary | Optional `target_date` (`YYYY-MM-DD`) | `CapacityWorkloadResponse` (`200`), includes `capacity_configured: bool`, daily/weekly net capacity, fixed commitments, buffer. |
| `PUT /api/v1/planning/capacity` | Configure/update explicit working hours, buffer, commitments | `CapacitySettingsUpdateRequest` (`expected_version`) | `CapacityWorkloadResponse` (`200` / `409` on version conflict). |
| `POST /api/v1/planning/daily` | Generate a Daily plan (`READY_FOR_REVIEW`) | `DailyPlanGenerateRequest` (`plan_date`, `include_ai`, optional `scope_domain`/`scope_goal_id`, `pinned_task_ids`) | `PlanningPlanResponse` (`201`). |
| `POST /api/v1/planning/weekly` | Generate a Weekly plan (`READY_FOR_REVIEW`) | `WeeklyPlanGenerateRequest` (`week_start_date`, `horizon`: `weekly`\|`cross_domain`\|`domain`\|`goal`, `include_ai`, `pinned_task_ids`) | `PlanningPlanResponse` (`201`). |
| `GET /api/v1/planning/plans` | List owner's plans (paginated, filterable by `horizon`, `status`) | `horizon`, `status`, `limit`, `offset` | `PlanningPlanListResponse` (`200`). |
| `GET /api/v1/planning/plans/{plan_id}` | Retrieve a plan + live `is_stale` check (`source_state_hash` diff) | — | `PlanningPlanResponse` (`200` / `404`). |
| `GET /api/v1/planning/plans/{plan_id}/items/{item_id}/explanation` | Retrieve full deterministic factor breakdown & comparison explanation | — | `PlanItemExplanationResponse` (`200` / `404`). |
| `POST /api/v1/planning/plans/{plan_id}/revise` | Generate a new plan version (`plan_version + 1`) preserving valid pins | `PlanReviseRequest` (`include_ai`, `pinned_task_ids`, `unpinned_task_ids`) | `PlanningPlanResponse` (`201` / `404` / `409`). |
| `POST /api/v1/planning/plans/{plan_id}/approve` | Approve `READY_FOR_REVIEW` plan (atomically supersedes prior `APPROVED` plan for same window) | `PlanApproveRequest` (`expected_version`, optional `approval_note`) | `PlanningPlanResponse` (`200` / `409` if stale/expired/version mismatch). |
| `POST /api/v1/planning/plans/{plan_id}/reject` | Reject `READY_FOR_REVIEW` plan | `PlanRejectRequest` (`expected_version`, optional `reason`) | `PlanningPlanResponse` (`200` / `409`). |

---

## 3. Plan Lifecycle State Machine

```
DRAFT -> READY_FOR_REVIEW -> APPROVED -> SUPERSEDED (when newer revision approved)
                         \-> REJECTED
                         \-> EXPIRED (when expires_at <= now, persisted via isolated transaction)
```

- **Stale Plan Detection:** On `GET` and `POST .../approve`, the backend recomputes `current_source_state_hash`. If `current_source_state_hash != plan.source_state_hash`, `is_stale = True` is returned, and `approve` rejects with `409 Conflict ("Plan is stale; revise before approving")` unless the user explicitly generates a fresh revision.
- **Approval Concurrency:** `approve` acquires `SELECT ... FOR UPDATE` on `planning_plans` (filtered by `user_id`), verifies `status == 'READY_FOR_REVIEW'`, `expires_at > now`, `plan_version == expected_version`, transitions any prior `APPROVED` plan for the same `(user_id, horizon, start_date, end_date, scope)` to `SUPERSEDED`, sets `APPROVED`, and writes `record_audit_event(..., event_type="planning_plan.approved")`.

---

## 4. Frontend Design (`PlanningPage.tsx`)

Follows the established layout, CSS tokens, `AbortController` + sequence-guard pattern, and `ConfirmDialog` conventions of `PersonalContextPage.tsx`, `GoalsPage.tsx`, and `DomainsPage.tsx`:

1. **Top Action & Capacity Bar:**
   - Horizon switcher (`Today`, `This Week`, `Cross-Domain`, `By Domain`, `By Goal`) + `Generate Plan` / `Revise Plan` buttons + optional `Include AI Advisory` toggle.
   - **Workload & Capacity Card:** Displays `Configured` vs `Unconfigured (Set Working Hours)` banner, net available hours, committed hours, buffer reserve, scheduled hours, and an explicit **Overcommitment Alert** when `must_do` exceeds capacity.
2. **Plan Review & Approval Banner:**
   - Shows current plan status (`READY_FOR_REVIEW`, `APPROVED`, `SUPERSEDED`, `EXPIRED`, `REJECTED`), `plan_version`, and **Stale Plan Warning** (`"Tasks or deadlines changed since this plan was generated — Revise Plan"`).
   - `Approve Plan` / `Reject Plan` buttons using `ConfirmDialog` (clearly stating: *"Approving saves your planning decision only; no tasks will be executed automatically"*).
3. **Today's Priorities & Weekly Distribution:**
   - Grouped by deterministic buckets (`Must-Do`, `Should-Do`, `Optional`, `Deferred`, `Blocked`) with Goal/Domain tags, Effort (`Xh` or `Estimate missing`), Deadline badge (`Hard` vs `Target` vs `Overdue`), and Pin/Unpin toggle for revisions.
   - Weekly view renders 7 day columns with per-day capacity bars and a **Goal & Domain Distribution** panel highlighting **Neglected Goals**.
4. **Recommendation Explanation Drawer & AI Advisory Panel:**
   - Clicking *"Why this rank?"* opens the deterministic factor breakdown (`deadline_urgency`, `goal_importance`, `blocking_impact`, etc.), rank comparison, and postponement impact.
   - Separate **AI Advisory** panel with explicit `AI-Inferred` badges (never mixed with deterministic facts).

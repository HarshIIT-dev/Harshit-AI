# PAIOS Phase 5A — Memory & Identity API & UI Design

**Status:** Design-Only Specification (Phase 5A — No endpoints implemented yet)  
**Conventions:** `/api/v1/`, cookie session auth (`get_current_user`), `X-CSRF-Token` on all mutating endpoints, owner-scoped (`user_id == current_user.id`), standard `PaginatedResponse` and error envelope.

---

## 1. Proposed REST Endpoints

### 1.1 Identity Profile
| Method | URL | Purpose | Auth & CSRF |
| --- | --- | --- | --- |
| `GET` | `/api/v1/identity` | Get active `identity_profiles` record + version number | Session |
| `PUT` | `/api/v1/identity` | Create a new active version of profile/principles/preferences/constraints | Session + CSRF |
| `GET` | `/api/v1/identity/history` | List prior profile versions (`identity_profiles`) | Session |

### 1.2 Memories
| Method | URL | Request / Query Schema | Response Schema |
| --- | --- | --- | --- |
| `GET` | `/api/v1/memories` | Query: `category?`, `status?`, `confirmation_status?`, `project_id?`, `goal_id?`, `page`, `page_size` | `PaginatedResponse[MemoryItemResponse]` |
| `GET` | `/api/v1/memories/search` | Query: `q`, `category?`, `limit` | `list[MemorySearchHitResponse]` (with `score` + `match_reason`) |
| `POST` | `/api/v1/memories` | `MemoryCreateRequest` (`category`, `title`, `content`, `project_id?`, `goal_id?`, `expires_at?`) -> sets `provenance_type='user_stated'`, `confidence=1.0`, `confirmation_status='confirmed'` | `201 Created` `MemoryItemResponse` |
| `GET` | `/api/v1/memories/{memory_id}` | Path UUID | `MemoryDetailResponse` (includes `revisions`, `relationships`, recent `access_logs`) |
| `PATCH` | `/api/v1/memories/{memory_id}` | `MemoryUpdateRequest` (`title?`, `content?`, `status?`, `change_reason`) -> creates `MemoryRevision` | `MemoryItemResponse` |
| `POST` | `/api/v1/memories/{memory_id}/confirm` | `MemoryConfirmRequest` (`confirm: bool`, `edited_content?`) | `MemoryItemResponse` |
| `POST` | `/api/v1/memories/{memory_id}/archive` | None (reversible soft archive: `status='archived'`) | `MemoryItemResponse` |
| `DELETE` | `/api/v1/memories/{memory_id}` | Hard delete with full cascade (`memory_revisions`, `relationships`, `access_logs`, `feedback`) | `204 No Content` |
| `GET` | `/api/v1/memories/{memory_id}/history` | Path UUID | `list[MemoryRevisionResponse]` |
| `POST` | `/api/v1/memories/{memory_id}/feedback` | `MemoryFeedbackRequest` (`feedback_type`, `comment?`) | `201 Created` `MemoryFeedbackResponse` |

### 1.3 Goals, Milestones & Project Context Extensions
| Method | URL | Purpose |
| --- | --- | --- |
| `GET/POST` | `/api/v1/goals/{goal_id}/milestones` | List or add ordered `goal_milestones` (existing `/api/v1/goals` CRUD preserved) |
| `PATCH/DELETE` | `/api/v1/goals/{goal_id}/milestones/{milestone_id}` | Update or delete a milestone |
| `GET/PUT` | `/api/v1/projects/{project_id}/context` | View or update `project_contexts` (stack, blockers, next actions) |
| `GET/POST` | `/api/v1/projects/{project_id}/decisions` | View or record `project_decisions` |

**Authorization & Error Responses:**
- `401 Unauthorized`: missing/expired session.
- `403 Forbidden`: missing/invalid `X-CSRF-Token` or cross-user `memory_id`/`goal_id`/`project_id` ownership mismatch (`404 Not Found` for non-existent/unowned IDs to avoid enumeration, consistent with existing Phase 1/2 routes).
- `422 Unprocessable Entity`: Pydantic validation error or sensitivity-gate rejection (returns safe reason without echoing secret text).

---

## 2. Frontend Memory & Identity Management UI Requirements

Add a dedicated **Memory** page (`MemoryPage.tsx`) and enhance **Settings / Identity** (`SettingsPage.tsx`):
1. **Tabs / Filters:** Filter by taxonomy (`semantic`, `episodic`, `procedural`, `project`, `goal`, `working`), status (`active`, `candidate` / pending confirmation, `outdated`, `archived`), and full-text search bar.
2. **Badges & Transparency:** Every memory card clearly displays `provenance_type` badge, `confidence` percentage, `confirmation_status`, and `expires_at` (for `working` memory).
3. **Inline User Controls:**
   - **Confirm / Reject** buttons on `unconfirmed` (`candidate`) memories.
   - **Edit** modal creating a tracked revision with optional `change_reason`.
   - **Feedback bar:** `Correct`, `Incorrect`, `Outdated`, `Not Useful`, `Do Not Use`.
   - **Archive** (reversible, distinct icon/label) vs **Delete Permanently** (destructive confirmation modal explaining irreversible cascade).
   - **"Why was this retrieved?"** drawer showing `memory_access_logs` (`workflow_id`, `retrieval_score`, `retrieval_reason`) and `memory_revisions` history.

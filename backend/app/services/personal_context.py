"""Phase 6A Read-Only Personal Context Coordinator (Hybrid Identity + Domain Scopes)."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import correlation_id_ctx
from app.db.models import (
    Goal,
    GoalMilestone,
    MemoryItem,
    MemoryRelationship,
    Project,
    ProjectContext,
    ProjectDecision,
    Task,
    User,
)
from app.schemas.personal_context import (
    ContextContradictionItem,
    ContextDecisionItem,
    ContextGoalItem,
    ContextLimitsMetadata,
    ContextMemoryItem,
    ContextMilestoneItem,
    ContextProjectItem,
    ContextScope,
    ContextTaskItem,
    DomainContextSummary,
    DomainName,
    MissingInformationItem,
    PersonalContextOptions,
    PersonalContextResponse,
    ProvenanceMetadata,
    UnifiedIdentityContext,
)
from app.services.goal_progress import compute_goal_progress
from app.services.memory import MemoryNotFoundError, get_active_identity_profile
from app.services.memory_retrieval import retrieve_relevant_memories

logger = logging.getLogger("paios.personal_context")

ALL_DOMAINS: tuple[DomainName, ...] = (
    "career",
    "learning",
    "projects",
    "personal",
    "unclassified",
)

_GOAL_CATEGORY_TO_DOMAIN: dict[str, DomainName] = {
    "career": "career",
    "work": "career",
    "job": "career",
    "professional": "career",
    "learning": "learning",
    "study": "learning",
    "education": "learning",
    "academic": "learning",
    "research": "learning",
    "projects": "projects",
    "project": "projects",
    "engineering": "projects",
    "technical": "projects",
    "personal": "personal",
    "health": "personal",
    "finance": "personal",
    "life": "personal",
}


def resolve_goal_domain(category: str | None) -> DomainName:
    """Deterministically map Goal.category to a Phase 6 domain or 'unclassified'."""
    normalized = (category or "").strip().lower()
    return _GOAL_CATEGORY_TO_DOMAIN.get(normalized, "unclassified")


def _resolve_selected_domains(scope: ContextScope) -> list[DomainName]:
    if scope == "unified":
        return list(ALL_DOMAINS)
    return [scope]


def _assert_owned_references(
    db: Session,
    *,
    user_id: uuid.UUID,
    options: PersonalContextOptions,
) -> tuple[Goal | None, Project | None, Task | None]:
    """Fail closed if any client-supplied goal_id, project_id, or task_id is foreign or missing."""
    owned_goal: Goal | None = None
    owned_project: Project | None = None
    owned_task: Task | None = None

    if options.goal_id is not None:
        owned_goal = db.scalar(
            select(Goal).where(Goal.id == options.goal_id, Goal.user_id == user_id)
        )
        if owned_goal is None:
            raise MemoryNotFoundError("Goal not found.")

    if options.project_id is not None:
        owned_project = db.scalar(
            select(Project).where(
                Project.id == options.project_id, Project.user_id == user_id
            )
        )
        if owned_project is None:
            raise MemoryNotFoundError("Project not found.")

    if options.task_id is not None:
        owned_task = db.scalar(
            select(Task).where(Task.id == options.task_id, Task.user_id == user_id)
        )
        if owned_task is None:
            raise MemoryNotFoundError("Task not found.")

    return owned_goal, owned_project, owned_task


def _build_identity_layer(db: Session, *, user: User) -> UnifiedIdentityContext:
    profile = get_active_identity_profile(db, user_id=user.id)
    if profile is None:
        return UnifiedIdentityContext(
            configured=False,
            user_id=user.id,
            preferred_name=user.display_name,
            version=None,
            background_summary="",
            skills=[],
            principles=list(user.identity_principles_json or []),
            preferences=dict(user.preferences_json or {}),
            constraints={},
            reserved_decisions=[],
            provenance=ProvenanceMetadata(
                source_entity_type="user",
                source_id=str(user.id),
                provenance_type="user_stated",
                source_trust="high",
                confirmation_state="confirmed",
                confidence=None,
                updated_at=user.updated_at,
                eligibility_reason="FALLBACK_USER_RECORD",
            ),
        )
    return UnifiedIdentityContext(
        configured=True,
        user_id=user.id,
        preferred_name=profile.preferred_name or user.display_name,
        version=profile.version,
        background_summary=profile.background_summary,
        skills=list(profile.skills_json or []),
        principles=list(profile.principles_json or []),
        preferences=dict(profile.preferences_json or {}),
        constraints=dict(profile.constraints_json or {}),
        reserved_decisions=list(profile.reserved_decisions_json or []),
        provenance=ProvenanceMetadata(
            source_entity_type="identity_profile",
            source_id=str(profile.id),
            provenance_type="user_stated",
            source_trust="high",
            confirmation_state="confirmed",
            confidence=None,
            updated_at=profile.updated_at,
            eligibility_reason="ACTIVE_IDENTITY_PROFILE",
        ),
    )


def _recompute_derived_metadata(
    response: PersonalContextResponse,
    *,
    options: PersonalContextOptions,
    selected_domains: list[DomainName],
    goal_domain_map: dict[uuid.UUID, DomainName],
    project_domain_map: dict[uuid.UUID, DomainName],
    recompute_missing_info: bool = True,
) -> None:
    """Recompute contradictions, domain summaries, and missing_information from retained items."""
    retained_mem_ids = {m.id for m in response.relevant_memories}
    response.unresolved_contradictions = [
        c
        for c in response.unresolved_contradictions
        if c.memory_id in retained_mem_ids and c.conflicting_memory_id in retained_mem_ids
    ]

    summaries: list[DomainContextSummary] = []
    for dom in selected_domains:
        g_cnt = sum(1 for g in response.active_goals if g.domain == dom)
        m_cnt = sum(
            1
            for ms in response.relevant_milestones
            if goal_domain_map.get(ms.goal_id) == dom
        )
        p_cnt = sum(1 for p in response.associated_projects if p.domain == dom)
        t_cnt = sum(1 for t in response.relevant_tasks if t.domain == dom)
        d_cnt = sum(
            1
            for d in response.relevant_decisions
            if project_domain_map.get(d.project_id) == dom
        )
        mem_cnt = sum(1 for m in response.relevant_memories if m.domain == dom)
        summaries.append(
            DomainContextSummary(
                domain=dom,
                goal_count=g_cnt,
                milestone_count=m_cnt,
                project_count=p_cnt,
                task_count=t_cnt,
                decision_count=d_cnt,
                memory_count=mem_cnt,
                has_sufficient_context=(g_cnt + p_cnt + t_cnt + mem_cnt) > 0,
            )
        )
    response.domain_summaries = summaries

    if not recompute_missing_info:
        return

    missing_info: list[MissingInformationItem] = []
    scope_domain: DomainName | None = options.scope if options.scope != "unified" else None
    if not response.identity.configured:
        missing_info.append(
            MissingInformationItem(
                area="identity",
                reason=(
                    "No active versioned IdentityProfile configured; "
                    "using fallback User record."
                ),
            )
        )
    if options.include_goals and not response.active_goals:
        missing_info.append(
            MissingInformationItem(
                area="goals",
                domain=scope_domain,
                reason="No active or paused goals found in the requested scope.",
            )
        )
    if options.include_projects and not response.associated_projects:
        missing_info.append(
            MissingInformationItem(
                area="projects",
                domain=scope_domain,
                reason="No active or paused projects found in the requested scope.",
            )
        )
    if options.include_tasks and not response.relevant_tasks:
        missing_info.append(
            MissingInformationItem(
                area="tasks",
                domain=scope_domain,
                reason="No pending or in-progress tasks found in the requested scope.",
            )
        )
    if options.include_memories and not response.relevant_memories:
        missing_info.append(
            MissingInformationItem(
                area="memories",
                domain=scope_domain,
                reason="No confirmed, active, non-expired memories matched the requested scope.",
            )
        )
    response.missing_information = missing_info


def _trim_response_to_byte_budget(
    response: PersonalContextResponse,
    *,
    options: PersonalContextOptions,
    selected_domains: list[DomainName],
    goal_domain_map: dict[uuid.UUID, DomainName],
    project_domain_map: dict[uuid.UUID, DomainName],
    omitted_counts: dict[str, int],
    omission_reasons: list[str],
) -> PersonalContextResponse:
    """Trim response sections to strictly satisfy max_serialized_bytes."""
    budget = response.limits.max_serialized_bytes
    truncated = False

    def _current_size(resp: PersonalContextResponse) -> int:
        return len(resp.model_dump_json().encode("utf-8"))

    # Primary trim order: operational & memory tails, keeping derived metadata synced
    primary_trim_order = (
        "relevant_memories",
        "relevant_decisions",
        "relevant_tasks",
        "relevant_milestones",
        "associated_projects",
        "active_goals",
    )
    secondary_trim_order = (
        "unresolved_contradictions",
        "missing_information",
    )

    def _sync_limits_and_measure() -> int:
        response.limits.omitted_counts = omitted_counts
        response.limits.omission_reasons = omission_reasons
        response.limits.truncated_for_size = truncated
        size = _current_size(response)
        response.limits.serialized_bytes = size
        return _current_size(response)

    while _sync_limits_and_measure() > budget:
        removed_any = False
        for field_name in primary_trim_order:
            seq = getattr(response, field_name)
            if seq:
                seq.pop()
                omitted_counts[field_name] = omitted_counts.get(field_name, 0) + 1
                truncated = True
                if "SERIALIZED_BYTE_BUDGET_EXCEEDED" not in omission_reasons:
                    omission_reasons.append("SERIALIZED_BYTE_BUDGET_EXCEEDED")
                removed_any = True
                _recompute_derived_metadata(
                    response,
                    options=options,
                    selected_domains=selected_domains,
                    goal_domain_map=goal_domain_map,
                    project_domain_map=project_domain_map,
                    recompute_missing_info=True,
                )
                break
        if removed_any:
            continue

        for field_name in secondary_trim_order:
            seq = getattr(response, field_name)
            if seq:
                seq.pop()
                omitted_counts[field_name] = omitted_counts.get(field_name, 0) + 1
                truncated = True
                if "SERIALIZED_BYTE_BUDGET_EXCEEDED" not in omission_reasons:
                    omission_reasons.append("SERIALIZED_BYTE_BUDGET_EXCEEDED")
                removed_any = True
                break
        if not removed_any:
            break

    # Last-resort identity field truncation if identity payload alone exceeds tight budget
    if _sync_limits_and_measure() > budget:
        truncated = True
        if "SERIALIZED_BYTE_BUDGET_EXCEEDED" not in omission_reasons:
            omission_reasons.append("SERIALIZED_BYTE_BUDGET_EXCEEDED")
        if "IDENTITY_FIELDS_TRUNCATED_FOR_BYTE_BUDGET" not in omission_reasons:
            omission_reasons.append("IDENTITY_FIELDS_TRUNCATED_FOR_BYTE_BUDGET")
        for attr in ("reserved_decisions", "constraints", "preferences", "principles", "skills"):
            if _sync_limits_and_measure() <= budget:
                break
            val = getattr(response.identity, attr)
            if val:
                setattr(response.identity, attr, {} if isinstance(val, dict) else [])
                omitted_counts[f"identity.{attr}"] = len(val)
        if _sync_limits_and_measure() > budget and response.identity.background_summary:
            omitted_counts["identity.background_summary"] = 1
            response.identity.background_summary = ""

    _sync_limits_and_measure()
    return response


def build_personal_context(
    db: Session,
    *,
    user: User,
    options: PersonalContextOptions,
) -> PersonalContextResponse:
    """Assemble a read-only, owner-scoped, bounded Personal Context snapshot.

    Never creates, modifies, archives, or deletes records; never executes tools;
    never bypasses Phase 5 memory eligibility or policy rules.
    """
    now = datetime.now(UTC)
    selected_domains = _resolve_selected_domains(options.scope)
    selected_domain_set = set(selected_domains)

    # 1. Fail closed on foreign or non-existent explicit entity references
    owned_goal, owned_project, owned_task = _assert_owned_references(
        db, user_id=user.id, options=options
    )

    # 2. Layer 1: Unified Identity
    identity = _build_identity_layer(db, user=user)

    # 3. Load owner-scoped operational entities deterministically
    all_goals = list(
        db.scalars(
            select(Goal)
            .where(Goal.user_id == user.id, Goal.status.in_(("active", "paused")))
            .order_by(Goal.updated_at.desc(), Goal.id.asc())
        ).all()
    )
    goal_by_id: dict[uuid.UUID, Goal] = {g.id: g for g in all_goals}
    goal_domain_map: dict[uuid.UUID, DomainName] = {
        g.id: resolve_goal_domain(g.category) for g in all_goals
    }

    # If user explicitly supplied a goal_id that isn't active/paused, load it for explicit scope
    if owned_goal is not None and owned_goal.id not in goal_by_id:
        goal_by_id[owned_goal.id] = owned_goal
        goal_domain_map[owned_goal.id] = resolve_goal_domain(owned_goal.category)

    eligible_goals: list[Goal] = []
    for g in all_goals:
        if options.goal_id is not None and g.id != options.goal_id:
            continue
        if goal_domain_map[g.id] in selected_domain_set or (
            options.goal_id is not None and g.id == options.goal_id
        ):
            eligible_goals.append(g)

    all_projects = list(
        db.scalars(
            select(Project)
            .where(Project.user_id == user.id, Project.status.in_(("active", "paused")))
            .order_by(Project.updated_at.desc(), Project.id.asc())
        ).all()
    )
    project_domain_map: dict[uuid.UUID, DomainName] = {}
    for p in all_projects:
        if p.goal_id is not None and p.goal_id in goal_domain_map:
            project_domain_map[p.id] = goal_domain_map[p.goal_id]
        else:
            project_domain_map[p.id] = "projects"

    if owned_project is not None and owned_project.id not in project_domain_map:
        project_domain_map[owned_project.id] = (
            goal_domain_map.get(owned_project.goal_id, "projects")
            if owned_project.goal_id is not None
            else "projects"
        )

    eligible_projects: list[Project] = []
    for p in all_projects:
        if options.project_id is not None and p.id != options.project_id:
            continue
        if options.goal_id is not None and p.goal_id != options.goal_id:
            continue
        if project_domain_map[p.id] in selected_domain_set or (
            options.project_id is not None and p.id == options.project_id
        ):
            eligible_projects.append(p)

    all_tasks = list(
        db.scalars(
            select(Task)
            .where(
                Task.user_id == user.id,
                Task.status.in_(("pending", "in_progress")),
            )
            .order_by(Task.updated_at.desc(), Task.id.asc())
        ).all()
    )
    task_domain_map: dict[uuid.UUID, DomainName] = {}
    task_domain_reason: dict[uuid.UUID, str] = {}
    for t in all_tasks:
        g_dom = goal_domain_map.get(t.goal_id) if t.goal_id is not None else None
        p_dom = project_domain_map.get(t.project_id) if t.project_id is not None else None
        if g_dom is not None and p_dom is not None:
            if g_dom == p_dom:
                task_domain_map[t.id] = g_dom
                task_domain_reason[t.id] = "OPEN_OPERATIONAL_TASK"
            else:
                task_domain_map[t.id] = "unclassified"
                task_domain_reason[t.id] = "CONFLICTING_GOAL_AND_PROJECT_DOMAINS"
        elif g_dom is not None:
            task_domain_map[t.id] = g_dom
            task_domain_reason[t.id] = "OPEN_OPERATIONAL_TASK"
        elif p_dom is not None:
            task_domain_map[t.id] = p_dom
            task_domain_reason[t.id] = "OPEN_OPERATIONAL_TASK"
        else:
            task_domain_map[t.id] = "unclassified"
            task_domain_reason[t.id] = "UNLINKED_OR_AMBIGUOUS_DOMAIN"

    if owned_task is not None and owned_task.id not in task_domain_map:
        task_domain_map[owned_task.id] = "unclassified"
        task_domain_reason[owned_task.id] = "UNLINKED_OR_AMBIGUOUS_DOMAIN"

    eligible_tasks: list[Task] = []
    for t in all_tasks:
        if options.task_id is not None and t.id != options.task_id:
            continue
        if options.project_id is not None and t.project_id != options.project_id:
            continue
        if options.goal_id is not None and t.goal_id != options.goal_id:
            continue
        if task_domain_map[t.id] in selected_domain_set or (
            options.task_id is not None and t.id == options.task_id
        ):
            eligible_tasks.append(t)

    # 4. Bounded selection and omission tracking
    limit = options.max_items
    omitted_counts: dict[str, int] = {}
    omission_reasons: list[str] = []

    selected_goals = eligible_goals[:limit] if options.include_goals else []
    if options.include_goals and len(eligible_goals) > limit:
        omitted_counts["active_goals"] = len(eligible_goals) - limit
        omission_reasons.append("MAX_ITEMS_PER_SECTION")

    selected_projects = eligible_projects[:limit] if options.include_projects else []
    if options.include_projects and len(eligible_projects) > limit:
        omitted_counts["associated_projects"] = len(eligible_projects) - limit
        if "MAX_ITEMS_PER_SECTION" not in omission_reasons:
            omission_reasons.append("MAX_ITEMS_PER_SECTION")

    selected_tasks = eligible_tasks[:limit] if options.include_tasks else []
    if options.include_tasks and len(eligible_tasks) > limit:
        omitted_counts["relevant_tasks"] = len(eligible_tasks) - limit
        if "MAX_ITEMS_PER_SECTION" not in omission_reasons:
            omission_reasons.append("MAX_ITEMS_PER_SECTION")

    # Load milestones for selected goals
    selected_goal_ids = [g.id for g in selected_goals]
    eligible_milestones: list[GoalMilestone] = []
    if selected_goal_ids:
        eligible_milestones = list(
            db.scalars(
                select(GoalMilestone)
                .where(
                    GoalMilestone.user_id == user.id,
                    GoalMilestone.goal_id.in_(selected_goal_ids),
                )
                .order_by(GoalMilestone.position.asc(), GoalMilestone.id.asc())
            ).all()
        )
    selected_milestones = eligible_milestones[:limit]
    if len(eligible_milestones) > limit:
        omitted_counts["relevant_milestones"] = len(eligible_milestones) - limit
        if "MAX_ITEMS_PER_SECTION" not in omission_reasons:
            omission_reasons.append("MAX_ITEMS_PER_SECTION")

    # Load ProjectContext & ProjectDecision for selected projects
    selected_project_ids = [p.id for p in selected_projects]
    project_context_map: dict[uuid.UUID, ProjectContext] = {}
    eligible_decisions: list[ProjectDecision] = []
    if selected_project_ids:
        for pctx in db.scalars(
            select(ProjectContext).where(
                ProjectContext.user_id == user.id,
                ProjectContext.project_id.in_(selected_project_ids),
            )
        ).all():
            project_context_map[pctx.project_id] = pctx

        eligible_decisions = list(
            db.scalars(
                select(ProjectDecision)
                .where(
                    ProjectDecision.user_id == user.id,
                    ProjectDecision.project_id.in_(selected_project_ids),
                    ProjectDecision.status.in_(("proposed", "accepted")),
                )
                .order_by(ProjectDecision.created_at.desc(), ProjectDecision.id.asc())
            ).all()
        )
    selected_decisions = eligible_decisions[:limit]
    if len(eligible_decisions) > limit:
        omitted_counts["relevant_decisions"] = len(eligible_decisions) - limit
        if "MAX_ITEMS_PER_SECTION" not in omission_reasons:
            omission_reasons.append("MAX_ITEMS_PER_SECTION")

    # 5. Layer 3/Memory Integration: Strictly reuse Phase 5D eligibility & retrieval (read-only!)
    selected_memory_items: list[ContextMemoryItem] = []
    contradiction_items: list[ContextContradictionItem] = []

    def _infer_memory_domain(mem: MemoryItem) -> tuple[DomainName, str]:
        g_dom = goal_domain_map.get(mem.goal_id) if mem.goal_id is not None else None
        p_dom = project_domain_map.get(mem.project_id) if mem.project_id is not None else None
        if g_dom is not None and p_dom is not None:
            if g_dom == p_dom:
                return g_dom, "CONFIRMED_ACTIVE_UNEXPIRED"
            return "unclassified", "CONFIRMED_ACTIVE_UNEXPIRED_CONFLICTING_SCOPE"
        if g_dom is not None:
            return g_dom, "CONFIRMED_ACTIVE_UNEXPIRED"
        if p_dom is not None:
            return p_dom, "CONFIRMED_ACTIVE_UNEXPIRED"
        if mem.category == "project":
            return "projects", "CONFIRMED_ACTIVE_UNEXPIRED"
        return "unclassified", "CONFIRMED_ACTIVE_UNEXPIRED_UNLINKED"

    if options.include_memories:
        mem_records: list[tuple[MemoryItem, float | None, list[uuid.UUID]]] = []
        is_primary_domain_scope = (
            options.scope in ("career", "learning", "projects", "personal")
            and options.goal_id is None
            and options.project_id is None
        )
        matching_goal_ids = (
            [gid for gid, dom in goal_domain_map.items() if dom == options.scope]
            if is_primary_domain_scope
            else []
        )
        matching_proj_ids = (
            [pid for pid, dom in project_domain_map.items() if dom == options.scope]
            if is_primary_domain_scope
            else []
        )

        if options.query.strip():
            retrieval = retrieve_relevant_memories(
                db,
                user_id=user.id,
                query=options.query,
                project_id=options.project_id,
                goal_id=options.goal_id,
                domain_goal_ids=matching_goal_ids,
                domain_project_ids=matching_proj_ids,
                include_project_category=(options.scope == "projects"),
                enforce_domain_filter=is_primary_domain_scope,
                limit=min(limit * 2, 50),
                record_access=False,
            )
            for hit in retrieval.hits:
                mem_records.append((hit.item, hit.score, list(hit.conflicting_memory_ids)))
        else:
            stmt = select(MemoryItem).where(
                MemoryItem.user_id == user.id,
                MemoryItem.status == "active",
                MemoryItem.confirmation_status == "confirmed",
                (MemoryItem.expires_at.is_(None)) | (MemoryItem.expires_at > now),
            )
            if options.project_id is not None:
                stmt = stmt.where(MemoryItem.project_id == options.project_id)
            if options.goal_id is not None:
                stmt = stmt.where(MemoryItem.goal_id == options.goal_id)
            if is_primary_domain_scope:
                from typing import Any

                scope_clauses: list[Any] = []
                if matching_goal_ids:
                    scope_clauses.append(MemoryItem.goal_id.in_(matching_goal_ids))
                if matching_proj_ids:
                    scope_clauses.append(MemoryItem.project_id.in_(matching_proj_ids))
                if options.scope == "projects":
                    scope_clauses.append(MemoryItem.category == "project")
                if scope_clauses:
                    from sqlalchemy import or_

                    stmt = stmt.where(or_(*scope_clauses))
                else:
                    stmt = stmt.where(MemoryItem.id.is_(None))
            stmt = stmt.order_by(MemoryItem.updated_at.desc(), MemoryItem.id.asc()).limit(50)
            raw_mems = list(db.scalars(stmt).all())
            raw_ids = [m.id for m in raw_mems]
            c_map: dict[uuid.UUID, list[uuid.UUID]] = {mid: [] for mid in raw_ids}
            if raw_ids:
                for rel in db.scalars(
                    select(MemoryRelationship).where(
                        MemoryRelationship.user_id == user.id,
                        MemoryRelationship.relation_type == "contradicts",
                        (MemoryRelationship.source_memory_id.in_(raw_ids))
                        | (MemoryRelationship.target_memory_id.in_(raw_ids)),
                    )
                ).all():
                    if rel.source_memory_id in c_map:
                        c_map[rel.source_memory_id].append(rel.target_memory_id)
                    if rel.target_memory_id in c_map:
                        c_map[rel.target_memory_id].append(rel.source_memory_id)
            for m in raw_mems:
                mem_records.append((m, None, c_map.get(m.id, [])))

        domain_filtered_mems: list[
            tuple[MemoryItem, float | None, list[uuid.UUID], DomainName, str]
        ] = []
        for mem, score, conflict_ids in mem_records:
            m_domain, m_elig_reason = _infer_memory_domain(mem)
            if (
                options.scope == "unified"
                or m_domain in selected_domain_set
                or (options.project_id is not None and mem.project_id == options.project_id)
                or (options.goal_id is not None and mem.goal_id == options.goal_id)
            ):
                domain_filtered_mems.append((mem, score, conflict_ids, m_domain, m_elig_reason))

        if len(domain_filtered_mems) > limit:
            omitted_counts["relevant_memories"] = len(domain_filtered_mems) - limit
            if "MAX_ITEMS_PER_SECTION" not in omission_reasons:
                omission_reasons.append("MAX_ITEMS_PER_SECTION")

        mem_title_map: dict[uuid.UUID, str] = {
            m.id: m.title for m, _, _, _, _ in domain_filtered_mems
        }
        seen_conflict_pairs: set[tuple[str, str]] = set()
        for mem, score, conflict_ids, m_domain, m_elig_reason in domain_filtered_mems[:limit]:
            selected_memory_items.append(
                ContextMemoryItem(
                    id=mem.id,
                    category=mem.category,
                    title=mem.title,
                    content=mem.content,
                    domain=m_domain,
                    project_id=mem.project_id,
                    goal_id=mem.goal_id,
                    has_conflict=bool(conflict_ids),
                    conflicting_memory_ids=conflict_ids,
                    retrieval_score=score,
                    provenance=ProvenanceMetadata(
                        source_entity_type="memory_item",
                        source_id=str(mem.id),
                        provenance_type=mem.provenance_type,
                        source_trust=mem.source_trust,
                        confirmation_state=mem.confirmation_status,
                        confidence=round(float(mem.confidence), 4),
                        updated_at=mem.updated_at,
                        eligibility_reason=m_elig_reason,
                    ),
                )
            )
            for cid in conflict_ids:
                pair = tuple(sorted((str(mem.id), str(cid))))
                if (pair[0], pair[1]) in seen_conflict_pairs:
                    continue
                seen_conflict_pairs.add((pair[0], pair[1]))
                other_title = mem_title_map.get(cid)
                if other_title is None:
                    other_row = db.scalar(
                        select(MemoryItem).where(
                            MemoryItem.id == cid, MemoryItem.user_id == user.id
                        )
                    )
                    other_title = other_row.title if other_row else "(unavailable)"
                contradiction_items.append(
                    ContextContradictionItem(
                        memory_id=mem.id,
                        conflicting_memory_id=cid,
                        memory_title=mem.title,
                        conflicting_memory_title=other_title,
                    )
                )

    # 6. Serialize typed domain summaries, operational entities, and missing info honestly
    goal_dtos = []
    for g in selected_goals:
        calc = compute_goal_progress(db, user_id=user.id, goal=g)
        goal_dtos.append(
            ContextGoalItem(
                id=g.id,
                title=g.title,
                description=g.description,
                category=g.category,
                domain=goal_domain_map[g.id],
                status=g.status,
                priority=g.priority,
                progress=(
                    int(round(calc.completion_percentage))
                    if calc.measurable and calc.completion_percentage is not None
                    else 0
                ),
                measurable=calc.measurable,
                progress_state=calc.progress_state,
                completion_percentage=calc.completion_percentage,
                target_date=g.target_date,
                provenance=ProvenanceMetadata(
                    source_entity_type="goal",
                    source_id=str(g.id),
                    provenance_type="user_stated",
                    source_trust="high",
                    confirmation_state="confirmed",
                    confidence=None,
                    updated_at=g.updated_at,
                    eligibility_reason="ACTIVE_OR_PAUSED_GOAL",
                ),
            )
        )

    milestone_dtos = [
        ContextMilestoneItem(
            id=ms.id,
            goal_id=ms.goal_id,
            title=ms.title,
            status=ms.status,
            position=ms.position,
            target_date=ms.target_date,
            completed_at=ms.completed_at,
            provenance=ProvenanceMetadata(
                source_entity_type="goal_milestone",
                source_id=str(ms.id),
                provenance_type="user_stated",
                source_trust="high",
                confirmation_state="confirmed",
                confidence=None,
                updated_at=ms.updated_at,
                eligibility_reason="OWNED_GOAL_MILESTONE",
            ),
        )
        for ms in selected_milestones
    ]

    project_dtos = []
    for p in selected_projects:
        proj_ctx = project_context_map.get(p.id)
        project_dtos.append(
            ContextProjectItem(
                id=p.id,
                name=p.name,
                description=p.description,
                goal_id=p.goal_id,
                domain=project_domain_map[p.id],
                status=p.status,
                priority=p.priority,
                start_date=p.start_date,
                target_date=p.target_date,
                architecture_summary=proj_ctx.architecture_summary if proj_ctx else None,
                technology_stack=list(proj_ctx.technology_stack_json or []) if proj_ctx else [],
                current_blockers=list(proj_ctx.current_blockers_json or []) if proj_ctx else [],
                next_actions=list(proj_ctx.next_actions_json or []) if proj_ctx else [],
                provenance=ProvenanceMetadata(
                    source_entity_type="project",
                    source_id=str(p.id),
                    provenance_type="user_stated",
                    source_trust="high",
                    confirmation_state="confirmed",
                    confidence=None,
                    updated_at=p.updated_at,
                    eligibility_reason="ACTIVE_OR_PAUSED_PROJECT",
                ),
            )
        )

    decision_dtos = [
        ContextDecisionItem(
            id=d.id,
            project_id=d.project_id,
            title=d.title,
            description=d.description,
            rationale=d.rationale,
            status=d.status,
            decided_at=d.decided_at,
            source_ref=d.source_ref,
            provenance=ProvenanceMetadata(
                source_entity_type="project_decision",
                source_id=str(d.id),
                provenance_type="user_confirmed" if d.status == "accepted" else "workflow_derived",
                source_trust="high" if d.status == "accepted" else "medium",
                confirmation_state="confirmed" if d.status == "accepted" else "unconfirmed",
                confidence=None,
                updated_at=d.created_at,
                eligibility_reason="PROJECT_DECISION_RECORD",
            ),
        )
        for d in selected_decisions
    ]

    task_dtos = [
        ContextTaskItem(
            id=t.id,
            title=t.title,
            description=t.description,
            status=t.status,
            priority=t.priority,
            project_id=t.project_id,
            goal_id=t.goal_id,
            domain=task_domain_map[t.id],
            due_date=t.due_date,
            completed_at=t.completed_at,
            provenance=ProvenanceMetadata(
                source_entity_type="task",
                source_id=str(t.id),
                provenance_type="user_stated",
                source_trust="high",
                confirmation_state="confirmed",
                confidence=None,
                updated_at=t.updated_at,
                eligibility_reason=task_domain_reason.get(t.id, "OPEN_OPERATIONAL_TASK"),
            ),
        )
        for t in selected_tasks
    ]

    response = PersonalContextResponse(
        generated_at=now,
        requested_scope=options.scope,
        selected_domains=selected_domains,
        identity=identity,
        domain_summaries=[],
        active_goals=goal_dtos,
        relevant_milestones=milestone_dtos,
        associated_projects=project_dtos,
        relevant_decisions=decision_dtos,
        relevant_tasks=task_dtos,
        relevant_memories=selected_memory_items,
        missing_information=[],
        unresolved_contradictions=contradiction_items,
        limits=ContextLimitsMetadata(
            max_items_per_section=limit,
            max_serialized_bytes=options.max_serialized_bytes,
            serialized_bytes=0,
            omitted_counts=omitted_counts,
            omission_reasons=omission_reasons,
            truncated_for_size=False,
        ),
    )
    _recompute_derived_metadata(
        response,
        options=options,
        selected_domains=selected_domains,
        goal_domain_map=goal_domain_map,
        project_domain_map=project_domain_map,
        recompute_missing_info=True,
    )
    final_response = _trim_response_to_byte_budget(
        response,
        options=options,
        selected_domains=selected_domains,
        goal_domain_map=goal_domain_map,
        project_domain_map=project_domain_map,
        omitted_counts=omitted_counts,
        omission_reasons=omission_reasons,
    )

    logger.info(
        "Personal context snapshot assembled",
        extra={
            "correlation_id": correlation_id_ctx.get(),
            "scope": options.scope,
            "goal_count": len(final_response.active_goals),
            "project_count": len(final_response.associated_projects),
            "task_count": len(final_response.relevant_tasks),
            "memory_count": len(final_response.relevant_memories),
            "serialized_bytes": final_response.limits.serialized_bytes,
        },
    )
    return final_response

"""Read-only owner-scoped PlanningContext builder for Phase 6D.1."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    Goal,
    GoalMilestone,
    PlanningCapacitySettings,
    Project,
    Task,
    TaskGoalLink,
    User,
)
from app.schemas.domains import PrimaryDomain
from app.schemas.personal_context import DomainName, PersonalContextOptions
from app.schemas.planning import (
    CapacitySettingsState,
    MissingInformationEntry,
    PlanningHorizon,
    TaskRole,
    validate_effort_hours,
)
from app.services.goal_progress import compute_goal_health, get_milestone_dependency_graph
from app.services.personal_context import build_personal_context


class PlanningValidationError(ValueError):
    """Raised when task/goal/milestone/capacity validation fails."""


@dataclass(frozen=True)
class PlanningTaskRecord:
    """Normalized read-only task snapshot for deterministic scoring and scheduling."""

    task_id: uuid.UUID
    title: str
    status: str
    priority: str
    due_date: datetime | None
    is_hard_deadline: bool
    estimated_effort_hours: float | None
    parallel_prep_allowed: bool
    primary_goal_id: uuid.UUID | None
    linked_goal_ids: tuple[uuid.UUID, ...]
    project_id: uuid.UUID | None
    milestone_id: uuid.UUID | None
    domain: DomainName
    created_at: datetime
    updated_at: datetime
    task_role: TaskRole = "milestone_execution"
    milestone_status: str | None = None
    milestone_target_date: date | None = None
    unmet_prereq_titles: tuple[str, ...] = ()
    has_dependency_cycle: bool = False
    downstream_unblocked_count: int = 0
    invalid_milestone_reason: str | None = None


@dataclass(frozen=True)
class PlanningGoalRecord:
    """Normalized read-only goal snapshot for priority, health, and neglect evaluation."""

    goal_id: uuid.UUID
    title: str
    status: str
    priority: str
    target_date: date | None
    domain: DomainName
    version: int
    health_status: str
    days_since_activity: int | None


@dataclass(frozen=True)
class PlanningContext:
    """Complete read-only, owner-scoped planning context with canonical state hash."""

    user_id: uuid.UUID
    horizon: PlanningHorizon
    start_date: date
    end_date: date
    scope_domain: PrimaryDomain | None
    scope_goal_id: uuid.UUID | None
    reference_now: datetime
    capacity: CapacitySettingsState
    goals: dict[uuid.UUID, PlanningGoalRecord] = field(default_factory=dict)
    tasks: list[PlanningTaskRecord] = field(default_factory=list)
    missing_information: list[MissingInformationEntry] = field(default_factory=list)
    source_state_hash: str = ""


def validate_task_associations(
    db: Session,
    *,
    user_id: uuid.UUID,
    goal_id: uuid.UUID | None,
    project_id: uuid.UUID | None,
    milestone_id: uuid.UUID | None,
    extra_goal_ids: list[uuid.UUID] | None = None,
    estimated_effort_hours: float | None = None,
) -> None:
    """Validate owner-scoped task associations, effort bounds, and milestone-goal consistency."""
    validate_effort_hours(estimated_effort_hours)

    associated_goal_ids: set[uuid.UUID] = set()
    if goal_id is not None:
        owned_goal = db.scalar(
            select(Goal.id).where(Goal.id == goal_id, Goal.user_id == user_id)
        )
        if owned_goal is None:
            raise PlanningValidationError("Goal not found for authenticated user.")
        associated_goal_ids.add(goal_id)

    if project_id is not None:
        proj = db.scalar(
            select(Project).where(Project.id == project_id, Project.user_id == user_id)
        )
        if proj is None:
            raise PlanningValidationError("Project not found for authenticated user.")
        if proj.goal_id is not None:
            associated_goal_ids.add(proj.goal_id)

    for gid in extra_goal_ids or []:
        owned_extra = db.scalar(select(Goal.id).where(Goal.id == gid, Goal.user_id == user_id))
        if owned_extra is None:
            raise PlanningValidationError("Linked goal not found for authenticated user.")
        associated_goal_ids.add(gid)

    if milestone_id is not None:
        ms = db.scalar(
            select(GoalMilestone).where(
                GoalMilestone.id == milestone_id, GoalMilestone.user_id == user_id
            )
        )
        if ms is None:
            raise PlanningValidationError("Milestone not found for authenticated user.")
        if not associated_goal_ids or ms.goal_id not in associated_goal_ids:
            raise PlanningValidationError(
                "Milestone does not belong to any goal associated with this task."
            )


def _iso_utc(dt: datetime) -> str:
    """Normalize datetime to UTC ISO-8601 string for deterministic hashing."""
    normalized = dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    return normalized.isoformat()


def _compute_source_state_hash(
    *,
    horizon: PlanningHorizon,
    start_date: date,
    end_date: date,
    scope_domain: PrimaryDomain | None,
    scope_goal_id: uuid.UUID | None,
    capacity: CapacitySettingsState,
    goals: list[Goal],
    projects: list[Project],
    tasks: list[Task],
    task_goal_links: list[TaskGoalLink],
    milestones: list[GoalMilestone],
    dep_edges: list[tuple[str, str]],
) -> str:
    """Compute canonical SHA-256 hash over all planning-relevant persisted state.

    Excludes irrelevant volatile metadata such as MemoryAccessLog or AuditEvent rows.
    """
    payload: dict[str, Any] = {
        "horizon": horizon,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "scope_domain": scope_domain,
        "scope_goal_id": str(scope_goal_id) if scope_goal_id else None,
        "capacity": {
            "configured": capacity.capacity_configured,
            "version": capacity.version,
            "timezone": capacity.timezone,
            "weekday": capacity.weekday_capacity_hours,
            "weekend": capacity.weekend_capacity_hours,
            "weekly": capacity.weekly_capacity_hours,
            "buffer": capacity.buffer_ratio,
            "domain_share": capacity.max_domain_share_ratio,
            "commitments": sorted(capacity.existing_commitments_hours_per_day.items()),
            "days_off": sorted(capacity.day_off_dates),
        },
        "goals": [
            {
                "id": str(g.id),
                "title": g.title,
                "version": g.version,
                "status": g.status,
                "priority": g.priority,
                "target_date": g.target_date.isoformat() if g.target_date else None,
                "category": g.category,
                "updated_at": _iso_utc(g.updated_at),
            }
            for g in sorted(goals, key=lambda x: str(x.id))
        ],
        "projects": [
            {
                "id": str(p.id),
                "name": p.name,
                "goal_id": str(p.goal_id) if p.goal_id else None,
                "status": p.status,
                "priority": p.priority,
            }
            for p in sorted(projects, key=lambda x: str(x.id))
        ],
        "tasks": [
            {
                "id": str(t.id),
                "title": t.title,
                "description": t.description,
                "status": t.status,
                "priority": t.priority,
                "goal_id": str(t.goal_id) if t.goal_id else None,
                "project_id": str(t.project_id) if t.project_id else None,
                "milestone_id": str(t.milestone_id) if t.milestone_id else None,
                "due_date": _iso_utc(t.due_date) if t.due_date else None,
                "is_hard_deadline": t.is_hard_deadline,
                "effort": t.estimated_effort_hours,
                "parallel_prep": t.parallel_prep_allowed,
                "task_role": t.task_role,
                "created_at": _iso_utc(t.created_at),
            }
            for t in sorted(tasks, key=lambda x: str(x.id))
        ],
        "task_goal_links": [
            {
                "task_id": str(lnk.task_id),
                "goal_id": str(lnk.goal_id),
                "weight": lnk.contribution_weight,
            }
            for lnk in sorted(task_goal_links, key=lambda x: (str(x.task_id), str(x.goal_id)))
        ],
        "milestones": [
            {
                "id": str(m.id),
                "goal_id": str(m.goal_id),
                "title": m.title,
                "status": m.status,
                "weight": m.weight,
                "evidence_status": m.evidence_status,
                "target_date": m.target_date.isoformat() if m.target_date else None,
            }
            for m in sorted(milestones, key=lambda x: str(x.id))
        ],
        "dependencies": sorted(dep_edges),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_planning_context(
    db: Session,
    *,
    user: User,
    horizon: PlanningHorizon,
    start_date: date,
    end_date: date,
    scope_domain: PrimaryDomain | None = None,
    scope_goal_id: uuid.UUID | None = None,
    reference_now: datetime | None = None,
) -> PlanningContext:
    """Build a strictly read-only, owner-scoped PlanningContext reusing Phase 6A-6C services."""
    if end_date < start_date:
        raise PlanningValidationError("end_date must be >= start_date.")
    if horizon == "domain" and scope_domain is None:
        raise PlanningValidationError("scope_domain is required when horizon='domain'.")
    if horizon == "goal" and scope_goal_id is None:
        raise PlanningValidationError("scope_goal_id is required when horizon='goal'.")

    now = reference_now or datetime.now(UTC)

    # Reuse Phase 6A PersonalContextCoordinator for domain classification & ownership checks
    pctx = build_personal_context(
        db,
        user=user,
        options=PersonalContextOptions(
            scope=scope_domain if scope_domain is not None else "unified",
            goal_id=scope_goal_id,
            include_memories=False,
            max_items=25,
        ),
    )

    # Load explicit capacity settings (never invent working hours)
    cap_row = db.scalar(
        select(PlanningCapacitySettings).where(PlanningCapacitySettings.user_id == user.id)
    )
    missing_info: list[MissingInformationEntry] = []
    if cap_row is None or (
        cap_row.weekday_capacity_hours is None
        and cap_row.weekend_capacity_hours is None
        and cap_row.weekly_capacity_hours is None
    ):
        capacity_state = CapacitySettingsState(
            capacity_configured=False,
            timezone=cap_row.timezone if cap_row else "UTC",
            weekday_capacity_hours=cap_row.weekday_capacity_hours if cap_row else None,
            weekend_capacity_hours=cap_row.weekend_capacity_hours if cap_row else None,
            weekly_capacity_hours=cap_row.weekly_capacity_hours if cap_row else None,
            buffer_ratio=cap_row.buffer_ratio if cap_row else 0.15,
            max_domain_share_ratio=cap_row.max_domain_share_ratio if cap_row else 0.60,
            existing_commitments_hours_per_day=(
                dict(cap_row.existing_commitments_hours_per_day) if cap_row else {}
            ),
            day_off_dates=list(cap_row.day_off_dates_json) if cap_row else [],
            version=cap_row.version if cap_row else None,
        )
        missing_info.append(
            MissingInformationEntry(
                code="CAPACITY_NOT_CONFIGURED",
                entity_type="capacity",
                entity_id=None,
                title="Working capacity not configured",
                reason=(
                    "User availability and working hours are not configured. "
                    "PAIOS will not invent a schedule."
                ),
            )
        )
    else:
        capacity_state = CapacitySettingsState(
            capacity_configured=True,
            timezone=cap_row.timezone,
            weekday_capacity_hours=cap_row.weekday_capacity_hours,
            weekend_capacity_hours=cap_row.weekend_capacity_hours,
            weekly_capacity_hours=cap_row.weekly_capacity_hours,
            buffer_ratio=cap_row.buffer_ratio,
            max_domain_share_ratio=cap_row.max_domain_share_ratio,
            existing_commitments_hours_per_day=dict(cap_row.existing_commitments_hours_per_day),
            day_off_dates=list(cap_row.day_off_dates_json),
            version=cap_row.version,
        )

    # Load owner-scoped operational records
    all_goals = list(
        db.scalars(select(Goal).where(Goal.user_id == user.id, Goal.status == "active")).all()
    )
    all_projects = list(db.scalars(select(Project).where(Project.user_id == user.id)).all())
    active_tasks = list(
        db.scalars(
            select(Task).where(
                Task.user_id == user.id, Task.status.in_(("pending", "in_progress"))
            )
        ).all()
    )
    task_links = list(
        db.scalars(select(TaskGoalLink).where(TaskGoalLink.user_id == user.id)).all()
    )
    all_milestones = list(
        db.scalars(select(GoalMilestone).where(GoalMilestone.user_id == user.id)).all()
    )

    goal_domain_lookup: dict[uuid.UUID, DomainName] = {g.id: g.domain for g in pctx.active_goals}
    project_map: dict[uuid.UUID, Project] = {p.id: p for p in all_projects}
    milestone_map: dict[uuid.UUID, GoalMilestone] = {m.id: m for m in all_milestones}

    # Build Phase 6B goal health & dependency graphs
    goal_records: dict[uuid.UUID, PlanningGoalRecord] = {}
    dep_graphs: dict[uuid.UUID, Any] = {}
    dep_edges_for_hash: list[tuple[str, str]] = []
    for g in all_goals:
        health = compute_goal_health(db, user_id=user.id, goal=g, today=now.date())
        dep_graph = get_milestone_dependency_graph(db, user_id=user.id, goal_id=g.id)
        dep_graphs[g.id] = dep_graph
        for edge in dep_graph.edges:
            dep_edges_for_hash.append((str(edge.milestone_id), str(edge.depends_on_milestone_id)))
        upd = g.updated_at if g.updated_at.tzinfo else g.updated_at.replace(tzinfo=UTC)
        days_idle = max(0, (now - upd).days)
        goal_records[g.id] = PlanningGoalRecord(
            goal_id=g.id,
            title=g.title,
            status=g.status,
            priority=g.priority,
            target_date=g.target_date,
            domain=goal_domain_lookup.get(g.id, "unclassified"),
            version=g.version,
            health_status=health.health_state,
            days_since_activity=days_idle,
        )

    # Map extra task->goal links deterministically
    extra_links_by_task: dict[uuid.UUID, list[uuid.UUID]] = {}
    for lnk in sorted(task_links, key=lambda x: str(x.goal_id)):
        extra_links_by_task.setdefault(lnk.task_id, []).append(lnk.goal_id)

    # Map task domain via Phase 6A PersonalContext items where available, else fallback
    pctx_task_domains: dict[uuid.UUID, DomainName] = {t.id: t.domain for t in pctx.relevant_tasks}

    task_records: list[PlanningTaskRecord] = []
    for t in active_tasks:
        proj = project_map.get(t.project_id) if t.project_id else None
        if proj is not None and proj.status in ("archived", "completed"):
            continue

        # Collect all goal IDs associated with this task (preserving Task.goal_id as primary)
        linked_ids: list[uuid.UUID] = []
        if t.goal_id is not None and t.goal_id in goal_records:
            linked_ids.append(t.goal_id)
        if (
            proj is not None
            and proj.goal_id is not None
            and proj.goal_id in goal_records
            and proj.goal_id not in linked_ids
        ):
            linked_ids.append(proj.goal_id)
        for gid in extra_links_by_task.get(t.id, []):
            if gid in goal_records and gid not in linked_ids:
                linked_ids.append(gid)

        # Scope filters for goal / domain horizons
        if scope_goal_id is not None and scope_goal_id not in linked_ids:
            continue

        task_domain: DomainName = pctx_task_domains.get(t.id, "unclassified")
        if task_domain == "unclassified" and linked_ids:
            doms = {goal_records[gid].domain for gid in linked_ids if gid in goal_records}
            doms.discard("unclassified")
            if len(doms) == 1:
                task_domain = next(iter(doms))

        if scope_domain is not None and task_domain != scope_domain:
            continue

        # Validate milestone_id consistency & dependency readiness
        ms_status: str | None = None
        ms_target: date | None = None
        unmet_prereqs: list[str] = []
        has_cycle = False
        downstream_count = 0
        invalid_ms_reason: str | None = None

        if t.milestone_id is not None:
            ms = milestone_map.get(t.milestone_id)
            if ms is None:
                invalid_ms_reason = "MILESTONE_NOT_FOUND"
            elif ms.goal_id not in linked_ids:
                invalid_ms_reason = "INVALID_CROSS_GOAL_MILESTONE"
                missing_info.append(
                    MissingInformationEntry(
                        code="INVALID_CROSS_GOAL_MILESTONE",
                        entity_type="task",
                        entity_id=str(t.id),
                        title=t.title,
                        reason=(
                            "Task references a milestone that does not belong to any of its "
                            "associated goals."
                        ),
                    )
                )
            else:
                ms_status = ms.status
                ms_target = ms.target_date
                graph = dep_graphs.get(ms.goal_id)
                if graph is not None:
                    has_cycle = graph.has_cycle
                    for edge in graph.edges:
                        if edge.milestone_id == ms.id:
                            prereq = milestone_map.get(edge.depends_on_milestone_id)
                            if prereq is not None and prereq.status != "completed":
                                unmet_prereqs.append(prereq.title)
                        if edge.depends_on_milestone_id == ms.id:
                            downstream_count += 1

        if t.estimated_effort_hours is None:
            missing_info.append(
                MissingInformationEntry(
                    code="MISSING_EFFORT_ESTIMATE",
                    entity_type="task",
                    entity_id=str(t.id),
                    title=t.title,
                    reason="Task has no confirmed effort estimate and cannot be scheduled.",
                )
            )

        task_records.append(
            PlanningTaskRecord(
                task_id=t.id,
                title=t.title,
                status=t.status,
                priority=t.priority,
                due_date=t.due_date,
                is_hard_deadline=t.is_hard_deadline,
                estimated_effort_hours=t.estimated_effort_hours,
                parallel_prep_allowed=t.parallel_prep_allowed,
                primary_goal_id=t.goal_id,
                linked_goal_ids=tuple(linked_ids),
                project_id=t.project_id,
                milestone_id=t.milestone_id,
                domain=task_domain,
                created_at=t.created_at,
                updated_at=t.updated_at,
                task_role="preparatory" if t.task_role == "preparatory" else "milestone_execution",
                milestone_status=ms_status,
                milestone_target_date=ms_target,
                unmet_prereq_titles=tuple(sorted(unmet_prereqs)),
                has_dependency_cycle=has_cycle,
                downstream_unblocked_count=downstream_count,
                invalid_milestone_reason=invalid_ms_reason,
            )
        )

    state_hash = _compute_source_state_hash(
        horizon=horizon,
        start_date=start_date,
        end_date=end_date,
        scope_domain=scope_domain,
        scope_goal_id=scope_goal_id,
        capacity=capacity_state,
        goals=all_goals,
        projects=all_projects,
        tasks=active_tasks,
        task_goal_links=task_links,
        milestones=all_milestones,
        dep_edges=dep_edges_for_hash,
    )

    return PlanningContext(
        user_id=user.id,
        horizon=horizon,
        start_date=start_date,
        end_date=end_date,
        scope_domain=scope_domain,
        scope_goal_id=scope_goal_id,
        reference_now=now,
        capacity=capacity_state,
        goals=goal_records,
        tasks=task_records,
        missing_information=missing_info,
        source_state_hash=state_hash,
    )

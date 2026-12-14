"""Deterministic Phase 6B Milestone Dependency Graph, Progress & Health Intelligence."""

from __future__ import annotations

import uuid
from collections import deque
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Goal, GoalMilestone, GoalMilestoneDependency
from app.schemas.goal_intelligence import (
    GoalHealthResponse,
    GoalHealthState,
    GoalMilestoneDetailResponse,
    GoalProgressResponse,
    MilestoneDependencyEdge,
    MilestoneDependencyGraphResponse,
)
from app.schemas.goals import GoalResponse


class DependencyValidationError(ValueError):
    """Raised when milestone dependencies have cycles, self-edges, duplicates, or missing nodes."""


def validate_dependency_dag(
    *,
    node_ids: list[str],
    edges: list[tuple[str, str]],
) -> list[str]:
    """Deterministically validate a directed acyclic dependency graph (Kahn's topological sort).

    Each edge is (milestone_id, depends_on_milestone_id) meaning milestone_id requires
    depends_on_milestone_id to finish first. Returns topological order (prerequisites first).
    """
    node_set = set(node_ids)
    if len(node_set) != len(node_ids):
        raise DependencyValidationError("Duplicate milestone identifiers detected.")

    seen_edges: set[tuple[str, str]] = set()
    in_degree: dict[str, int] = {nid: 0 for nid in node_ids}
    dependents: dict[str, list[str]] = {nid: [] for nid in node_ids}

    for node_id, prereq_id in edges:
        if node_id not in node_set or prereq_id not in node_set:
            raise DependencyValidationError(
                f"Dependency references unknown milestone ('{node_id}' -> '{prereq_id}')."
            )
        if node_id == prereq_id:
            raise DependencyValidationError(
                f"Self-dependency is forbidden on milestone '{node_id}'."
            )
        if (node_id, prereq_id) in seen_edges:
            raise DependencyValidationError(
                f"Duplicate dependency ('{node_id}' -> '{prereq_id}') is forbidden."
            )
        seen_edges.add((node_id, prereq_id))
        dependents[prereq_id].append(node_id)
        in_degree[node_id] += 1

    queue: deque[str] = deque(nid for nid in node_ids if in_degree[nid] == 0)
    topo_order: list[str] = []

    while queue:
        curr = queue.popleft()
        topo_order.append(curr)
        for nxt in dependents[curr]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if len(topo_order) != len(node_ids):
        raise DependencyValidationError("Circular dependency detected in milestone graph.")

    return topo_order


def get_milestone_dependency_graph(
    db: Session,
    *,
    user_id: uuid.UUID,
    goal_id: uuid.UUID,
) -> MilestoneDependencyGraphResponse:
    """Return owner-scoped milestones, dependency edges, and topological order for a goal."""
    milestones = list(
        db.scalars(
            select(GoalMilestone)
            .where(GoalMilestone.user_id == user_id, GoalMilestone.goal_id == goal_id)
            .order_by(GoalMilestone.position.asc(), GoalMilestone.created_at.asc())
        ).all()
    )
    edges = list(
        db.scalars(
            select(GoalMilestoneDependency)
            .where(
                GoalMilestoneDependency.user_id == user_id,
                GoalMilestoneDependency.goal_id == goal_id,
            )
            .order_by(GoalMilestoneDependency.created_at.asc())
        ).all()
    )

    deps_by_milestone: dict[uuid.UUID, list[uuid.UUID]] = {m.id: [] for m in milestones}
    for edge in edges:
        if edge.milestone_id in deps_by_milestone:
            deps_by_milestone[edge.milestone_id].append(edge.depends_on_milestone_id)

    node_ids = [str(m.id) for m in milestones]
    edge_pairs = [(str(e.milestone_id), str(e.depends_on_milestone_id)) for e in edges]
    has_cycle = False
    try:
        topo_strs = validate_dependency_dag(node_ids=node_ids, edges=edge_pairs)
        topo_order = [uuid.UUID(s) for s in topo_strs]
    except DependencyValidationError:
        has_cycle = True
        topo_order = []

    milestone_dtos = [
        GoalMilestoneDetailResponse(
            id=m.id,
            goal_id=m.goal_id,
            parent_milestone_id=m.parent_milestone_id,
            title=m.title,
            description=m.description,
            status=m.status,  # type: ignore[arg-type]
            weight=float(m.weight),
            success_criteria_json=list(m.success_criteria_json or []),
            evidence_status=m.evidence_status,  # type: ignore[arg-type]
            evidence_json=list(m.evidence_json or []),
            estimated_effort_hours=m.estimated_effort_hours,
            provenance_type=m.provenance_type,
            target_date=m.target_date,
            completed_at=m.completed_at,
            position=m.position,
            depends_on_milestone_ids=deps_by_milestone.get(m.id, []),
        )
        for m in milestones
    ]
    edge_dtos = [
        MilestoneDependencyEdge(
            id=e.id,
            milestone_id=e.milestone_id,
            depends_on_milestone_id=e.depends_on_milestone_id,
        )
        for e in edges
    ]
    return MilestoneDependencyGraphResponse(
        goal_id=goal_id,
        milestones=milestone_dtos,
        edges=edge_dtos,
        topological_order=topo_order,
        has_cycle=has_cycle,
    )


def compute_goal_progress(
    db: Session,
    *,
    user_id: uuid.UUID,
    goal: Goal,
) -> GoalProgressResponse:
    """Deterministically compute goal progress, evidence completeness, and dependency readiness.

    Formula (explicitly documented):
    - Goals with 0 non-skipped milestones or 0 total positive weight -> measurable=False,
      completion_percentage=None ('not_yet_measurable').
    - Otherwise, each non-skipped milestone contributes:
      * completed: 1.0 * weight
      * in_progress with evidence_status in ('ready_for_review', 'verified'): 0.5 * weight
      * in_progress without ready/verified evidence: 0.25 * weight
      * pending / blocked: 0.0 * weight
    - completion_percentage = round((earned_weight / total_weight) * 100.0, 2).
    """
    graph = get_milestone_dependency_graph(db, user_id=user_id, goal_id=goal.id)
    milestones = graph.milestones

    completed_cnt = sum(1 for m in milestones if m.status == "completed")
    in_progress_cnt = sum(1 for m in milestones if m.status == "in_progress")
    blocked_cnt = sum(1 for m in milestones if m.status == "blocked")
    pending_cnt = sum(1 for m in milestones if m.status == "pending")
    skipped_cnt = sum(1 for m in milestones if m.status == "skipped")
    awaiting_ev_cnt = sum(1 for m in milestones if m.evidence_status == "awaiting_evidence")
    ready_rev_cnt = sum(1 for m in milestones if m.evidence_status == "ready_for_review")

    active_ms = [m for m in milestones if m.status != "skipped"]
    total_weight = sum(float(m.weight) for m in active_ms)

    if not active_ms or total_weight <= 0.0:
        return GoalProgressResponse(
            goal_id=goal.id,
            measurable=False,
            progress_state="not_yet_measurable",
            completion_percentage=None,
            evidence_completeness=None,
            dependency_readiness=None,
            total_milestones=len(milestones),
            completed_count=completed_cnt,
            in_progress_count=in_progress_cnt,
            blocked_count=blocked_cnt,
            pending_count=pending_cnt,
            skipped_count=skipped_cnt,
            awaiting_evidence_count=awaiting_ev_cnt,
            ready_for_review_count=ready_rev_cnt,
            formula_note=(
                "Goal has no measurable non-skipped milestones with positive weight; "
                "progress is not yet measurable."
            ),
        )

    earned_weight = 0.0
    ev_satisfied = 0
    status_by_id = {m.id: m.status for m in milestones}
    incomplete_active = [m for m in active_ms if m.status != "completed"]
    ready_incomplete = 0

    for m in active_ms:
        w = float(m.weight)
        if m.status == "completed":
            earned_weight += w
            ev_satisfied += 1
        elif m.status == "in_progress":
            if m.evidence_status in ("ready_for_review", "verified"):
                earned_weight += 0.5 * w
                ev_satisfied += 1
            else:
                earned_weight += 0.25 * w

    for m in incomplete_active:
        prereqs_done = all(
            status_by_id.get(pid) == "completed" for pid in m.depends_on_milestone_ids
        )
        if prereqs_done and m.status != "blocked":
            ready_incomplete += 1

    pct = round((earned_weight / total_weight) * 100.0, 2)
    ev_ratio = round(ev_satisfied / len(active_ms), 4)
    dep_ratio = (
        round(ready_incomplete / len(incomplete_active), 4) if incomplete_active else 1.0
    )
    prog_state: Literal["not_yet_measurable", "in_progress", "completed"] = (
        "completed" if completed_cnt == len(active_ms) else "in_progress"
    )

    return GoalProgressResponse(
        goal_id=goal.id,
        measurable=True,
        progress_state=prog_state,
        completion_percentage=pct,
        evidence_completeness=ev_ratio,
        dependency_readiness=dep_ratio,
        total_milestones=len(milestones),
        completed_count=completed_cnt,
        in_progress_count=in_progress_cnt,
        blocked_count=blocked_cnt,
        pending_count=pending_cnt,
        skipped_count=skipped_cnt,
        awaiting_evidence_count=awaiting_ev_cnt,
        ready_for_review_count=ready_rev_cnt,
        formula_note=(
            "Weighted milestone completion: completed=1.0, in_progress(ready/verified)=0.5, "
            "in_progress(unverified)=0.25, pending/blocked=0.0."
        ),
    )


def compute_goal_health(
    db: Session,
    *,
    user_id: uuid.UUID,
    goal: Goal,
    today: date | None = None,
) -> GoalHealthResponse:
    """Deterministically evaluate goal health with explicit precedence and factual explanation.

    Precedence: COMPLETED > OVERDUE > BLOCKED > AT_RISK > NEEDS_INFORMATION > HEALTHY.
    """
    ref_today = today or datetime.now(UTC).date()
    graph = get_milestone_dependency_graph(db, user_id=user_id, goal_id=goal.id)
    progress = compute_goal_progress(db, user_id=user_id, goal=goal)
    milestones = graph.milestones
    active_ms = [m for m in milestones if m.status != "skipped"]
    status_by_id = {m.id: m.status for m in milestones}

    # 1. COMPLETED
    if goal.status == "completed" or (
        active_ms and all(m.status == "completed" for m in active_ms)
    ):
        return GoalHealthResponse(
            goal_id=goal.id,
            health_state="COMPLETED",
            explanation="Goal or all non-skipped milestones are completed.",
            underlying_facts=[f"Completed milestones: {progress.completed_count}/{len(active_ms)}"],
            affected_milestone_ids=[],
        )

    # 2. OVERDUE
    overdue_ms = [
        m
        for m in active_ms
        if m.status != "completed" and m.target_date and m.target_date < ref_today
    ]
    goal_overdue = goal.target_date is not None and goal.target_date < ref_today
    if goal_overdue or overdue_ms:
        facts: list[str] = []
        if goal_overdue:
            facts.append(f"Goal target_date ({goal.target_date}) is in the past.")
        if overdue_ms:
            facts.append(f"{len(overdue_ms)} incomplete milestone(s) past target_date.")
        return GoalHealthResponse(
            goal_id=goal.id,
            health_state="OVERDUE",
            explanation="Goal or one or more incomplete milestones are past their target date.",
            underlying_facts=facts,
            affected_milestone_ids=[m.id for m in overdue_ms],
        )

    # 3. BLOCKED
    blocked_ms = [m for m in active_ms if m.status == "blocked"]
    prereq_blocked_ms = [
        m
        for m in active_ms
        if m.status != "completed"
        and any(status_by_id.get(pid) == "blocked" for pid in m.depends_on_milestone_ids)
    ]
    if blocked_ms or prereq_blocked_ms:
        affected = list({m.id for m in blocked_ms + prereq_blocked_ms})
        return GoalHealthResponse(
            goal_id=goal.id,
            health_state="BLOCKED",
            explanation="One or more milestones are blocked or depend on a blocked prerequisite.",
            underlying_facts=[
                f"Directly blocked: {len(blocked_ms)}; "
                f"downstream impacted: {len(prereq_blocked_ms)}"
            ],
            affected_milestone_ids=affected,
        )

    # 4. AT_RISK
    near_goal_due = (
        goal.target_date is not None
        and goal.target_date <= ref_today + timedelta(days=7)
        and (progress.completion_percentage is None or progress.completion_percentage < 75.0)
    )
    near_ms_due = [
        m
        for m in active_ms
        if m.status == "pending"
        and m.target_date is not None
        and m.target_date <= ref_today + timedelta(days=3)
    ]
    if near_goal_due or near_ms_due:
        risk_facts: list[str] = []
        if near_goal_due:
            risk_facts.append(
                f"Goal due within 7 days ({goal.target_date}) with "
                f"completion={progress.completion_percentage}%."
            )
        if near_ms_due:
            risk_facts.append(f"{len(near_ms_due)} pending milestone(s) due within 3 days.")
        return GoalHealthResponse(
            goal_id=goal.id,
            health_state="AT_RISK",
            explanation="Upcoming target dates with insufficient milestone completion.",
            underlying_facts=risk_facts,
            affected_milestone_ids=[m.id for m in near_ms_due],
        )

    # 5. NEEDS_INFORMATION
    missing_criteria_ms = [m for m in active_ms if not m.success_criteria_json]
    no_dates = goal.target_date is None and all(m.target_date is None for m in active_ms)
    if not active_ms or missing_criteria_ms or no_dates:
        info_facts: list[str] = []
        if not active_ms:
            info_facts.append("Goal has no measurable milestones.")
        if missing_criteria_ms:
            info_facts.append(
                f"{len(missing_criteria_ms)} milestone(s) lack typed success criteria."
            )
        if no_dates:
            info_facts.append("Neither goal nor milestones have target_date set.")
        return GoalHealthResponse(
            goal_id=goal.id,
            health_state="NEEDS_INFORMATION",
            explanation="Goal lacks milestones, measurable criteria, or target dates.",
            underlying_facts=info_facts,
            affected_milestone_ids=[m.id for m in missing_criteria_ms],
        )

    # 6. HEALTHY
    health_state: GoalHealthState = "HEALTHY"
    return GoalHealthResponse(
        goal_id=goal.id,
        health_state=health_state,
        explanation="Goal has measurable milestones, criteria, dates, and no blockers.",
        underlying_facts=[
            f"Completion: {progress.completion_percentage}%, "
            f"Evidence completeness: {progress.evidence_completeness}"
        ],
        affected_milestone_ids=[],
    )


def build_goal_response(
    db: Session,
    *,
    user_id: uuid.UUID,
    goal: Goal,
) -> GoalResponse:
    """Serialize a Goal using deterministic milestone progress as the single source of truth."""
    calc = compute_goal_progress(db, user_id=user_id, goal=goal)
    legacy_progress = (
        int(round(calc.completion_percentage))
        if calc.measurable and calc.completion_percentage is not None
        else 0
    )
    return GoalResponse(
        id=goal.id,
        user_id=goal.user_id,
        title=goal.title,
        description=goal.description,
        category=goal.category,
        status=goal.status,  # type: ignore[arg-type]
        priority=goal.priority,  # type: ignore[arg-type]
        target_date=goal.target_date,
        progress=legacy_progress,
        measurable=calc.measurable,
        progress_state=calc.progress_state,
        completion_percentage=calc.completion_percentage,
        evidence_completeness=calc.evidence_completeness,
        dependency_readiness=calc.dependency_readiness,
        version=goal.version,
        created_at=goal.created_at,
        updated_at=goal.updated_at,
    )

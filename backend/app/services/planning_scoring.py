"""Deterministic 7-factor priority scoring & eligibility evaluation for Phase 6D.1."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date

from app.schemas.planning import PlanItemExplanation, ScoreBreakdown
from app.services.planning_context import (
    PlanningContext,
    PlanningGoalRecord,
    PlanningTaskRecord,
)

SCORING_MODEL_VERSION = "6d.1.v1"

PRIORITY_WEIGHTS: dict[str, float] = {
    "deadline_urgency": 0.25,
    "goal_importance": 0.20,
    "task_importance": 0.15,
    "blocking_impact": 0.15,
    "goal_health_and_neglect": 0.10,
    "domain_and_alignment": 0.10,
    "effort_fit": 0.05,
}

_PRIORITY_LEVEL_MAP: dict[str, float] = {
    "critical": 1.0,
    "high": 0.75,
    "medium": 0.50,
    "low": 0.25,
}


@dataclass(frozen=True)
class ScoredPlanningCandidate:
    """Task paired with hard eligibility result and deterministic score breakdown."""

    task: PlanningTaskRecord
    is_eligible: bool
    is_parallel_prep: bool
    blocker_reasons: tuple[str, ...]
    effective_due_date: date | None
    score_breakdown: ScoreBreakdown
    assumptions: tuple[str, ...]


def evaluate_task_eligibility(task: PlanningTaskRecord) -> tuple[bool, tuple[str, ...], bool]:
    """Evaluate hard dependency and integrity gates independently of priority score."""
    reasons: list[str] = []
    if task.invalid_milestone_reason is not None:
        reasons.append(task.invalid_milestone_reason)
    if task.has_dependency_cycle:
        reasons.append("CIRCULAR_DEPENDENCY")
    if task.milestone_status == "blocked":
        reasons.append("MILESTONE_BLOCKED")
    if task.unmet_prereq_titles:
        if task.parallel_prep_allowed and task.task_role == "preparatory":
            pass
        elif task.parallel_prep_allowed and task.task_role != "preparatory":
            reasons.append(
                "UNMET_PREREQUISITE_MILESTONE_EXECUTION_CANNOT_BYPASS_DEPENDENCY: "
                + ", ".join(task.unmet_prereq_titles)
            )
        else:
            reasons.append(
                f"UNMET_PREREQUISITE_MILESTONE: {', '.join(task.unmet_prereq_titles)}"
            )

    is_parallel_prep = bool(
        task.unmet_prereq_titles
        and task.parallel_prep_allowed
        and task.task_role == "preparatory"
        and not reasons
    )
    return (len(reasons) == 0), tuple(reasons), is_parallel_prep


def _effective_due_date(
    task: PlanningTaskRecord, goals: dict[uuid.UUID, PlanningGoalRecord]
) -> tuple[date | None, bool]:
    if task.due_date is not None:
        dt = task.due_date if task.due_date.tzinfo else task.due_date.replace(tzinfo=UTC)
        return dt.date(), False
    if task.milestone_target_date is not None:
        return task.milestone_target_date, True
    target_dates = [
        goals[gid].target_date
        for gid in task.linked_goal_ids
        if gid in goals and goals[gid].target_date is not None
    ]
    if target_dates:
        return min(d for d in target_dates if d is not None), True
    return None, True


def _compute_deadline_urgency(
    *,
    effective_due: date | None,
    ref_date: date,
    is_hard_deadline: bool,
) -> float:
    if effective_due is None:
        return 0.10
    days = (effective_due - ref_date).days
    if days < 0:
        base = 1.0
    elif days == 0:
        base = 0.95
    elif days <= 2:
        base = 0.85
    elif days <= 7:
        base = 0.65
    elif days <= 14:
        base = 0.40
    else:
        base = 0.15
    if is_hard_deadline:
        base = min(1.0, base + 0.10)
    return round(base, 4)


def _compute_goal_importance(
    task: PlanningTaskRecord, goals: dict[uuid.UUID, PlanningGoalRecord]
) -> float:
    linked = [goals[gid] for gid in task.linked_goal_ids if gid in goals]
    if not linked:
        return 0.25
    best = max(_PRIORITY_LEVEL_MAP.get(g.priority, 0.50) for g in linked)
    if len(linked) > 1:
        best = min(1.0, best + 0.10)
    return round(best, 4)


def _compute_goal_health_and_neglect(
    task: PlanningTaskRecord, goals: dict[uuid.UUID, PlanningGoalRecord]
) -> float:
    linked = [goals[gid] for gid in task.linked_goal_ids if gid in goals]
    if not linked:
        return 0.0
    best = 0.0
    for g in linked:
        if g.health_status in ("OVERDUE", "BLOCKED", "AT_RISK") or (
            g.days_since_activity is not None and g.days_since_activity >= 14
        ):
            best = max(best, 1.0)
        elif g.days_since_activity is not None and g.days_since_activity >= 7:
            best = max(best, 0.60)
        else:
            best = max(best, 0.25)
    return round(best, 4)


def _compute_domain_alignment(task: PlanningTaskRecord, context: PlanningContext) -> float:
    if context.scope_goal_id is not None and context.scope_goal_id in task.linked_goal_ids:
        return 1.0
    if context.scope_domain is not None and task.domain == context.scope_domain:
        return 1.0
    if task.domain in ("career", "learning", "projects", "personal"):
        return 0.60
    return 0.20


def _compute_effort_fit(task: PlanningTaskRecord, context: PlanningContext) -> float:
    if task.estimated_effort_hours is None:
        return 0.50
    ref_cap = context.capacity.weekday_capacity_hours or context.capacity.weekend_capacity_hours
    if ref_cap is None or ref_cap <= 0.0:
        return 0.50
    net_ref = max(0.25, ref_cap * (1.0 - context.capacity.buffer_ratio))
    if task.estimated_effort_hours <= net_ref * 0.5:
        return 1.0
    if task.estimated_effort_hours <= net_ref:
        return 0.60
    return 0.20


def score_planning_candidates(context: PlanningContext) -> list[ScoredPlanningCandidate]:
    """Score and deterministically order all planning tasks."""
    ref_date = context.reference_now.date()
    goals_map: dict[uuid.UUID, PlanningGoalRecord] = dict(context.goals)
    scored: list[ScoredPlanningCandidate] = []

    for task in context.tasks:
        is_eligible, blocker_reasons, is_parallel_prep = evaluate_task_eligibility(task)
        assumptions: list[str] = []
        eff_due, used_fallback_due = _effective_due_date(task, goals_map)
        if eff_due is None:
            assumptions.append("NO_DEADLINE_CONFIGURED")
        elif used_fallback_due and task.due_date is None:
            assumptions.append("DEADLINE_INHERITED_FROM_MILESTONE_OR_GOAL")
        if task.estimated_effort_hours is None:
            assumptions.append("MISSING_EFFORT_ESTIMATE")
        if is_parallel_prep:
            assumptions.append("PARALLEL_PREP_BEFORE_PREREQUISITE_COMPLETION")
        if not context.capacity.capacity_configured:
            assumptions.append("CAPACITY_NOT_CONFIGURED")

        u = _compute_deadline_urgency(
            effective_due=eff_due, ref_date=ref_date, is_hard_deadline=task.is_hard_deadline
        )
        g = _compute_goal_importance(task, goals_map)
        t = _PRIORITY_LEVEL_MAP.get(task.priority, 0.50)
        b = round(min(1.0, task.downstream_unblocked_count / 3.0), 4)
        n = _compute_goal_health_and_neglect(task, goals_map)
        a = _compute_domain_alignment(task, context)
        e = _compute_effort_fit(task, context)

        weighted = round(
            100.0
            * (
                PRIORITY_WEIGHTS["deadline_urgency"] * u
                + PRIORITY_WEIGHTS["goal_importance"] * g
                + PRIORITY_WEIGHTS["task_importance"] * t
                + PRIORITY_WEIGHTS["blocking_impact"] * b
                + PRIORITY_WEIGHTS["goal_health_and_neglect"] * n
                + PRIORITY_WEIGHTS["domain_and_alignment"] * a
                + PRIORITY_WEIGHTS["effort_fit"] * e
            ),
            4,
        )

        breakdown = ScoreBreakdown(
            scoring_model_version=SCORING_MODEL_VERSION,
            deadline_urgency=u,
            goal_importance=g,
            task_importance=t,
            blocking_impact=b,
            goal_health_and_neglect=n,
            domain_and_alignment=a,
            effort_fit=e,
            weighted_score=weighted,
        )
        scored.append(
            ScoredPlanningCandidate(
                task=task,
                is_eligible=is_eligible,
                is_parallel_prep=is_parallel_prep,
                blocker_reasons=blocker_reasons,
                effective_due_date=eff_due,
                score_breakdown=breakdown,
                assumptions=tuple(assumptions),
            )
        )

    # Stable ordering: higher score, hard deadline, earlier due, created_at, task_id
    def _sort_key(c: ScoredPlanningCandidate) -> tuple[float, int, int, str, float, str]:
        due_ord = (
            c.effective_due_date.toordinal() if c.effective_due_date is not None else 9_999_999
        )
        created_ts = (
            c.task.created_at if c.task.created_at.tzinfo else c.task.created_at.replace(tzinfo=UTC)
        ).timestamp()
        return (
            -c.score_breakdown.weighted_score,
            0 if c.task.is_hard_deadline else 1,
            due_ord,
            c.task.priority,
            created_ts,
            str(c.task.task_id),
        )

    scored.sort(key=_sort_key)
    return scored


def build_candidate_explanation(
    candidate: ScoredPlanningCandidate,
    *,
    above: ScoredPlanningCandidate | None,
    bucket: str,
    scheduled_date: date | None,
    ref_date: date,
) -> PlanItemExplanation:
    """Build deterministic human-readable explanation for a scored candidate."""
    sb = candidate.score_breakdown
    contributions = [
        ("deadline_urgency", sb.deadline_urgency * PRIORITY_WEIGHTS["deadline_urgency"] * 100.0),
        ("goal_importance", sb.goal_importance * PRIORITY_WEIGHTS["goal_importance"] * 100.0),
        ("task_importance", sb.task_importance * PRIORITY_WEIGHTS["task_importance"] * 100.0),
        ("blocking_impact", sb.blocking_impact * PRIORITY_WEIGHTS["blocking_impact"] * 100.0),
        (
            "goal_health_and_neglect",
            sb.goal_health_and_neglect * PRIORITY_WEIGHTS["goal_health_and_neglect"] * 100.0,
        ),
        (
            "domain_and_alignment",
            sb.domain_and_alignment * PRIORITY_WEIGHTS["domain_and_alignment"] * 100.0,
        ),
        ("effort_fit", sb.effort_fit * PRIORITY_WEIGHTS["effort_fit"] * 100.0),
    ]
    contributions.sort(key=lambda item: (-item[1], item[0]))
    top_factors = [f"{name} (+{pts:.1f} pts)" for name, pts in contributions[:3] if pts > 0.0]

    if candidate.effective_due_date is not None:
        delta = (candidate.effective_due_date - ref_date).days
        kind = "Hard deadline" if candidate.task.is_hard_deadline else "Target date"
        due_note = f"{kind} {candidate.effective_due_date.isoformat()} ({delta:+d}d)"
    else:
        due_note = "No deadline set"

    if candidate.blocker_reasons:
        dep_note = f"Blocked: {'; '.join(candidate.blocker_reasons)}"
    elif candidate.is_parallel_prep:
        dep_note = "Parallel prep permitted while prerequisite milestones are open"
    else:
        dep_note = "Dependencies clear"

    if above is None:
        comp_note = f"Highest-ranked item ({sb.weighted_score:.1f} pts)."
    else:
        diff = round(above.score_breakdown.weighted_score - sb.weighted_score, 1)
        comp_note = (
            f"Ranked {diff:.1f} pts below '{above.task.title}' "
            f"({above.score_breakdown.weighted_score:.1f} vs {sb.weighted_score:.1f})."
        )

    if bucket == "blocked":
        postpone_note = "Cannot proceed until blocking prerequisites or errors are resolved."
    elif candidate.task.is_hard_deadline and candidate.effective_due_date is not None:
        postpone_note = (
            f"Postponing risks missing hard deadline on {candidate.effective_due_date.isoformat()}."
        )
    elif candidate.task.downstream_unblocked_count > 0:
        cnt = candidate.task.downstream_unblocked_count
        postpone_note = f"Postponing delays {cnt} downstream milestone(s)."
    elif scheduled_date is None:
        postpone_note = "Deferred/unscheduled due to capacity or missing effort estimate."
    else:
        postpone_note = "Low immediate deadline risk if rescheduled within slack capacity."

    return PlanItemExplanation(
        top_factors=top_factors or ["baseline_priority"],
        deadline_and_dependency_note=f"{due_note}; {dep_note}.",
        comparison_note=comp_note,
        postponement_impact=postpone_note,
        assumptions=list(candidate.assumptions),
    )

"""Deterministic capacity-aware, dependency-respecting greedy scheduler for Phase 6D.1."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, timedelta

from app.schemas.personal_context import DomainName
from app.schemas.planning import (
    CapacitySummary,
    DailyCapacityWindow,
    DeterministicPlanResult,
    DomainBalanceSummary,
    NeglectedGoalSummary,
    PlanBucket,
    ScheduledPlanItem,
)
from app.services.planning_context import PlanningContext
from app.services.planning_scoring import (
    ScoredPlanningCandidate,
    build_candidate_explanation,
    score_planning_candidates,
)


@dataclass
class _MutableDayWindow:
    plan_date: date
    is_day_off: bool
    base_hours: float | None
    buffer_hours: float | None
    committed_hours: float
    net_available_hours: float | None
    scheduled_hours: float = 0.0

    @property
    def remaining_hours(self) -> float | None:
        if self.net_available_hours is None:
            return None
        return round(max(0.0, self.net_available_hours - self.scheduled_hours), 4)


def _commitment_for_day(context: PlanningContext, d: date) -> float:
    commitments = context.capacity.existing_commitments_hours_per_day
    iso = d.isoformat()
    if iso in commitments:
        return float(commitments[iso])
    weekday_key = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[d.weekday()]
    if weekday_key in commitments:
        return float(commitments[weekday_key])
    return 0.0


def _build_day_windows(context: PlanningContext) -> list[_MutableDayWindow]:
    windows: list[_MutableDayWindow] = []
    days_off = set(context.capacity.day_off_dates)
    cur = context.start_date
    while cur <= context.end_date:
        iso = cur.isoformat()
        is_off = iso in days_off
        committed = _commitment_for_day(context, cur)

        if not context.capacity.capacity_configured:
            windows.append(
                _MutableDayWindow(
                    plan_date=cur,
                    is_day_off=is_off,
                    base_hours=None,
                    buffer_hours=None,
                    committed_hours=committed,
                    net_available_hours=None,
                )
            )
            cur += timedelta(days=1)
            continue

        is_weekend = cur.weekday() >= 5
        raw_base = (
            context.capacity.weekend_capacity_hours
            if is_weekend
            else context.capacity.weekday_capacity_hours
        )
        if raw_base is None and context.capacity.weekly_capacity_hours is not None:
            raw_base = round(context.capacity.weekly_capacity_hours / 7.0, 4)
        base = 0.0 if (is_off or raw_base is None) else float(raw_base)
        buffer_hrs = round(base * context.capacity.buffer_ratio, 4)
        net = round(max(0.0, base - buffer_hrs - committed), 4)
        windows.append(
            _MutableDayWindow(
                plan_date=cur,
                is_day_off=is_off,
                base_hours=base,
                buffer_hours=buffer_hrs,
                committed_hours=committed,
                net_available_hours=net,
            )
        )
        cur += timedelta(days=1)
    return windows


def _initial_target_bucket(
    cand: ScoredPlanningCandidate, *, ref_date: date
) -> PlanBucket:
    if not cand.is_eligible:
        return "blocked"
    days_to_due = (
        (cand.effective_due_date - ref_date).days
        if cand.effective_due_date is not None
        else None
    )
    if (
        (days_to_due is not None and days_to_due < 0)
        or (cand.task.is_hard_deadline and days_to_due is not None and days_to_due <= 1)
        or cand.score_breakdown.weighted_score >= 75.0
    ):
        return "must_do"
    if cand.score_breakdown.weighted_score >= 50.0:
        return "should_do"
    return "optional"


def schedule_plan(context: PlanningContext) -> DeterministicPlanResult:
    """Deterministically schedule scored tasks into daily/weekly capacity windows."""
    scored = score_planning_candidates(context)
    windows = _build_day_windows(context)
    ref_date = context.reference_now.date()

    # Cap total horizon net hours if weekly_capacity_hours is explicitly lower than sum of days
    total_net: float | None = None
    if context.capacity.capacity_configured:
        raw_sum = round(sum(w.net_available_hours or 0.0 for w in windows), 4)
        if context.capacity.weekly_capacity_hours is not None and len(windows) > 1:
            weekly_net_cap = round(
                max(
                    0.0,
                    context.capacity.weekly_capacity_hours * (1.0 - context.capacity.buffer_ratio)
                    - sum(w.committed_hours for w in windows),
                ),
                4,
            )
            total_net = min(raw_sum, weekly_net_cap)
        else:
            total_net = raw_sum

    assignments: dict[uuid.UUID, tuple[PlanBucket, date | None]] = {}
    domain_hours: dict[DomainName, float] = {}
    total_scheduled = 0.0
    must_do_demand = 0.0

    # Pre-classify blocked and missing-effort tasks (never silently scheduled)
    schedulable: list[tuple[ScoredPlanningCandidate, PlanBucket]] = []
    for cand in scored:
        if not cand.is_eligible:
            assignments[cand.task.task_id] = ("blocked", None)
            continue
        target_bucket = _initial_target_bucket(cand, ref_date=ref_date)
        if cand.task.estimated_effort_hours is None:
            assignments[cand.task.task_id] = ("deferred", None)
            continue
        if target_bucket == "must_do":
            must_do_demand += cand.task.estimated_effort_hours
        if not context.capacity.capacity_configured:
            assignments[cand.task.task_id] = ("deferred", None)
            continue
        schedulable.append((cand, target_bucket))

    def _can_fit_day(win: _MutableDayWindow, effort: float) -> bool:
        if win.is_day_off or win.remaining_hours is None or total_net is None:
            return False
        if total_scheduled + effort > total_net + 1e-6:
            return False
        return win.remaining_hours + 1e-6 >= effort

    def _assign_to_earliest_day(
        cand: ScoredPlanningCandidate, bucket: PlanBucket
    ) -> date | None:
        nonlocal total_scheduled
        effort = cand.task.estimated_effort_hours or 0.0
        # Prefer days on or before effective_due_date if hard deadline
        ordered_windows = windows
        if cand.task.is_hard_deadline and cand.effective_due_date is not None:
            on_time = [w for w in windows if w.plan_date <= cand.effective_due_date]
            late = [w for w in windows if w.plan_date > cand.effective_due_date]
            ordered_windows = on_time + late

        for win in ordered_windows:
            if _can_fit_day(win, effort):
                win.scheduled_hours = round(win.scheduled_hours + effort, 4)
                total_scheduled = round(total_scheduled + effort, 4)
                domain_hours[cand.task.domain] = round(
                    domain_hours.get(cand.task.domain, 0.0) + effort, 4
                )
                assignments[cand.task.task_id] = (bucket, win.plan_date)
                return win.plan_date
        return None

    soft_cap_ratio = context.capacity.max_domain_share_ratio
    use_soft_balance = (
        context.horizon in ("cross_domain", "weekly")
        and total_net is not None
        and total_net > 0.0
        and len({c.task.domain for c, _ in schedulable}) > 1
    )

    # Priority-tier scheduling (hard constraints -> priority tier -> soft domain balance):
    # - must_do is scheduled strictly in priority order so lower-bucket tasks never displace it.
    # - should_do and optional apply soft 0.60 domain balancing within their own tier first,
    #   then immediately fill remaining tier capacity before moving to any lower tier.
    exceeded_soft_domains: set[DomainName] = set()
    for tier in ("must_do", "should_do", "optional"):
        tier_items = [(c, b) for c, b in schedulable if b == tier]
        if not tier_items:
            continue

        if tier == "must_do" or not use_soft_balance:
            for cand, target_bucket in tier_items:
                if _assign_to_earliest_day(cand, target_bucket) is not None:
                    if (
                        total_net is not None
                        and total_net > 0.0
                        and domain_hours.get(cand.task.domain, 0.0) / total_net
                        > soft_cap_ratio + 1e-6
                    ):
                        exceeded_soft_domains.add(cand.task.domain)
                else:
                    assignments[cand.task.task_id] = ("deferred", None)
            continue

        tier_soft_deferred: list[tuple[ScoredPlanningCandidate, PlanBucket]] = []
        for cand, target_bucket in tier_items:
            effort = cand.task.estimated_effort_hours or 0.0
            if total_net is not None:
                projected_share = (domain_hours.get(cand.task.domain, 0.0) + effort) / total_net
                if projected_share > soft_cap_ratio + 1e-6:
                    tier_soft_deferred.append((cand, target_bucket))
                    continue
            if _assign_to_earliest_day(cand, target_bucket) is None:
                assignments[cand.task.task_id] = ("deferred", None)

        for cand, target_bucket in tier_soft_deferred:
            if _assign_to_earliest_day(cand, target_bucket) is not None:
                exceeded_soft_domains.add(cand.task.domain)
            else:
                assignments[cand.task.task_id] = ("deferred", None)

    # Assemble ScheduledPlanItems with deterministic rank and explanations
    items: list[ScheduledPlanItem] = []
    goal_scheduled_hours: dict[uuid.UUID, float] = {}
    for idx, cand in enumerate(scored):
        bucket, sched_date = assignments[cand.task.task_id]
        above = scored[idx - 1] if idx > 0 else None
        explanation = build_candidate_explanation(
            cand,
            above=above,
            bucket=bucket,
            scheduled_date=sched_date,
            ref_date=ref_date,
        )
        if sched_date is not None and cand.task.estimated_effort_hours is not None:
            for gid in cand.task.linked_goal_ids:
                goal_scheduled_hours[gid] = round(
                    goal_scheduled_hours.get(gid, 0.0) + cand.task.estimated_effort_hours, 4
                )

        items.append(
            ScheduledPlanItem(
                task_id=cand.task.task_id,
                title=cand.task.title,
                goal_id=cand.task.primary_goal_id,
                linked_goal_ids=list(cand.task.linked_goal_ids),
                milestone_id=cand.task.milestone_id,
                project_id=cand.task.project_id,
                domain=cand.task.domain,
                bucket=bucket,
                rank_position=idx + 1,
                priority_score=cand.score_breakdown.weighted_score,
                estimated_hours=cand.task.estimated_effort_hours,
                scheduled_date=sched_date,
                is_hard_deadline=cand.task.is_hard_deadline,
                due_date=cand.task.due_date,
                parallel_prep_allowed=cand.task.parallel_prep_allowed,
                task_role=cand.task.task_role,
                score_breakdown=cand.score_breakdown,
                explanation=explanation,
                blocker_reasons=list(cand.blocker_reasons),
            )
        )

    overcommitted = bool(
        total_net is not None and must_do_demand > total_net + 1e-6
    )
    overcommit_hrs = (
        round(max(0.0, must_do_demand - total_net), 4)
        if (overcommitted and total_net is not None)
        else 0.0
    )

    cap_summary = CapacitySummary(
        capacity_configured=context.capacity.capacity_configured,
        total_net_available_hours=total_net,
        total_scheduled_hours=total_scheduled,
        total_remaining_hours=(
            round(max(0.0, total_net - total_scheduled), 4) if total_net is not None else None
        ),
        overcommitted=overcommitted,
        overcommitment_hours=overcommit_hrs,
        daily_windows=[
            DailyCapacityWindow(
                plan_date=w.plan_date,
                is_day_off=w.is_day_off,
                base_hours=w.base_hours,
                buffer_hours=w.buffer_hours,
                committed_hours=w.committed_hours,
                net_available_hours=w.net_available_hours,
                scheduled_hours=w.scheduled_hours,
                remaining_hours=w.remaining_hours,
            )
            for w in windows
        ],
    )

    domain_balance: list[DomainBalanceSummary] = []
    for dom in sorted(domain_hours.keys()):
        hrs = domain_hours[dom]
        share = round(hrs / total_scheduled, 4) if total_scheduled > 0.0 else 0.0
        domain_balance.append(
            DomainBalanceSummary(
                domain=dom,
                scheduled_hours=hrs,
                share_ratio=share,
                soft_cap_ratio=soft_cap_ratio,
                exceeded_soft_cap_for_utilization=dom in exceeded_soft_domains,
            )
        )

    neglected: list[NeglectedGoalSummary] = []
    for gid in sorted(context.goals.keys(), key=lambda x: str(x)):
        g = context.goals[gid]
        if goal_scheduled_hours.get(gid, 0.0) == 0.0 and (
            (g.days_since_activity is not None and g.days_since_activity >= 7)
            or g.health_status in ("OVERDUE", "BLOCKED", "AT_RISK")
        ):
            neglected.append(
                NeglectedGoalSummary(
                    goal_id=g.goal_id,
                    title=g.title,
                    domain=g.domain,
                    priority=g.priority,
                    days_since_activity=g.days_since_activity,
                    health_status=g.health_status,
                )
            )

    return DeterministicPlanResult(
        horizon=context.horizon,
        start_date=context.start_date,
        end_date=context.end_date,
        source_state_hash=context.source_state_hash,
        capacity_summary=cap_summary,
        items=items,
        domain_balance=domain_balance,
        neglected_goals=neglected,
        missing_information=list(context.missing_information),
        metadata={
            "scoring_model_version": "6d.1.v1",
            "total_candidates": len(items),
        },
    )

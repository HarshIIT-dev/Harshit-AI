"""Owner-scoped Phase 6D.2 planning proposal lifecycle, review, staleness, and approval."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload, sessionmaker

from app.db.models import (
    PlanningCapacitySettings,
    PlanningInputFence,
    PlanningPlan,
    PlanningPlanItem,
    User,
)
from app.schemas.domains import PrimaryDomain
from app.schemas.planning import (
    CapacitySettingsState,
    CapacitySettingsUpdateRequest,
    PlanningHorizon,
    PlanningProposalAdjustRequest,
    PlanningProposalGenerateRequest,
    PlanningProposalItemResponse,
    PlanningProposalListResponse,
    PlanningProposalResponse,
    PlanStatus,
)
from app.services.audit import record_audit_event
from app.services.planning_context import build_planning_context
from app.services.planning_lifecycle import (
    TERMINAL_PLAN_STATES,
    PlanningConflictError,
    PlanningNotFoundError,
    PlanningTerminalTransitionError,
    validate_plan_transition,
)
from app.services.planning_scheduler import schedule_plan
from app.services.planning_scoring import SCORING_MODEL_VERSION


def _as_utc(dt: datetime) -> datetime:
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def _lock_input_fence(db: Session, *, user_id: uuid.UUID) -> None:
    """Acquire owner-scoped planning_input_fences row lock before reading source inputs.

    Lock order is strictly: planning_input_fences -> planning_plans (deadlock-free).
    """
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    if is_pg:
        db.execute(
            text(
                "INSERT INTO planning_input_fences (user_id, input_version, updated_at) "
                "VALUES (:uid, 1, now()) ON CONFLICT (user_id) DO NOTHING"
            ),
            {"uid": user_id},
        )
        db.scalar(
            select(PlanningInputFence.input_version)
            .where(PlanningInputFence.user_id == user_id)
            .with_for_update()
        )
    else:
        existing = db.get(PlanningInputFence, user_id)
        if existing is None:
            db.add(PlanningInputFence(user_id=user_id, input_version=1))
            db.flush()


def _lock_plan(db: Session, *, user_id: uuid.UUID, proposal_id: uuid.UUID) -> PlanningPlan:
    stmt = (
        select(PlanningPlan)
        .options(selectinload(PlanningPlan.items))
        .where(PlanningPlan.id == proposal_id, PlanningPlan.user_id == user_id)
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    plan = db.scalar(stmt)
    if plan is None:
        raise PlanningNotFoundError("Planning proposal not found.")
    return plan


def _check_freshness(
    db: Session,
    *,
    user: User,
    plan: PlanningPlan,
    now: datetime,
) -> tuple[bool, bool, str | None]:
    """Return (is_stale, is_expired, reason) against current authoritative inputs."""
    is_expired = now >= _as_utc(plan.expires_at)
    if plan.status == "EXPIRED":
        return False, True, "Proposal has expired."
    if plan.status == "STALE":
        return True, is_expired, plan.stale_reason or "Proposal is stale."
    if plan.status in ("REJECTED", "SUPERSEDED"):
        return False, is_expired, None

    if plan.scoring_model_version != SCORING_MODEL_VERSION:
        return (
            True,
            is_expired,
            f"Scoring version changed ({plan.scoring_model_version} -> {SCORING_MODEL_VERSION}).",
        )

    ctx = build_planning_context(
        db,
        user=user,
        horizon=cast(PlanningHorizon, plan.horizon),
        start_date=plan.start_date,
        end_date=plan.end_date,
        scope_domain=cast(PrimaryDomain | None, plan.scope_domain),
        scope_goal_id=plan.scope_goal_id,
    )
    if ctx.source_state_hash != plan.source_state_hash:
        return True, is_expired, "Underlying tasks, goals, milestones, or capacity changed."
    return False, is_expired, None


def _to_response(
    plan: PlanningPlan,
    *,
    is_stale: bool = False,
    is_expired: bool = False,
    freshness_reason: str | None = None,
) -> PlanningProposalResponse:
    return PlanningProposalResponse(
        id=plan.id,
        user_id=plan.user_id,
        horizon=cast(PlanningHorizon, plan.horizon),
        scope_domain=cast(
            PrimaryDomain | None,
            plan.scope_domain,
        ),
        scope_goal_id=plan.scope_goal_id,
        start_date=plan.start_date,
        end_date=plan.end_date,
        status=cast(PlanStatus, plan.status),
        plan_version=plan.plan_version,
        supersedes_plan_id=plan.supersedes_plan_id,
        source_state_hash=plan.source_state_hash,
        scoring_model_version=plan.scoring_model_version,
        is_stale=is_stale or plan.status == "STALE",
        is_expired=is_expired or plan.status == "EXPIRED",
        freshness_reason=freshness_reason or plan.stale_reason,
        capacity_snapshot=dict(plan.capacity_snapshot_json or {}),
        capacity_summary=dict(plan.capacity_summary_json or {}),
        cross_domain_summary=dict(plan.cross_domain_summary_json or {}),
        missing_information=list(plan.missing_information_json or []),
        metadata=dict(plan.metadata_json or {}),
        approval_note=plan.approval_note,
        rejection_reason=plan.rejection_reason,
        stale_reason=plan.stale_reason,
        decision_by_user_id=plan.decision_by_user_id,
        expires_at=plan.expires_at,
        approved_at=plan.approved_at,
        rejected_at=plan.rejected_at,
        stale_at=plan.stale_at,
        superseded_at=plan.superseded_at,
        created_at=plan.created_at,
        updated_at=plan.updated_at,
        items=[
            PlanningProposalItemResponse(
                id=it.id,
                task_id=it.task_id,
                task_title=it.task_title,
                milestone_id=it.milestone_id,
                goal_id=it.goal_id,
                domain=cast(Any, it.domain),
                scheduled_date=it.scheduled_date,
                bucket=cast(Any, it.bucket),
                rank_position=it.rank_position,
                priority_score=it.priority_score,
                estimated_hours=it.estimated_hours,
                is_user_pinned=it.is_user_pinned,
                score_breakdown=dict(it.score_breakdown_json or {}),
                explanation=dict(it.explanation_json or {}),
                blocker_reasons=list(it.blocker_reasons_json or []),
            )
            for it in sorted(plan.items, key=lambda x: x.rank_position)
        ],
    )


def get_capacity_settings(db: Session, *, user_id: uuid.UUID) -> CapacitySettingsState:
    """Return owner's capacity settings without inventing unconfigured defaults."""
    row = db.scalar(
        select(PlanningCapacitySettings).where(PlanningCapacitySettings.user_id == user_id)
    )
    if row is None:
        return CapacitySettingsState(capacity_configured=False)
    configured = (
        row.weekday_capacity_hours is not None
        or row.weekend_capacity_hours is not None
        or row.weekly_capacity_hours is not None
    )
    return CapacitySettingsState(
        capacity_configured=configured,
        timezone=row.timezone,
        weekday_capacity_hours=row.weekday_capacity_hours,
        weekend_capacity_hours=row.weekend_capacity_hours,
        weekly_capacity_hours=row.weekly_capacity_hours,
        buffer_ratio=row.buffer_ratio,
        max_domain_share_ratio=row.max_domain_share_ratio,
        existing_commitments_hours_per_day=dict(row.existing_commitments_hours_per_day),
        day_off_dates=list(row.day_off_dates_json),
        version=row.version,
    )


def upsert_capacity_settings(
    db: Session,
    *,
    user_id: uuid.UUID,
    payload: CapacitySettingsUpdateRequest,
) -> CapacitySettingsState:
    """Create or update owner's explicit capacity settings with optimistic version check."""
    stmt = select(PlanningCapacitySettings).where(PlanningCapacitySettings.user_id == user_id)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)

    if row is None:
        row = PlanningCapacitySettings(
            user_id=user_id,
            timezone=payload.timezone,
            weekday_capacity_hours=payload.weekday_capacity_hours,
            weekend_capacity_hours=payload.weekend_capacity_hours,
            weekly_capacity_hours=payload.weekly_capacity_hours,
            buffer_ratio=payload.buffer_ratio,
            max_domain_share_ratio=payload.max_domain_share_ratio,
            existing_commitments_hours_per_day=dict(payload.existing_commitments_hours_per_day),
            day_off_dates_json=list(payload.day_off_dates_json),
            version=1,
        )
        db.add(row)
    else:
        if payload.expected_version is not None and row.version != payload.expected_version:
            raise PlanningConflictError(
                f"Capacity version conflict (expected {payload.expected_version}, "
                f"actual {row.version})."
            )
        row.timezone = payload.timezone
        row.weekday_capacity_hours = payload.weekday_capacity_hours
        row.weekend_capacity_hours = payload.weekend_capacity_hours
        row.weekly_capacity_hours = payload.weekly_capacity_hours
        row.buffer_ratio = payload.buffer_ratio
        row.max_domain_share_ratio = payload.max_domain_share_ratio
        row.existing_commitments_hours_per_day = dict(payload.existing_commitments_hours_per_day)
        row.day_off_dates_json = list(payload.day_off_dates_json)
        row.version += 1

    db.flush()
    record_audit_event(
        db,
        actor_id=user_id,
        event_type="planning_capacity.updated",
        entity_type="planning_capacity_settings",
        entity_id=row.id,
        metadata={"version": row.version},
    )
    return get_capacity_settings(db, user_id=user_id)


def generate_planning_proposal(
    db: Session,
    *,
    user: User,
    payload: PlanningProposalGenerateRequest,
) -> PlanningProposalResponse:
    """Generate and persist a deterministic planning proposal in READY_FOR_REVIEW."""
    end_date = payload.end_date
    if end_date is None:
        end_date = (
            payload.start_date
            if payload.horizon == "daily"
            else payload.start_date + timedelta(days=6)
        )

    now = datetime.now(UTC)
    ctx = build_planning_context(
        db,
        user=user,
        horizon=payload.horizon,
        start_date=payload.start_date,
        end_date=end_date,
        scope_domain=payload.scope_domain,
        scope_goal_id=payload.scope_goal_id,
        reference_now=now,
    )
    result = schedule_plan(ctx)

    plan = PlanningPlan(
        user_id=user.id,
        horizon=payload.horizon,
        scope_domain=payload.scope_domain,
        scope_goal_id=payload.scope_goal_id,
        start_date=payload.start_date,
        end_date=end_date,
        status="DRAFT",
        plan_version=1,
        source_state_hash=ctx.source_state_hash,
        scoring_model_version=SCORING_MODEL_VERSION,
        capacity_snapshot_json=ctx.capacity.model_dump(mode="json"),
        capacity_summary_json=result.capacity_summary.model_dump(mode="json"),
        cross_domain_summary_json={
            "domain_balance": [d.model_dump(mode="json") for d in result.domain_balance],
            "neglected_goals": [g.model_dump(mode="json") for g in result.neglected_goals],
        },
        missing_information_json=[m.model_dump(mode="json") for m in result.missing_information],
        metadata_json={"adjustments": [], "generated_by": "deterministic_6d1"},
        expires_at=now + timedelta(hours=payload.expires_in_hours),
    )
    validate_plan_transition(plan.status, "READY_FOR_REVIEW")
    plan.status = "READY_FOR_REVIEW"
    db.add(plan)
    db.flush()

    for item in result.items:
        db.add(
            PlanningPlanItem(
                plan_id=plan.id,
                user_id=user.id,
                task_id=item.task_id,
                task_title=item.title,
                milestone_id=item.milestone_id,
                goal_id=item.goal_id,
                domain=item.domain,
                scheduled_date=item.scheduled_date,
                bucket=item.bucket,
                rank_position=item.rank_position,
                priority_score=item.priority_score,
                estimated_hours=item.estimated_hours,
                is_user_pinned=False,
                score_breakdown_json=item.score_breakdown.model_dump(mode="json"),
                explanation_json=item.explanation.model_dump(mode="json"),
                blocker_reasons_json=list(item.blocker_reasons),
            )
        )
    db.flush()
    db.refresh(plan)

    record_audit_event(
        db,
        actor_id=user.id,
        event_type="planning_plan.generated",
        entity_type="planning_plan",
        entity_id=plan.id,
        metadata={
            "horizon": plan.horizon,
            "start_date": plan.start_date.isoformat(),
            "end_date": plan.end_date.isoformat(),
            "source_state_hash": plan.source_state_hash,
        },
    )
    return _to_response(plan)


def list_planning_proposals(
    db: Session,
    *,
    user: User,
    horizon: str | None = None,
    status_filter: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> PlanningProposalListResponse:
    """List owner-scoped planning proposals with pagination."""
    filters: list[Any] = [PlanningPlan.user_id == user.id]
    if horizon is not None:
        filters.append(PlanningPlan.horizon == horizon)
    if status_filter is not None:
        filters.append(PlanningPlan.status == status_filter)

    total = int(db.scalar(select(func.count()).select_from(PlanningPlan).where(*filters)) or 0)
    rows = list(
        db.scalars(
            select(PlanningPlan)
            .options(selectinload(PlanningPlan.items))
            .where(*filters)
            .order_by(PlanningPlan.created_at.desc(), PlanningPlan.id.asc())
            .limit(limit)
            .offset(offset)
        ).all()
    )
    now = datetime.now(UTC)
    resp_items: list[PlanningProposalResponse] = []
    for p in rows:
        stale, exp, reason = _check_freshness(db, user=user, plan=p, now=now)
        resp_items.append(
            _to_response(p, is_stale=stale, is_expired=exp, freshness_reason=reason)
        )
    return PlanningProposalListResponse(items=resp_items, total=total)


def get_planning_proposal(
    db: Session, *, user: User, proposal_id: uuid.UUID
) -> PlanningProposalResponse:
    """Retrieve single owner-scoped proposal with live freshness evaluation."""
    plan = db.scalar(
        select(PlanningPlan)
        .options(selectinload(PlanningPlan.items))
        .where(PlanningPlan.id == proposal_id, PlanningPlan.user_id == user.id)
    )
    if plan is None:
        raise PlanningNotFoundError("Planning proposal not found.")
    now = datetime.now(UTC)
    stale, exp, reason = _check_freshness(db, user=user, plan=plan, now=now)
    return _to_response(plan, is_stale=stale, is_expired=exp, freshness_reason=reason)


def refresh_planning_proposal_freshness(
    db: Session, *, user: User, proposal_id: uuid.UUID
) -> PlanningProposalResponse:
    """Persist EXPIRED or STALE if a READY_FOR_REVIEW proposal is no longer valid."""
    _lock_input_fence(db, user_id=user.id)
    plan = _lock_plan(db, user_id=user.id, proposal_id=proposal_id)
    now = datetime.now(UTC)
    stale, exp, reason = _check_freshness(db, user=user, plan=plan, now=now)
    if plan.status in ("DRAFT", "READY_FOR_REVIEW"):
        if exp:
            validate_plan_transition(plan.status, "EXPIRED")
            plan.status = "EXPIRED"
            db.flush()
            record_audit_event(
                db,
                actor_id=user.id,
                event_type="planning_plan.expired",
                entity_type="planning_plan",
                entity_id=plan.id,
                metadata={"plan_version": plan.plan_version},
            )
        elif stale:
            validate_plan_transition(plan.status, "STALE")
            plan.status = "STALE"
            plan.stale_at = now
            plan.stale_reason = reason
            db.flush()
            record_audit_event(
                db,
                actor_id=user.id,
                event_type="planning_plan.stale",
                entity_type="planning_plan",
                entity_id=plan.id,
                metadata={"reason": reason},
            )
    return _to_response(plan, is_stale=stale, is_expired=exp, freshness_reason=reason)


def adjust_planning_proposal(
    db: Session,
    *,
    user: User,
    proposal_id: uuid.UUID,
    payload: PlanningProposalAdjustRequest,
) -> PlanningProposalResponse:
    """Apply a bounded manual review adjustment while enforcing all scheduling invariants."""
    _lock_input_fence(db, user_id=user.id)
    plan = _lock_plan(db, user_id=user.id, proposal_id=proposal_id)
    now = datetime.now(UTC)

    if plan.status in TERMINAL_PLAN_STATES or plan.status == "APPROVED":
        raise PlanningConflictError(
            f"Proposal in status '{plan.status}' is immutable and cannot be adjusted."
        )
    if plan.status != "READY_FOR_REVIEW":
        raise PlanningConflictError("Only READY_FOR_REVIEW proposals can be adjusted.")
    if plan.plan_version != payload.expected_version:
        raise PlanningConflictError(
            f"Version conflict (expected {payload.expected_version}, actual {plan.plan_version})."
        )

    stale, exp, reason = _check_freshness(db, user=user, plan=plan, now=now)
    if exp:
        raise PlanningTerminalTransitionError(
            "Proposal has expired and cannot be adjusted.",
            proposal_id=plan.id,
            user_id=user.id,
            target_status="EXPIRED",
            reason="Expired during review adjustment.",
        )
    if stale:
        raise PlanningTerminalTransitionError(
            f"Proposal is stale ({reason}); regenerate a fresh proposal.",
            proposal_id=plan.id,
            user_id=user.id,
            target_status="STALE",
            reason=reason or "Source state changed.",
        )

    item = next((i for i in plan.items if i.id == payload.item_id), None)
    if item is None:
        raise PlanningNotFoundError("Proposal item not found.")

    if item.bucket == "blocked":
        raise PlanningConflictError("Blocked items cannot be manually scheduled or moved.")
    if item.estimated_hours is None and payload.action == "move_date":
        raise PlanningConflictError("Items without effort estimates cannot be scheduled.")

    cap_summary = dict(plan.capacity_summary_json or {})
    daily_windows: list[dict[str, Any]] = [
        dict(w) for w in cap_summary.get("daily_windows", [])
    ]

    old_date_str = item.scheduled_date.isoformat() if item.scheduled_date else None
    old_bucket = item.bucket

    if payload.action == "exclude":
        if item.scheduled_date is not None and item.estimated_hours is not None:
            for w in daily_windows:
                if w.get("plan_date") == item.scheduled_date.isoformat():
                    w["scheduled_hours"] = round(
                        max(0.0, float(w.get("scheduled_hours", 0.0)) - item.estimated_hours), 4
                    )
                    if w.get("net_available_hours") is not None:
                        w["remaining_hours"] = round(
                            max(0.0, float(w["net_available_hours"]) - w["scheduled_hours"]), 4
                        )
        item.scheduled_date = None
        item.bucket = "deferred"
        item.is_user_pinned = False
    elif payload.action == "move_date":
        if payload.target_date is None:
            raise PlanningConflictError("target_date is required for move_date.")
        if payload.target_date < plan.start_date or payload.target_date > plan.end_date:
            raise PlanningConflictError("target_date must be within the proposal window.")
        target_iso = payload.target_date.isoformat()
        target_win = next((w for w in daily_windows if w.get("plan_date") == target_iso), None)
        if target_win is None or target_win.get("is_day_off"):
            raise PlanningConflictError("Cannot schedule onto a day off.")
        if target_win.get("net_available_hours") is None:
            raise PlanningConflictError("Cannot schedule when capacity is unconfigured.")
        effort = float(item.estimated_hours or 0.0)

        # Free old slot first if moving from another date in this plan
        if item.scheduled_date is not None:
            for w in daily_windows:
                if w.get("plan_date") == item.scheduled_date.isoformat():
                    w["scheduled_hours"] = round(
                        max(0.0, float(w.get("scheduled_hours", 0.0)) - effort), 4
                    )
                    if w.get("net_available_hours") is not None:
                        w["remaining_hours"] = round(
                            max(0.0, float(w["net_available_hours"]) - w["scheduled_hours"]), 4
                        )
        rem = float(target_win.get("remaining_hours") or 0.0)
        if rem + 1e-6 < effort:
            raise PlanningConflictError(
                f"Insufficient remaining capacity on {target_iso} ({rem:.2f}h < {effort:.2f}h)."
            )
        target_win["scheduled_hours"] = round(
            float(target_win.get("scheduled_hours", 0.0)) + effort, 4
        )
        target_win["remaining_hours"] = round(
            max(0.0, float(target_win["net_available_hours"]) - target_win["scheduled_hours"]), 4
        )
        item.scheduled_date = payload.target_date
        if item.bucket == "deferred":
            item.bucket = "should_do" if item.priority_score >= 50.0 else "optional"
        item.is_user_pinned = True

    total_sched = round(sum(float(w.get("scheduled_hours", 0.0)) for w in daily_windows), 4)
    cap_summary["daily_windows"] = daily_windows
    cap_summary["total_scheduled_hours"] = total_sched
    if cap_summary.get("total_net_available_hours") is not None:
        cap_summary["total_remaining_hours"] = round(
            max(0.0, float(cap_summary["total_net_available_hours"]) - total_sched), 4
        )
    plan.capacity_summary_json = cap_summary

    meta = dict(plan.metadata_json or {})
    adjustments = list(meta.get("adjustments", []))
    adjustments.append(
        {
            "item_id": str(item.id),
            "action": payload.action,
            "from_date": old_date_str,
            "to_date": item.scheduled_date.isoformat() if item.scheduled_date else None,
            "from_bucket": old_bucket,
            "to_bucket": item.bucket,
            "reason": payload.reason.strip(),
            "adjusted_at": now.isoformat(),
        }
    )
    meta["adjustments"] = adjustments
    plan.metadata_json = meta
    plan.plan_version += 1
    db.flush()

    record_audit_event(
        db,
        actor_id=user.id,
        event_type="planning_plan.adjusted",
        entity_type="planning_plan",
        entity_id=plan.id,
        metadata={
            "item_id": str(item.id),
            "action": payload.action,
            "plan_version": plan.plan_version,
        },
    )
    return _to_response(plan)


def approve_planning_proposal(
    db: Session,
    *,
    user: User,
    proposal_id: uuid.UUID,
    expected_version: int,
    note: str | None = None,
) -> PlanningProposalResponse:
    """Atomically validate freshness and approve a planning proposal (no task execution)."""
    _lock_input_fence(db, user_id=user.id)
    plan = _lock_plan(db, user_id=user.id, proposal_id=proposal_id)

    # Idempotency: repeated approval of already-APPROVED proposal with matching version
    if plan.status == "APPROVED":
        if plan.plan_version == expected_version:
            return _to_response(plan)
        raise PlanningConflictError(
            f"Proposal already approved at version {plan.plan_version} "
            f"(expected {expected_version})."
        )

    if plan.status in TERMINAL_PLAN_STATES:
        raise PlanningConflictError(
            f"Proposal in terminal status '{plan.status}' cannot be approved."
        )
    if plan.plan_version != expected_version:
        raise PlanningConflictError(
            f"Version conflict (expected {expected_version}, actual {plan.plan_version})."
        )

    now = datetime.now(UTC)
    stale, exp, reason = _check_freshness(db, user=user, plan=plan, now=now)
    if exp:
        raise PlanningTerminalTransitionError(
            "Planning proposal has expired and cannot be approved.",
            proposal_id=plan.id,
            user_id=user.id,
            target_status="EXPIRED",
            reason="Proposal expired before approval.",
        )
    if stale:
        raise PlanningTerminalTransitionError(
            f"Planning proposal is stale ({reason}); regeneration is required.",
            proposal_id=plan.id,
            user_id=user.id,
            target_status="STALE",
            reason=reason or "Source data changed before approval.",
        )

    validate_plan_transition(plan.status, "APPROVED")

    # Supersede any prior APPROVED plan for the exact same window & scope
    prior_stmt = select(PlanningPlan).where(
        PlanningPlan.user_id == user.id,
        PlanningPlan.id != plan.id,
        PlanningPlan.status == "APPROVED",
        PlanningPlan.horizon == plan.horizon,
        PlanningPlan.start_date == plan.start_date,
        PlanningPlan.end_date == plan.end_date,
        PlanningPlan.scope_domain == plan.scope_domain,
        PlanningPlan.scope_goal_id == plan.scope_goal_id,
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        prior_stmt = prior_stmt.with_for_update()
    priors = list(db.scalars(prior_stmt).all())
    for prior in priors:
        validate_plan_transition(prior.status, "SUPERSEDED")
        prior.status = "SUPERSEDED"
        prior.superseded_at = now
        plan.supersedes_plan_id = prior.id
        record_audit_event(
            db,
            actor_id=user.id,
            event_type="planning_plan.superseded",
            entity_type="planning_plan",
            entity_id=prior.id,
            metadata={"superseded_by": str(plan.id)},
        )
    if priors:
        # Flush SUPERSEDED before staging APPROVED so SQLAlchemy's PK-ordered
        # unit-of-work flush cannot violate uq_planning_plans_one_approved_per_scope.
        db.flush()

    plan.status = "APPROVED"
    plan.approved_at = now
    plan.decision_by_user_id = user.id
    plan.approval_note = note.strip() if note else None
    try:
        db.flush()
    except IntegrityError as exc:
        raise PlanningConflictError("Concurrent approval scope conflict.") from exc

    record_audit_event(
        db,
        actor_id=user.id,
        event_type="planning_plan.approved",
        entity_type="planning_plan",
        entity_id=plan.id,
        metadata={
            "plan_version": plan.plan_version,
            "source_state_hash": plan.source_state_hash,
            "execution_authorized": False,
        },
    )
    return _to_response(plan)


def reject_planning_proposal(
    db: Session,
    *,
    user: User,
    proposal_id: uuid.UUID,
    expected_version: int,
    reason: str | None = None,
) -> PlanningProposalResponse:
    """Explicitly reject a planning proposal (idempotent on matching REJECTED version)."""
    plan = _lock_plan(db, user_id=user.id, proposal_id=proposal_id)

    if plan.status == "REJECTED":
        if plan.plan_version == expected_version:
            return _to_response(plan)
        raise PlanningConflictError(
            f"Proposal already rejected at version {plan.plan_version}."
        )

    if plan.status in TERMINAL_PLAN_STATES or plan.status == "APPROVED":
        raise PlanningConflictError(
            f"Proposal in status '{plan.status}' cannot be rejected."
        )
    if plan.plan_version != expected_version:
        raise PlanningConflictError(
            f"Version conflict (expected {expected_version}, actual {plan.plan_version})."
        )

    validate_plan_transition(plan.status, "REJECTED")
    now = datetime.now(UTC)
    plan.status = "REJECTED"
    plan.rejected_at = now
    plan.decision_by_user_id = user.id
    plan.rejection_reason = reason.strip() if reason else None
    db.flush()

    record_audit_event(
        db,
        actor_id=user.id,
        event_type="planning_plan.rejected",
        entity_type="planning_plan",
        entity_id=plan.id,
        metadata={"plan_version": plan.plan_version},
    )
    return _to_response(plan)


def persist_terminal_planning_state(
    *,
    session_factory: sessionmaker[Session],
    user_id: uuid.UUID,
    proposal_id: uuid.UUID,
    target_status: str,
    reason: str,
) -> None:
    """Persist EXPIRED or STALE status in an isolated transaction after caller rollback."""
    iso_db = session_factory()
    try:
        _lock_input_fence(iso_db, user_id=user_id)
        plan = _lock_plan(iso_db, user_id=user_id, proposal_id=proposal_id)
        if plan.status in ("DRAFT", "READY_FOR_REVIEW"):
            now = datetime.now(UTC)
            if target_status == "EXPIRED":
                validate_plan_transition(plan.status, "EXPIRED")
                plan.status = "EXPIRED"
                event_type = "planning_plan.expired"
            elif target_status == "STALE":
                validate_plan_transition(plan.status, "STALE")
                plan.status = "STALE"
                plan.stale_at = now
                plan.stale_reason = reason
                event_type = "planning_plan.stale"
            else:
                return
            iso_db.flush()
            record_audit_event(
                iso_db,
                actor_id=user_id,
                event_type=event_type,
                entity_type="planning_plan",
                entity_id=plan.id,
                metadata={"reason": reason},
            )
            iso_db.commit()
    except Exception:
        iso_db.rollback()
        raise
    finally:
        iso_db.close()

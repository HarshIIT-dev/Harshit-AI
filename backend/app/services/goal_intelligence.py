"""Phase 6B Goal Intelligence Engine: Proposal Generation, Validation, Approval & Application."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import correlation_id_ctx
from app.db.models import Goal, GoalMilestone, GoalMilestoneDependency, GoalProposal, User
from app.orchestration.prompts import ROLE_SYSTEM_PROMPTS, build_untrusted_user_prompt
from app.orchestration.provider import (
    ModelProvider,
    ProviderError,
    ProviderTimeoutError,
    RetryableProviderError,
    StructuredGenerationRequest,
)
from app.schemas.goal_intelligence import (
    MAX_MILESTONE_NESTING_DEPTH,
    MAX_PROPOSED_MILESTONES,
    GoalDecompositionProposal,
    GoalProposalResponse,
)
from app.schemas.personal_context import PersonalContextOptions
from app.services.audit import record_audit_event
from app.services.goal_progress import (
    DependencyValidationError,
    compute_goal_progress,
    validate_dependency_dag,
)
from app.services.goal_version import (
    GoalIntelligenceError as GoalIntelligenceError,
)
from app.services.goal_version import (
    GoalNotFoundError as GoalNotFoundError,
)
from app.services.goal_version import (
    GoalProposalConflictError as GoalProposalConflictError,
)
from app.services.goal_version import (
    GoalProposalExpiredError as GoalProposalExpiredError,
)
from app.services.goal_version import (
    GoalVersionConflictError as GoalVersionConflictError,
)
from app.services.goal_version import (
    advance_goal_version,
    lock_goal_for_mutation,
)
from app.services.personal_context import build_personal_context, resolve_goal_domain

logger = logging.getLogger("paios.goal_intelligence")

DEFAULT_PROPOSAL_TTL_HOURS = 72
_PROPOSAL_MODEL_TIMEOUT_SECONDS = 45.0


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _validate_nesting_depth(proposal: GoalDecompositionProposal) -> None:
    """Ensure parent_proposal_milestone_id refs are valid and depth <= max nesting depth."""
    by_id = {m.proposal_milestone_id: m for m in proposal.milestones}
    if len(by_id) != len(proposal.milestones):
        raise GoalIntelligenceError("Duplicate proposal_milestone_id in proposal.")

    for m in proposal.milestones:
        depth = 1
        curr = m.parent_proposal_milestone_id
        seen: set[str] = {m.proposal_milestone_id}
        while curr is not None:
            if curr in seen:
                raise GoalIntelligenceError("Circular parent_proposal_milestone_id hierarchy.")
            if curr not in by_id:
                raise GoalIntelligenceError(
                    f"Unknown parent_proposal_milestone_id '{curr}'."
                )
            seen.add(curr)
            depth += 1
            if depth > MAX_MILESTONE_NESTING_DEPTH:
                raise GoalIntelligenceError(
                    f"Milestone nesting depth exceeds maximum ({MAX_MILESTONE_NESTING_DEPTH})."
                )
            curr = by_id[curr].parent_proposal_milestone_id


def _validate_and_sanitize_proposal(
    proposal: GoalDecompositionProposal,
) -> tuple[GoalDecompositionProposal, dict[str, Any]]:
    """Deterministically validate DAG, depth, counts, weights, and clamp provenance."""
    if len(proposal.milestones) > MAX_PROPOSED_MILESTONES:
        raise GoalIntelligenceError(
            f"Proposal exceeds maximum milestone count ({MAX_PROPOSED_MILESTONES})."
        )

    _validate_nesting_depth(proposal)

    node_ids = [m.proposal_milestone_id for m in proposal.milestones]
    edges: list[tuple[str, str]] = []
    clamped_count = 0
    for m in proposal.milestones:
        if m.provenance_type != "ai_inferred":
            m.provenance_type = "ai_inferred"
            clamped_count += 1
        for dep in m.depends_on:
            edges.append((m.proposal_milestone_id, dep))

    topo_order = validate_dependency_dag(node_ids=node_ids, edges=edges)
    summary = {
        "milestone_count": len(proposal.milestones),
        "dependency_count": len(edges),
        "topological_order": topo_order,
        "provenance_clamped_count": clamped_count,
    }
    return proposal, summary


def _to_proposal_response(row: GoalProposal, *, current_goal_version: int) -> GoalProposalResponse:
    now = datetime.now(UTC)
    is_expired = _as_utc(row.expires_at) <= now and row.status in (
        "DRAFTED",
        "VALIDATING",
        "READY_FOR_REVIEW",
        "APPROVED",
    )
    effective_status = "EXPIRED" if is_expired else row.status
    return GoalProposalResponse(
        id=row.id,
        goal_id=row.goal_id,
        goal_version_at_creation=row.goal_version_at_creation,
        proposal_version=row.proposal_version,
        status=effective_status,  # type: ignore[arg-type]
        model_provider=row.model_provider,
        model_name=row.model_name,
        proposal_json=dict(row.proposal_json or {}),
        validation_summary_json=dict(row.validation_summary_json or {}),
        missing_information_json=list(row.missing_information_json or []),
        failure_reason=row.failure_reason,
        expires_at=row.expires_at,
        approved_at=row.approved_at,
        applied_at=row.applied_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
        is_stale=(row.goal_version_at_creation != current_goal_version),
    )


def generate_goal_proposal(
    db: Session,
    *,
    user: User,
    goal_id: uuid.UUID,
    provider: ModelProvider,
    additional_context: str = "",
    max_retries: int = 1,
    ttl_hours: int = DEFAULT_PROPOSAL_TTL_HOURS,
) -> GoalProposalResponse:
    """Generate and deterministically validate a GoalDecompositionProposal (never mutates Goal)."""
    goal = db.scalar(select(Goal).where(Goal.id == goal_id, Goal.user_id == user.id))
    if goal is None:
        raise GoalNotFoundError("Goal not found.")

    domain = resolve_goal_domain(goal.category)
    ctx_snapshot = build_personal_context(
        db,
        user=user,
        options=PersonalContextOptions(
            scope=domain,
            goal_id=goal.id,
            max_items=5,
            max_serialized_bytes=8192,
        ),
    )

    prompt = build_untrusted_user_prompt(
        user_request=(
            f"Decompose goal '{goal.title}' (domain={domain}, priority={goal.priority}, "
            f"target_date={goal.target_date}). Description: {goal.description}"
        ),
        context_data={
            "goal_id": str(goal.id),
            "goal_version": goal.version,
            "additional_context": additional_context.strip(),
            "personal_context": ctx_snapshot.model_dump(mode="json"),
        },
    )
    req = StructuredGenerationRequest(
        agent_role="goal_intelligence",
        system_prompt=ROLE_SYSTEM_PROMPTS["goal_intelligence"],
        user_prompt=prompt,
        timeout_seconds=_PROPOSAL_MODEL_TIMEOUT_SECONDS,
    )

    attempts = 0
    last_error: str | None = None
    validated_proposal: GoalDecompositionProposal | None = None
    validation_summary: dict[str, Any] = {}

    while attempts <= max(0, min(max_retries, 2)):
        attempts += 1
        try:
            gen_res = provider.generate_structured(req, GoalDecompositionProposal)
            validated_proposal, validation_summary = _validate_and_sanitize_proposal(
                gen_res.output
            )
            last_error = None
            break
        except (ProviderTimeoutError, RetryableProviderError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempts > max_retries:
                break
        except (ProviderError, DependencyValidationError, GoalIntelligenceError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            break

    now = datetime.now(UTC)
    if validated_proposal is None:
        failed = GoalProposal(
            user_id=user.id,
            goal_id=goal.id,
            goal_version_at_creation=goal.version,
            proposal_version=1,
            status="FAILED",
            model_provider=provider.provider_name,
            model_name=provider.model_name,
            correlation_id=correlation_id_ctx.get(),
            proposal_json={},
            validation_summary_json={"attempts": attempts},
            missing_information_json=[],
            failure_reason=(last_error or "Goal proposal generation failed.")[:1000],
            expires_at=now + timedelta(hours=ttl_hours),
        )
        db.add(failed)
        db.flush()
        record_audit_event(
            db,
            actor_id=user.id,
            event_type="goal_proposal.failed",
            entity_type="goal_proposal",
            entity_id=failed.id,
            metadata={"goal_id": str(goal.id), "attempts": attempts},
        )
        return _to_proposal_response(failed, current_goal_version=goal.version)

    proposal_row = GoalProposal(
        user_id=user.id,
        goal_id=goal.id,
        goal_version_at_creation=goal.version,
        proposal_version=1,
        status="READY_FOR_REVIEW",
        model_provider=provider.provider_name,
        model_name=provider.model_name,
        correlation_id=correlation_id_ctx.get(),
        proposal_json=validated_proposal.model_dump(mode="json"),
        validation_summary_json=validation_summary,
        missing_information_json=list(validated_proposal.missing_information),
        failure_reason=None,
        expires_at=now + timedelta(hours=ttl_hours),
    )
    db.add(proposal_row)
    db.flush()
    record_audit_event(
        db,
        actor_id=user.id,
        event_type="goal_proposal.created",
        entity_type="goal_proposal",
        entity_id=proposal_row.id,
        metadata={
            "goal_id": str(goal.id),
            "milestone_count": len(validated_proposal.milestones),
        },
    )
    return _to_proposal_response(proposal_row, current_goal_version=goal.version)


def list_goal_proposals(
    db: Session,
    *,
    user_id: uuid.UUID,
    goal_id: uuid.UUID,
) -> list[GoalProposalResponse]:
    """List owner-scoped GoalProposals for a goal."""
    goal = db.scalar(select(Goal).where(Goal.id == goal_id, Goal.user_id == user_id))
    if goal is None:
        raise GoalNotFoundError("Goal not found.")
    rows = list(
        db.scalars(
            select(GoalProposal)
            .where(GoalProposal.user_id == user_id, GoalProposal.goal_id == goal_id)
            .order_by(GoalProposal.created_at.desc())
        ).all()
    )
    return [_to_proposal_response(r, current_goal_version=goal.version) for r in rows]


def get_goal_proposal(
    db: Session,
    *,
    user_id: uuid.UUID,
    goal_id: uuid.UUID,
    proposal_id: uuid.UUID,
) -> GoalProposalResponse:
    """Return a single owner-scoped GoalProposal."""
    goal = db.scalar(select(Goal).where(Goal.id == goal_id, Goal.user_id == user_id))
    if goal is None:
        raise GoalNotFoundError("Goal not found.")
    row = db.scalar(
        select(GoalProposal).where(
            GoalProposal.id == proposal_id,
            GoalProposal.goal_id == goal_id,
            GoalProposal.user_id == user_id,
        )
    )
    if row is None:
        raise GoalNotFoundError("Goal proposal not found.")
    return _to_proposal_response(row, current_goal_version=goal.version)


def approve_and_apply_proposal(
    db: Session,
    *,
    user_id: uuid.UUID,
    goal_id: uuid.UUID,
    proposal_id: uuid.UUID,
    expected_proposal_version: int,
) -> GoalProposalResponse:
    """Explicitly approve and transactionally apply a validated GoalProposal.

    Enforces ownership, optimistic concurrency, expiry, stale goal version checks,
    and DAG revalidation; never reopens already-completed milestones.
    """
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    goal = lock_goal_for_mutation(db, user_id=user_id, goal_id=goal_id)
    if goal.status == "archived":
        raise GoalProposalConflictError("Cannot apply proposal to an archived goal.")

    prop_stmt = select(GoalProposal).where(
        GoalProposal.id == proposal_id,
        GoalProposal.goal_id == goal_id,
        GoalProposal.user_id == user_id,
    )
    if is_pg:
        prop_stmt = prop_stmt.with_for_update()

    proposal_row = db.scalar(prop_stmt)
    if proposal_row is None:
        raise GoalNotFoundError("Goal proposal not found.")

    if proposal_row.status == "EXPIRED":
        raise GoalProposalConflictError("Goal proposal has expired.")

    if proposal_row.proposal_version != expected_proposal_version:
        raise GoalProposalConflictError(
            f"Proposal version conflict (expected {expected_proposal_version}, "
            f"actual {proposal_row.proposal_version})."
        )

    if proposal_row.status != "READY_FOR_REVIEW":
        raise GoalProposalConflictError(
            f"Proposal in status '{proposal_row.status}' cannot be approved/applied."
        )

    now = datetime.now(UTC)
    if _as_utc(proposal_row.expires_at) <= now:
        # Never commit caller's session; caller rolls back locks then persists expiry separately.
        raise GoalProposalExpiredError(
            "Goal proposal has expired.",
            proposal_id=proposal_row.id,
            goal_id=goal.id,
            user_id=user_id,
        )

    if goal.version != proposal_row.goal_version_at_creation:
        raise GoalProposalConflictError(
            f"Stale proposal: goal version changed from {proposal_row.goal_version_at_creation} "
            f"to {goal.version}."
        )

    parsed = GoalDecompositionProposal.model_validate(proposal_row.proposal_json)
    sanitized, _summary = _validate_and_sanitize_proposal(parsed)

    existing_ms = list(
        db.scalars(
            select(GoalMilestone).where(
                GoalMilestone.goal_id == goal.id, GoalMilestone.user_id == user_id
            )
        ).all()
    )
    max_pos = max((m.position for m in existing_ms), default=-1)
    # Create milestones in topological order so parent_milestone_id & deps exist cleanly
    by_local_id = {m.proposal_milestone_id: m for m in sanitized.milestones}
    topo_ids = validate_dependency_dag(
        node_ids=list(by_local_id.keys()),
        edges=[
            (m.proposal_milestone_id, dep)
            for m in sanitized.milestones
            for dep in m.depends_on
        ],
    )

    local_to_db_id: dict[str, uuid.UUID] = {}
    for offset, local_id in enumerate(topo_ids, start=1):
        pm = by_local_id[local_id]
        parent_uuid = (
            local_to_db_id.get(pm.parent_proposal_milestone_id)
            if pm.parent_proposal_milestone_id
            else None
        )
        needs_evidence = bool(pm.evidence_requirements) or any(
            c.criterion_type == "evidence" for c in pm.success_criteria
        )
        ms = GoalMilestone(
            user_id=user_id,
            goal_id=goal.id,
            parent_milestone_id=parent_uuid,
            title=pm.title.strip(),
            description=pm.description.strip(),
            status="pending",
            weight=float(pm.weight),
            success_criteria_json=[c.model_dump(mode="json") for c in pm.success_criteria],
            evidence_status="awaiting_evidence" if needs_evidence else "none",
            evidence_json=[],
            estimated_effort_hours=pm.estimated_effort_hours,
            provenance_type="user_confirmed",
            target_date=pm.target_date,
            position=max_pos + offset,
        )
        db.add(ms)
        db.flush()
        local_to_db_id[local_id] = ms.id

    for pm in sanitized.milestones:
        ms_uuid = local_to_db_id[pm.proposal_milestone_id]
        for dep_local in pm.depends_on:
            dep_uuid = local_to_db_id[dep_local]
            db.add(
                GoalMilestoneDependency(
                    user_id=user_id,
                    goal_id=goal.id,
                    milestone_id=ms_uuid,
                    depends_on_milestone_id=dep_uuid,
                )
            )

    proposal_row.status = "APPLIED"
    proposal_row.approved_at = now
    proposal_row.applied_at = now
    proposal_row.proposal_version += 1
    db.flush()

    progress = compute_goal_progress(db, user_id=user_id, goal=goal)
    goal.progress = (
        int(round(progress.completion_percentage))
        if progress.measurable and progress.completion_percentage is not None
        else 0
    )
    new_goal_version = advance_goal_version(
        db, goal=goal, expected_version=proposal_row.goal_version_at_creation
    )

    record_audit_event(
        db,
        actor_id=user_id,
        event_type="goal_proposal.applied",
        entity_type="goal_proposal",
        entity_id=proposal_row.id,
        metadata={
            "goal_id": str(goal.id),
            "milestones_created": len(local_to_db_id),
            "goal_version": new_goal_version,
        },
    )
    return _to_proposal_response(proposal_row, current_goal_version=goal.version)


def persist_expired_proposal(
    *,
    session_factory: sessionmaker[Session],
    user_id: uuid.UUID,
    goal_id: uuid.UUID,
    proposal_id: uuid.UUID,
) -> None:
    """Persist EXPIRED proposal state in an isolated transaction after caller rollback."""
    exp_db = session_factory()
    try:
        stmt = select(GoalProposal).where(
            GoalProposal.id == proposal_id,
            GoalProposal.goal_id == goal_id,
            GoalProposal.user_id == user_id,
        )
        if exp_db.bind is not None and exp_db.bind.dialect.name == "postgresql":
            stmt = stmt.with_for_update()
        row = exp_db.scalar(stmt)
        if row is not None and row.status == "READY_FOR_REVIEW":
            now = datetime.now(UTC)
            if _as_utc(row.expires_at) <= now:
                row.status = "EXPIRED"
                row.proposal_version = int(row.proposal_version) + 1
                exp_db.flush()
                record_audit_event(
                    exp_db,
                    actor_id=user_id,
                    event_type="goal_proposal.expired",
                    entity_type="goal_proposal",
                    entity_id=row.id,
                    metadata={"goal_id": str(goal_id)},
                )
        exp_db.commit()
    except Exception:
        exp_db.rollback()
        raise
    finally:
        exp_db.close()


def reject_goal_proposal(
    db: Session,
    *,
    user_id: uuid.UUID,
    goal_id: uuid.UUID,
    proposal_id: uuid.UUID,
    expected_proposal_version: int,
    reason: str | None = None,
) -> GoalProposalResponse:
    """Explicitly reject a GoalProposal without mutating the Goal."""
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    goal = lock_goal_for_mutation(db, user_id=user_id, goal_id=goal_id)
    if goal.status == "archived":
        raise GoalProposalConflictError("Cannot reject proposal for an archived goal.")
    prop_stmt = select(GoalProposal).where(
        GoalProposal.id == proposal_id,
        GoalProposal.goal_id == goal_id,
        GoalProposal.user_id == user_id,
    )
    if is_pg:
        prop_stmt = prop_stmt.with_for_update()

    row = db.scalar(prop_stmt)
    if row is None:
        raise GoalNotFoundError("Goal proposal not found.")
    if row.proposal_version != expected_proposal_version:
        raise GoalProposalConflictError("Proposal version conflict.")
    if row.status != "READY_FOR_REVIEW":
        raise GoalProposalConflictError(
            f"Proposal in status '{row.status}' cannot be rejected."
        )

    row.status = "REJECTED"
    row.proposal_version += 1
    if reason:
        row.failure_reason = reason.strip()[:500]
    db.flush()
    record_audit_event(
        db,
        actor_id=user_id,
        event_type="goal_proposal.rejected",
        entity_type="goal_proposal",
        entity_id=row.id,
        metadata={"goal_id": str(goal_id)},
    )
    return _to_proposal_response(row, current_goal_version=goal.version)


def submit_milestone_evidence(
    db: Session,
    *,
    user_id: uuid.UUID,
    goal_id: uuid.UUID,
    milestone_id: uuid.UUID,
    summary: str,
    reference: str | None = None,
    mark_ready_for_review: bool = True,
) -> GoalMilestone:
    """Attach user-submitted evidence to a pending, in_progress, or blocked GoalMilestone."""
    goal = lock_goal_for_mutation(db, user_id=user_id, goal_id=goal_id)
    if goal.status == "archived":
        raise GoalProposalConflictError("Cannot submit evidence for an archived goal.")

    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    ms_stmt = select(GoalMilestone).where(
        GoalMilestone.id == milestone_id,
        GoalMilestone.goal_id == goal_id,
        GoalMilestone.user_id == user_id,
    )
    if is_pg:
        ms_stmt = ms_stmt.with_for_update()

    ms = db.scalar(ms_stmt)
    if ms is None:
        raise GoalNotFoundError("Goal milestone not found.")
    if ms.status == "completed":
        raise GoalProposalConflictError(
            "Cannot submit evidence for a completed milestone; reopen it first if needed."
        )
    if ms.status == "skipped":
        raise GoalProposalConflictError("Cannot submit evidence for a skipped milestone.")

    entries = list(ms.evidence_json or [])
    entries.append(
        {
            "summary": summary.strip(),
            "reference": reference.strip() if reference else None,
            "submitted_at": datetime.now(UTC).isoformat(),
        }
    )
    ms.evidence_json = entries
    if mark_ready_for_review:
        ms.evidence_status = "ready_for_review"
    elif ms.evidence_status not in ("ready_for_review", "verified"):
        ms.evidence_status = "awaiting_evidence"
    new_goal_version = advance_goal_version(db, goal=goal)
    record_audit_event(
        db,
        actor_id=user_id,
        event_type="goal_milestone.evidence_submitted",
        entity_type="goal_milestone",
        entity_id=ms.id,
        metadata={
            "goal_id": str(goal_id),
            "evidence_status": ms.evidence_status,
            "evidence_count": len(entries),
            "goal_version": new_goal_version,
        },
    )
    return ms


def update_milestone_status(
    db: Session,
    *,
    user_id: uuid.UUID,
    goal_id: uuid.UUID,
    milestone_id: uuid.UUID,
    new_status: str,
    expected_goal_version: int | None = None,
) -> GoalMilestone:
    """Deterministically update milestone status, enforcing locks, prerequisites, and evidence."""
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    goal = lock_goal_for_mutation(db, user_id=user_id, goal_id=goal_id)
    if goal.status == "archived":
        raise GoalProposalConflictError("Cannot update milestone status for an archived goal.")
    if expected_goal_version is not None and int(goal.version) != expected_goal_version:
        raise GoalVersionConflictError(
            f"Stale goal version (expected {expected_goal_version}, actual {goal.version})."
        )

    ms_stmt = select(GoalMilestone).where(
        GoalMilestone.id == milestone_id,
        GoalMilestone.goal_id == goal_id,
        GoalMilestone.user_id == user_id,
    )
    if is_pg:
        ms_stmt = ms_stmt.with_for_update()

    ms = db.scalar(ms_stmt)
    if ms is None:
        raise GoalNotFoundError("Goal milestone not found.")

    if new_status == "completed":
        if ms.evidence_status == "awaiting_evidence":
            raise GoalProposalConflictError(
                "Cannot mark milestone completed while evidence_status is 'awaiting_evidence'."
            )
        prereq_ids = list(
            db.scalars(
                select(GoalMilestoneDependency.depends_on_milestone_id).where(
                    GoalMilestoneDependency.milestone_id == ms.id,
                    GoalMilestoneDependency.goal_id == goal_id,
                    GoalMilestoneDependency.user_id == user_id,
                )
            ).all()
        )
        if prereq_ids:
            prereq_stmt = select(GoalMilestone.status).where(
                GoalMilestone.id.in_(prereq_ids),
                GoalMilestone.user_id == user_id,
            )
            if is_pg:
                prereq_stmt = prereq_stmt.with_for_update()
            prereq_statuses = list(db.scalars(prereq_stmt).all())
            if any(st != "completed" for st in prereq_statuses):
                raise GoalProposalConflictError(
                    "Cannot complete milestone before all prerequisite milestones are completed."
                )
        ms.completed_at = datetime.now(UTC)
        if ms.evidence_status == "ready_for_review":
            ms.evidence_status = "verified"
    else:
        ms.completed_at = None

    ms.status = new_status
    db.flush()

    progress = compute_goal_progress(db, user_id=user_id, goal=goal)
    goal.progress = (
        int(round(progress.completion_percentage))
        if progress.measurable and progress.completion_percentage is not None
        else 0
    )
    new_goal_version = advance_goal_version(
        db, goal=goal, expected_version=expected_goal_version
    )

    record_audit_event(
        db,
        actor_id=user_id,
        event_type="goal_milestone.status_updated",
        entity_type="goal_milestone",
        entity_id=ms.id,
        metadata={
            "goal_id": str(goal_id),
            "status": new_status,
            "goal_version": new_goal_version,
        },
    )
    return ms

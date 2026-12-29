"""Owner-scoped Phase 6D.2 Planning Lifecycle, Review & Approval API routes."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.db.models import User
from app.db.session import get_db
from app.schemas.planning import (
    CapacitySettingsState,
    CapacitySettingsUpdateRequest,
    PlanningHorizon,
    PlanningProposalAdjustRequest,
    PlanningProposalDecisionRequest,
    PlanningProposalGenerateRequest,
    PlanningProposalListResponse,
    PlanningProposalResponse,
    PlanStatus,
)
from app.services.planning_context import PlanningValidationError
from app.services.planning_lifecycle import (
    PlanningConflictError,
    PlanningNotFoundError,
    PlanningTerminalTransitionError,
)
from app.services.planning_service import (
    adjust_planning_proposal,
    approve_planning_proposal,
    generate_planning_proposal,
    get_capacity_settings,
    get_planning_proposal,
    list_planning_proposals,
    persist_terminal_planning_state,
    refresh_planning_proposal_freshness,
    reject_planning_proposal,
    upsert_capacity_settings,
)
from app.workers.planning_report import PlanningReport, build_planning_report

router = APIRouter(prefix="/planning", tags=["planning"])

_ALLOWED_LIST_PARAMS = frozenset({"horizon", "status", "limit", "offset"})


def _reject_unknown_params(request: Request, allowed: frozenset[str]) -> None:
    unknown = sorted(set(request.query_params.keys()) - allowed)
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unsupported query parameter(s): {', '.join(unknown)}",
        )


def _handle_terminal_error(
    request: Request, db: Session, exc: PlanningTerminalTransitionError
) -> None:
    db.rollback()
    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is not None:
        persist_terminal_planning_state(
            session_factory=session_factory,
            user_id=exc.user_id,
            proposal_id=exc.proposal_id,
            target_status=exc.target_status,
            reason=exc.reason,
        )


@router.get(
    "/capacity",
    response_model=CapacitySettingsState,
    summary="Get owner capacity settings",
)
def get_capacity_endpoint(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> CapacitySettingsState:
    """Return owner's configured planning capacity without inventing defaults."""
    return get_capacity_settings(db, user_id=user.id)


@router.patch(
    "/capacity",
    response_model=CapacitySettingsState,
    summary="Update owner capacity settings",
)
def update_capacity_endpoint(
    payload: CapacitySettingsUpdateRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> CapacitySettingsState:
    """Create or update explicit capacity settings with optimistic version check."""
    try:
        return upsert_capacity_settings(db, user_id=user.id, payload=payload)
    except PlanningConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post(
    "/proposals",
    response_model=PlanningProposalResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate deterministic planning proposal",
)
def generate_proposal_endpoint(
    payload: PlanningProposalGenerateRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> PlanningProposalResponse:
    """Generate and persist a deterministic planning proposal for review."""
    try:
        return generate_planning_proposal(db, user=user, payload=payload)
    except PlanningValidationError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    except PlanningNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get(
    "/proposals",
    response_model=PlanningProposalListResponse,
    summary="List owner planning proposals",
)
def list_proposals_endpoint(
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    horizon: Annotated[PlanningHorizon | None, Query()] = None,
    status_filter: Annotated[PlanStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PlanningProposalListResponse:
    """List owner-scoped planning proposals."""
    _reject_unknown_params(request, _ALLOWED_LIST_PARAMS)
    return list_planning_proposals(
        db,
        user=user,
        horizon=horizon,
        status_filter=status_filter,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/proposals/{proposal_id}",
    response_model=PlanningProposalResponse,
    summary="Get planning proposal detail",
)
def get_proposal_endpoint(
    proposal_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> PlanningProposalResponse:
    """Retrieve a single owner-scoped proposal with live freshness check."""
    try:
        return get_planning_proposal(db, user=user, proposal_id=proposal_id)
    except PlanningNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/proposals/{proposal_id}/report", response_model=PlanningReport)
def get_proposal_report(
    proposal_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> PlanningReport:
    try:
        proposal = get_planning_proposal(db, user=user, proposal_id=proposal_id)
    except PlanningNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return build_planning_report(proposal)


@router.post(
    "/proposals/{proposal_id}/refresh",
    response_model=PlanningProposalResponse,
    summary="Check and persist proposal freshness",
)
def refresh_proposal_endpoint(
    proposal_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> PlanningProposalResponse:
    """Evaluate freshness against current inputs and persist STALE/EXPIRED if needed."""
    try:
        return refresh_planning_proposal_freshness(db, user=user, proposal_id=proposal_id)
    except PlanningNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PlanningConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.patch(
    "/proposals/{proposal_id}/adjust",
    response_model=PlanningProposalResponse,
    summary="Apply bounded review adjustment",
)
def adjust_proposal_endpoint(
    proposal_id: uuid.UUID,
    payload: PlanningProposalAdjustRequest,
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> PlanningProposalResponse:
    """Apply a bounded manual adjustment (move_date or exclude) with full constraint checks."""
    try:
        return adjust_planning_proposal(
            db, user=user, proposal_id=proposal_id, payload=payload
        )
    except PlanningNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PlanningTerminalTransitionError as exc:
        _handle_terminal_error(request, db, exc)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except PlanningConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post(
    "/proposals/{proposal_id}/approve",
    response_model=PlanningProposalResponse,
    summary="Approve planning proposal (plan decision only)",
)
def approve_proposal_endpoint(
    proposal_id: uuid.UUID,
    payload: PlanningProposalDecisionRequest,
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> PlanningProposalResponse:
    """Approve a fresh READY_FOR_REVIEW proposal (never triggers task execution)."""
    try:
        return approve_planning_proposal(
            db,
            user=user,
            proposal_id=proposal_id,
            expected_version=payload.expected_version,
            note=payload.note,
        )
    except PlanningNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PlanningTerminalTransitionError as exc:
        _handle_terminal_error(request, db, exc)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except PlanningConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post(
    "/proposals/{proposal_id}/reject",
    response_model=PlanningProposalResponse,
    summary="Reject planning proposal",
)
def reject_proposal_endpoint(
    proposal_id: uuid.UUID,
    payload: PlanningProposalDecisionRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> PlanningProposalResponse:
    """Reject a READY_FOR_REVIEW proposal without executing anything."""
    try:
        return reject_planning_proposal(
            db,
            user=user,
            proposal_id=proposal_id,
            expected_version=payload.expected_version,
            reason=payload.note,
        )
    except PlanningNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PlanningConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

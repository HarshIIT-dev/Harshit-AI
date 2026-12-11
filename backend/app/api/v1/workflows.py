"""Authenticated workflow orchestration endpoints under /api/v1/workflows."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.security import get_current_user
from app.db.models import ApprovalRequest, Goal, Plan, User, Workflow, WorkflowEvent
from app.db.session import get_db
from app.orchestration.approvals import (
    ApprovalLifecycleError,
    ApprovalValidationError,
    resolve_approval,
    revoke_approval,
)
from app.orchestration.engine import (
    cancel_workflow,
    create_and_run_workflow,
    execute_ready_workflow,
)
from app.orchestration.executor import UnauthorizedExecutionError
from app.orchestration.state_machine import (
    ConcurrentWorkflowModificationError,
    InvalidStateTransitionError,
    WorkflowState,
)
from app.schemas.common import PaginatedResponse
from app.schemas.workflows import (
    ApprovalRequestResponse,
    ApprovalResolveRequest,
    PlanResponse,
    WorkflowCreateRequest,
    WorkflowDetailResponse,
    WorkflowEventResponse,
    WorkflowResponse,
)

router = APIRouter(prefix="/workflows", tags=["workflows"])


@router.post(
    "",
    response_model=WorkflowDetailResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit and run an orchestration workflow",
)
def submit_workflow(
    payload: WorkflowCreateRequest,
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> WorkflowDetailResponse:
    """Create a persistent workflow and execute the Phase 2 deterministic orchestration pipeline."""
    if payload.goal_id is not None:
        goal_exists = db.scalar(
            select(Goal.id).where(Goal.id == payload.goal_id, Goal.user_id == user.id)
        )
        if goal_exists is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Associated goal not found.",
            )

    provider = getattr(request.app.state, "model_provider", None)
    workflow = create_and_run_workflow(
        db,
        user=user,
        original_request=payload.request,
        goal_id=payload.goal_id,
        provider=provider,
    )
    db.flush()

    loaded = db.scalar(
        select(Workflow)
        .options(
            selectinload(Workflow.agent_runs),
            selectinload(Workflow.execution_records),
            selectinload(Workflow.verification_records),
        )
        .where(Workflow.id == workflow.id, Workflow.user_id == user.id)
    )
    assert loaded is not None
    return WorkflowDetailResponse.model_validate(loaded)


@router.get("", response_model=PaginatedResponse[WorkflowResponse], summary="List workflows")
def list_workflows(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    state: Annotated[WorkflowState | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PaginatedResponse[WorkflowResponse]:
    """Return paginated workflows owned by the authenticated user."""
    filters = [Workflow.user_id == user.id]
    if state is not None:
        filters.append(Workflow.state == state.value)

    total = db.scalar(select(func.count(Workflow.id)).where(*filters)) or 0
    rows = db.scalars(
        select(Workflow)
        .where(*filters)
        .order_by(Workflow.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    return PaginatedResponse[WorkflowResponse](
        items=[WorkflowResponse.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{workflow_id}", response_model=WorkflowDetailResponse, summary="Get workflow detail")
def get_workflow(
    workflow_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> WorkflowDetailResponse:
    """Retrieve workflow detail including agent runs, executions, and verifications."""
    workflow = db.scalar(
        select(Workflow)
        .options(
            selectinload(Workflow.agent_runs),
            selectinload(Workflow.execution_records),
            selectinload(Workflow.verification_records),
        )
        .where(Workflow.id == workflow_id, Workflow.user_id == user.id)
    )
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found.")
    return WorkflowDetailResponse.model_validate(workflow)


@router.post("/{workflow_id}/cancel", response_model=WorkflowResponse, summary="Cancel workflow")
def cancel_workflow_endpoint(
    workflow_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> WorkflowResponse:
    """Cancel an eligible non-terminal workflow."""
    workflow = db.scalar(
        select(Workflow).where(Workflow.id == workflow_id, Workflow.user_id == user.id)
    )
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found.")

    try:
        cancel_workflow(db, workflow=workflow, user=user)
    except (InvalidStateTransitionError, ConcurrentWorkflowModificationError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return WorkflowResponse.model_validate(workflow)


@router.get(
    "/{workflow_id}/events",
    response_model=list[WorkflowEventResponse],
    summary="List workflow events",
)
def get_workflow_events(
    workflow_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> list[WorkflowEventResponse]:
    """Return chronological lifecycle transition events for a workflow."""
    workflow_exists = db.scalar(
        select(Workflow.id).where(Workflow.id == workflow_id, Workflow.user_id == user.id)
    )
    if workflow_exists is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found.")

    events = db.scalars(
        select(WorkflowEvent)
        .where(WorkflowEvent.workflow_id == workflow_id)
        .order_by(WorkflowEvent.created_at.asc())
    ).all()
    return [WorkflowEventResponse.model_validate(ev) for ev in events]


@router.get("/{workflow_id}/plan", response_model=PlanResponse, summary="Get workflow plan")
def get_workflow_plan(
    workflow_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> PlanResponse:
    """Return the validated plan and ordered steps for a workflow."""
    workflow_exists = db.scalar(
        select(Workflow.id).where(Workflow.id == workflow_id, Workflow.user_id == user.id)
    )
    if workflow_exists is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found.")

    plan = db.scalar(
        select(Plan).options(selectinload(Plan.steps)).where(Plan.workflow_id == workflow_id)
    )
    if plan is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Plan not found.")
    return PlanResponse.model_validate(plan)


@router.get(
    "/{workflow_id}/approvals",
    response_model=list[ApprovalRequestResponse],
    summary="List workflow approval requests",
)
def list_workflow_approvals(
    workflow_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> list[ApprovalRequestResponse]:
    """Return approval requests for a workflow owned by the authenticated user."""
    workflow_exists = db.scalar(
        select(Workflow.id).where(Workflow.id == workflow_id, Workflow.user_id == user.id)
    )
    if workflow_exists is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found.")

    approvals = db.scalars(
        select(ApprovalRequest)
        .where(
            ApprovalRequest.workflow_id == workflow_id,
            ApprovalRequest.user_id == user.id,
        )
        .order_by(ApprovalRequest.created_at.asc())
    ).all()
    return [ApprovalRequestResponse.model_validate(item) for item in approvals]


@router.get(
    "/{workflow_id}/approvals/{approval_id}",
    response_model=ApprovalRequestResponse,
    summary="Get a single approval request",
)
def get_workflow_approval(
    workflow_id: uuid.UUID,
    approval_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ApprovalRequestResponse:
    """Retrieve an approval request scoped to the authenticated workflow owner."""
    approval = db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.id == approval_id,
            ApprovalRequest.workflow_id == workflow_id,
            ApprovalRequest.user_id == user.id,
        )
    )
    if approval is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval not found.")
    return ApprovalRequestResponse.model_validate(approval)


@router.post(
    "/{workflow_id}/approvals/{approval_id}/resolve",
    response_model=ApprovalRequestResponse,
    summary="Approve or reject a pending approval request",
)
def resolve_workflow_approval(
    workflow_id: uuid.UUID,
    approval_id: uuid.UUID,
    payload: ApprovalResolveRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ApprovalRequestResponse:
    """Resolve a pending approval without automatically executing the workflow."""
    workflow = db.scalar(
        select(Workflow).where(Workflow.id == workflow_id, Workflow.user_id == user.id)
    )
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found.")

    approval = db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.id == approval_id,
            ApprovalRequest.workflow_id == workflow_id,
            ApprovalRequest.user_id == user.id,
        )
    )
    if approval is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval not found.")

    try:
        resolved = resolve_approval(
            db,
            workflow=workflow,
            approval=approval,
            user=user,
            decision=payload.decision,
        )
    except ApprovalValidationError as exc:
        db.commit()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (
        ApprovalLifecycleError,
        InvalidStateTransitionError,
        ConcurrentWorkflowModificationError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    return ApprovalRequestResponse.model_validate(resolved)


@router.post(
    "/{workflow_id}/approvals/{approval_id}/revoke",
    response_model=ApprovalRequestResponse,
    summary="Revoke a pending or approved approval request",
)
def revoke_workflow_approval(
    workflow_id: uuid.UUID,
    approval_id: uuid.UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ApprovalRequestResponse:
    """Revoke an approval request and block the workflow from execution."""
    workflow = db.scalar(
        select(Workflow).where(Workflow.id == workflow_id, Workflow.user_id == user.id)
    )
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found.")

    approval = db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.id == approval_id,
            ApprovalRequest.workflow_id == workflow_id,
            ApprovalRequest.user_id == user.id,
        )
    )
    if approval is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval not found.")

    try:
        revoked = revoke_approval(db, workflow=workflow, approval=approval, user=user)
    except (
        ApprovalLifecycleError,
        InvalidStateTransitionError,
        ConcurrentWorkflowModificationError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    return ApprovalRequestResponse.model_validate(revoked)


@router.post(
    "/{workflow_id}/execute",
    response_model=WorkflowDetailResponse,
    summary="Explicitly execute a READY workflow after approval",
)
def execute_workflow_endpoint(
    workflow_id: uuid.UUID,
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> WorkflowDetailResponse:
    """Execute an approved READY workflow using registered mock tools and verifier."""
    workflow = db.scalar(
        select(Workflow).where(Workflow.id == workflow_id, Workflow.user_id == user.id)
    )
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found.")

    provider = getattr(request.app.state, "model_provider", None)
    try:
        execute_ready_workflow(db, workflow=workflow, user=user, provider=provider)
    except (
        InvalidStateTransitionError,
        ConcurrentWorkflowModificationError,
        UnauthorizedExecutionError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    db.flush()
    loaded = db.scalar(
        select(Workflow)
        .options(
            selectinload(Workflow.agent_runs),
            selectinload(Workflow.execution_records),
            selectinload(Workflow.verification_records),
        )
        .where(Workflow.id == workflow.id, Workflow.user_id == user.id)
    )
    assert loaded is not None
    return WorkflowDetailResponse.model_validate(loaded)

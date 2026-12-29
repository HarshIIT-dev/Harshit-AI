"""Planning execution commands and history views."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from app.core.security import get_current_user
from app.db.models import ApprovalRequest, PlanningExecutionBatch, PlanningPlan, User
from app.db.session import get_db
from app.schemas.planning_execution import (
    ExecutionApprovalDecision,
    ExecutionBatchView,
    ExecutionChunkView,
    PendingExecutionApproval,
    PrepareExecutionRequest,
    ResolveUncertainRequest,
    RunExecutionRequest,
)
from app.services.planning_execution_errors import (
    ExecutionAuthorizationError,
    ExecutionConflictError,
    ExecutionNotFoundError,
    ExecutionValidationError,
)
from app.services.planning_execution_prep import (
    cancel_execution_batch,
    create_retry_batch,
    prepare_execution_batch,
    resolve_execution_approval,
)
from app.services.planning_execution_reconciliation import reconcile_execution
from app.services.planning_execution_runner import resolve_uncertain_item, run_execution_chunk
from app.workers.planning_report import ExecutionReport, build_execution_report

router = APIRouter(prefix="/planning", tags=["planning execution"])
Owner = Annotated[User, Depends(get_current_user)]
Database = Annotated[Session, Depends(get_db)]


@contextmanager
def _execution_errors() -> Iterator[None]:
    try:
        yield
    except ExecutionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ExecutionAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ExecutionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ExecutionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/proposals/{proposal_id}/prepare-execution", response_model=ExecutionBatchView)
def prepare_execution(
    proposal_id: uuid.UUID, payload: PrepareExecutionRequest, user: Owner, db: Database
) -> ExecutionBatchView:
    with _execution_errors():
        batch = prepare_execution_batch(
            db, user=user, proposal_id=proposal_id, idempotency_key=payload.idempotency_key
        )
        return _view(batch, db)


@router.post("/executions/{batch_id}/cancel", response_model=ExecutionBatchView)
def cancel_execution(batch_id: uuid.UUID, user: Owner, db: Database) -> ExecutionBatchView:
    with _execution_errors():
        return _view(cancel_execution_batch(db, user=user, batch_id=batch_id), db)


@router.post("/executions/{batch_id}/reconcile", response_model=ExecutionBatchView)
def reconcile_execution_batch(batch_id: uuid.UUID, user: Owner, db: Database) -> ExecutionBatchView:
    with _execution_errors():
        reconcile_execution(db, user_id=user.id, batch_id=batch_id)
        return get_execution(batch_id, user, db)


@router.post(
    "/executions/{batch_id}/items/{item_id}/resolve-uncertain", response_model=ExecutionBatchView
)
def resolve_uncertain_execution(
    batch_id: uuid.UUID, item_id: uuid.UUID, payload: ResolveUncertainRequest,
    user: Owner, db: Database,
) -> ExecutionBatchView:
    with _execution_errors():
        resolve_uncertain_item(
            db, user=user, batch_id=batch_id, item_id=item_id,
            resolution_outcome=payload.resolution_outcome, evidence_type=payload.evidence_type,
            proof_ref=payload.proof_ref, evidence_json=payload.evidence_json,
            supersession_reason=payload.supersession_reason,
        )
        return get_execution(batch_id, user, db)


@router.post("/executions/{batch_id}/items/{item_id}/retry", response_model=ExecutionBatchView)
def retry_execution(
    batch_id: uuid.UUID, item_id: uuid.UUID, payload: PrepareExecutionRequest,
    user: Owner, db: Database,
) -> ExecutionBatchView:
    with _execution_errors():
        batch, _ = create_retry_batch(
            db, user=user, batch_id=batch_id, item_id=item_id,
            idempotency_key=payload.idempotency_key,
        )
        return _view(batch, db)


@router.post("/executions/{batch_id}/approvals/{approval_id}/resolve")
def decide_execution_approval(
    batch_id: uuid.UUID, approval_id: uuid.UUID, payload: ExecutionApprovalDecision,
    user: Owner, db: Database,
) -> ExecutionBatchView:
    with _execution_errors():
        resolve_execution_approval(
            db, user=user, batch_id=batch_id, approval_id=approval_id, decision=payload.decision
        )
        return get_execution(batch_id, user, db)


@router.post("/executions/{batch_id}/run", response_model=ExecutionChunkView)
def run_execution(
    batch_id: uuid.UUID, payload: RunExecutionRequest, request: Request, user: Owner
) -> ExecutionChunkView:
    factory: sessionmaker[Session] | None = getattr(request.app.state, "session_factory", None)
    if factory is None:
        raise HTTPException(status_code=503, detail="Database is not configured.")
    with _execution_errors():
        result = run_execution_chunk(
            factory, user=user, batch_id=batch_id, runner_id=str(uuid.uuid4()),
            max_items=payload.max_items,
        )
        return ExecutionChunkView.model_validate(result, from_attributes=True)


def _view(batch: PlanningExecutionBatch, db: Session) -> ExecutionBatchView:
    result = ExecutionBatchView.model_validate(batch)
    result.items.sort(key=lambda item: (str(item.planning_plan_item_id), str(item.id)))
    workflow_ids = [item.workflow_id for item in result.items if item.workflow_id is not None]
    if workflow_ids:
        approvals = db.scalars(
            select(ApprovalRequest).where(
                ApprovalRequest.user_id == batch.user_id,
                ApprovalRequest.workflow_id.in_(workflow_ids),
                ApprovalRequest.status == "PENDING",
            )
        )
        pending = {approval.workflow_id: approval for approval in approvals}
        for item in result.items:
            if item.workflow_id is not None:
                approval = pending.get(item.workflow_id)
                if approval is not None:
                    item.pending_approval_id = approval.id
                    item.pending_approval = PendingExecutionApproval(
                        id=approval.id, capability=approval.capability,
                        risk_class=approval.risk_class,
                        reason=approval.reason, payload_hash=approval.payload_hash,
                    )
    return result


@router.get("/proposals/{proposal_id}/executions", response_model=list[ExecutionBatchView])
def list_executions(
    proposal_id: uuid.UUID,
    user: Owner,
    db: Database,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ExecutionBatchView]:
    plan = db.scalar(
        select(PlanningPlan.id).where(
            PlanningPlan.id == proposal_id, PlanningPlan.user_id == user.id
        )
    )
    if plan is None:
        raise HTTPException(status_code=404, detail="Planning proposal not found.")
    batches = db.scalars(
        select(PlanningExecutionBatch)
        .where(
            PlanningExecutionBatch.user_id == user.id,
            PlanningExecutionBatch.planning_plan_id == proposal_id,
        )
        .options(selectinload(PlanningExecutionBatch.items))
        .order_by(PlanningExecutionBatch.created_at.desc(), PlanningExecutionBatch.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return [_view(batch, db) for batch in batches]


@router.get("/executions/{batch_id}", response_model=ExecutionBatchView)
def get_execution(batch_id: uuid.UUID, user: Owner, db: Database) -> ExecutionBatchView:
    batch = db.scalar(
        select(PlanningExecutionBatch)
        .where(PlanningExecutionBatch.id == batch_id, PlanningExecutionBatch.user_id == user.id)
        .options(selectinload(PlanningExecutionBatch.items))
    )
    if batch is None:
        raise HTTPException(status_code=404, detail="Execution batch not found.")
    return _view(batch, db)


@router.get("/executions/{batch_id}/report", response_model=ExecutionReport)
def get_execution_report(batch_id: uuid.UUID, user: Owner, db: Database) -> ExecutionReport:
    return build_execution_report(get_execution(batch_id, user, db))

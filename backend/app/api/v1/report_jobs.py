"""Queue and retrieve local report jobs."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.v1.planning_execution import get_execution
from app.core.security import get_current_user
from app.db.models import User
from app.db.session import get_db
from app.schemas.report_jobs import ReportJobRequest, ReportJobStatus, ReportJobView, ReportKind
from app.services.planning_lifecycle import PlanningNotFoundError
from app.services.planning_service import get_planning_proposal
from app.services.report_jobs import enqueue_report_job, get_report_job, list_report_jobs

router = APIRouter(prefix="/report-jobs", tags=["report jobs"])
Owner = Annotated[User, Depends(get_current_user)]
Database = Annotated[Session, Depends(get_db)]


@router.post("", response_model=ReportJobView, status_code=202)
def create_report_job(payload: ReportJobRequest, user: Owner, db: Database) -> ReportJobView:
    if payload.kind == "planning":
        try:
            snapshot = get_planning_proposal(
                db, user=user, proposal_id=payload.source_id
            ).model_dump(mode="json")
        except PlanningNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    else:
        snapshot = get_execution(payload.source_id, user, db).model_dump(mode="json")
        for item in snapshot["items"]:
            item.pop("pending_approval", None)
            item.pop("pending_approval_id", None)
    job = enqueue_report_job(
        db, user_id=user.id, kind=payload.kind, source_id=payload.source_id, snapshot=snapshot
    )
    return ReportJobView.model_validate(job)


@router.get("", response_model=list[ReportJobView])
def list_user_report_jobs(
    user: Owner,
    db: Database,
    kind: ReportKind | None = None,
    status: ReportJobStatus | None = None,
    source_id: uuid.UUID | None = None,
    limit: int = Query(default=20, ge=1, le=100),
) -> list[ReportJobView]:
    jobs = list_report_jobs(
        db,
        user_id=user.id,
        kind=kind,
        status=status,
        source_id=source_id,
        limit=limit,
    )
    return [ReportJobView.model_validate(j) for j in jobs]


@router.get("/{job_id}", response_model=ReportJobView)
def read_report_job(job_id: uuid.UUID, user: Owner, db: Database) -> ReportJobView:
    job = get_report_job(db, user_id=user.id, job_id=job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Report job not found.")
    return ReportJobView.model_validate(job)

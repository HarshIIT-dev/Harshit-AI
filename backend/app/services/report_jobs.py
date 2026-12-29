"""Persistent local report queue and snapshot rendering."""

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import ReportJob
from app.schemas.planning import PlanningProposalResponse
from app.schemas.planning_execution import ExecutionBatchView
from app.schemas.report_jobs import ReportJobStatus, ReportKind
from app.workers.planning_report import (
    ExecutionReport,
    PlanningReport,
    build_execution_report,
    build_planning_report,
)

logger = logging.getLogger(__name__)


def enqueue_report_job(
    db: Session,
    *,
    user_id: uuid.UUID,
    kind: ReportKind,
    source_id: uuid.UUID,
    snapshot: dict[str, Any],
) -> ReportJob:
    job = ReportJob(
        user_id=user_id, kind=kind, source_id=source_id, status="QUEUED", snapshot_json=snapshot
    )
    db.add(job)
    db.flush()
    return job


def get_report_job(db: Session, *, user_id: uuid.UUID, job_id: uuid.UUID) -> ReportJob | None:
    return db.scalar(select(ReportJob).where(ReportJob.id == job_id, ReportJob.user_id == user_id))


def list_report_jobs(
    db: Session,
    *,
    user_id: uuid.UUID,
    kind: ReportKind | None = None,
    status: ReportJobStatus | None = None,
    source_id: uuid.UUID | None = None,
    limit: int = 20,
) -> list[ReportJob]:
    """List owner-scoped report jobs ordered newest-first."""
    stmt = select(ReportJob).where(ReportJob.user_id == user_id)
    if kind is not None:
        stmt = stmt.where(ReportJob.kind == kind)
    if status is not None:
        stmt = stmt.where(ReportJob.status == status)
    if source_id is not None:
        stmt = stmt.where(ReportJob.source_id == source_id)
    stmt = stmt.order_by(ReportJob.created_at.desc(), ReportJob.id.desc()).limit(limit)
    return list(db.scalars(stmt).all())


def process_next_report_job(db: Session) -> bool:
    """Render one job in the caller's transaction. A crash leaves it queued."""
    statement = (
        select(ReportJob)
        .where(ReportJob.status == "QUEUED")
        .order_by(ReportJob.created_at, ReportJob.id)
        .limit(1)
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        statement = statement.with_for_update(skip_locked=True)
    job = db.scalar(statement)
    if job is None:
        return False
    try:
        report: PlanningReport | ExecutionReport
        if job.kind == "planning":
            report = build_planning_report(
                PlanningProposalResponse.model_validate(job.snapshot_json)
            )
        else:
            report = build_execution_report(ExecutionBatchView.model_validate(job.snapshot_json))
        job.filename = report.filename
        job.markdown = report.markdown
        job.status = "COMPLETED"
    except Exception as exc:
        logger.error("Report job %s failed with %s", job.id, type(exc).__name__)
        job.status = "FAILED"
        job.error_message = "Report generation failed."
    job.completed_at = datetime.now(UTC)
    db.flush()
    return True

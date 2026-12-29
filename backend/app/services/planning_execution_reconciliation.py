"""Submit verified execution evidence to goal milestones for review."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    ExecutionRecord,
    PlanningExecutionBatch,
    PlanningExecutionItem,
    VerificationRecord,
    Workflow,
)
from app.services.goal_intelligence import submit_milestone_evidence
from app.services.goal_version import GoalIntelligenceError
from app.services.planning_execution_errors import ExecutionConflictError, ExecutionNotFoundError
from app.services.planning_service import _lock_input_fence


def reconcile_execution(db: Session, *, user_id: uuid.UUID, batch_id: uuid.UUID) -> None:
    """Reconcile eligible items in the caller's transaction without completing milestones."""
    _lock_input_fence(db, user_id=user_id)
    batch_stmt = select(PlanningExecutionBatch).where(
        PlanningExecutionBatch.id == batch_id, PlanningExecutionBatch.user_id == user_id
    )
    item_stmt = select(PlanningExecutionItem).where(
        PlanningExecutionItem.batch_id == batch_id, PlanningExecutionItem.user_id == user_id
    ).order_by(PlanningExecutionItem.goal_id, PlanningExecutionItem.id)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        batch_stmt = batch_stmt.with_for_update()
        item_stmt = item_stmt.with_for_update()
    batch = db.scalar(batch_stmt)
    if batch is None:
        raise ExecutionNotFoundError("Execution batch not found.")

    for item in db.scalars(item_stmt):
        if item.execution_status != "VERIFIED" or item.evidence_submitted:
            continue
        if item.goal_id is None or item.milestone_id is None:
            continue
        if item.workflow_id is None:
            raise ExecutionConflictError("Verified item has no workflow.")
        workflow = db.scalar(select(Workflow).where(
            Workflow.id == item.workflow_id, Workflow.user_id == user_id
        ))
        verification = db.scalar(
            select(VerificationRecord)
            .join(ExecutionRecord, ExecutionRecord.plan_step_id == VerificationRecord.plan_step_id)
            .where(
                VerificationRecord.workflow_id == item.workflow_id,
                VerificationRecord.status == "passed",
                ExecutionRecord.workflow_id == item.workflow_id,
                ExecutionRecord.attempt_number == item.attempt_number,
                ExecutionRecord.status == "succeeded",
                ExecutionRecord.verification_status == "passed",
            )
            .order_by(VerificationRecord.verified_at.desc())
            .limit(1)
        )
        if workflow is None or workflow.state != "SUCCEEDED" or verification is None:
            raise ExecutionConflictError("Verified workflow evidence is unavailable.")
        reference = f"planning-execution:{item.id}:{verification.id}"
        try:
            submit_milestone_evidence(
                db, user_id=user_id, goal_id=item.goal_id, milestone_id=item.milestone_id,
                summary="Planning execution completed and verification passed.",
                reference=reference,
            )
        except GoalIntelligenceError as exc:
            raise ExecutionConflictError(str(exc)) from exc
        item.evidence_submitted = True
        item.evidence_reference = reference
        item.progress_reconciled_at = datetime.now(UTC)
        item.execution_status = "RECONCILED"
    db.flush()

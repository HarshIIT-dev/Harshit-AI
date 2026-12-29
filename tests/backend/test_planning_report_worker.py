"""Functional tests for the local planning report generator."""

import io
import json
import uuid

from app.schemas.planning import PlanningProposalResponse
from app.schemas.planning_execution import ExecutionBatchView
from app.workers.planning_report import (
    build_execution_report,
    build_planning_report,
    main,
)
from pytest import MonkeyPatch


def _proposal() -> PlanningProposalResponse:
    return PlanningProposalResponse.model_validate(
        {
            "id": str(uuid.UUID(int=1)),
            "user_id": str(uuid.UUID(int=2)),
            "horizon": "daily",
            "start_date": "2026-12-29",
            "end_date": "2026-12-29",
            "status": "APPROVED",
            "plan_version": 1,
            "source_state_hash": "a" * 64,
            "scoring_model_version": "test",
            "expires_at": "2026-12-30T00:00:00Z",
            "created_at": "2026-12-29T00:00:00Z",
            "updated_at": "2026-12-29T00:00:00Z",
            "items": [
                {
                    "id": str(uuid.UUID(int=4)),
                    "task_title": "Second",
                    "domain": "career",
                    "bucket": "must_do",
                    "rank_position": 2,
                    "priority_score": 50,
                    "score_breakdown": {},
                    "explanation": {},
                },
                {
                    "id": str(uuid.UUID(int=3)),
                    "task_title": "First\n# heading",
                    "domain": "career",
                    "bucket": "must_do",
                    "rank_position": 1,
                    "priority_score": 60,
                    "estimated_hours": 1.5,
                    "score_breakdown": {},
                    "explanation": {},
                    "blocker_reasons": ["Waiting for input"],
                },
            ],
        }
    )


def test_report_is_deterministic_and_orders_items() -> None:
    proposal = _proposal()
    report = build_planning_report(proposal)
    assert report == build_planning_report(proposal)
    assert report.markdown.index("First") < report.markdown.index("Second")
    assert r"First \# heading" in report.markdown
    assert "1.5h" in report.markdown
    assert "Blocker: Waiting for input" in report.markdown
    assert report.filename == f"planning-{proposal.id}.md"


def test_worker_cli(monkeypatch: MonkeyPatch) -> None:
    proposal = _proposal()
    output = io.StringIO()
    monkeypatch.setattr("sys.stdin", io.StringIO(proposal.model_dump_json()))
    monkeypatch.setattr("sys.stdout", output)
    assert main() == 0
    assert output.getvalue() == build_planning_report(proposal).markdown

    errors = io.StringIO()
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"invalid": True})))
    monkeypatch.setattr("sys.stderr", errors)
    assert main() == 1
    assert "Invalid report input" in errors.getvalue()


def test_execution_report_and_cli(monkeypatch: MonkeyPatch) -> None:
    batch = ExecutionBatchView.model_validate(
        {
            "id": str(uuid.UUID(int=10)),
            "planning_plan_id": str(uuid.UUID(int=1)),
            "planning_plan_version": 2,
            "retry_of_batch_id": None,
            "status": "SUCCEEDED",
            "total_items": 1,
            "eligible_items": 1,
            "blocked_items": 0,
            "failure_reason": None,
            "created_at": "2026-12-29T00:00:00Z",
            "updated_at": "2026-12-29T01:00:00Z",
            "items": [
                {
                    "id": str(uuid.UUID(int=11)),
                    "planning_plan_item_id": str(uuid.UUID(int=3)),
                    "task_id": None,
                    "milestone_id": None,
                    "workflow_id": None,
                    "execution_status": "VERIFIED",
                    "execution_outcome": "EXECUTED",
                    "verification_outcome": "PASSED",
                    "attempt_number": 1,
                    "evidence_submitted": False,
                    "blocker_reason": None,
                }
            ],
        }
    )
    report = build_execution_report(batch)
    assert report == build_execution_report(batch)
    assert "Verification: PASSED" in report.markdown
    assert "Evidence submitted: no" in report.markdown
    output = io.StringIO()
    monkeypatch.setattr("sys.stdin", io.StringIO(batch.model_dump_json()))
    monkeypatch.setattr("sys.stdout", output)
    assert main(execution=True) == 0
    assert output.getvalue() == report.markdown

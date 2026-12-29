"""Deterministic local planning report generator.

Run with a serialized PlanningProposalResponse on standard input.
"""

from __future__ import annotations

import re
import sys
import uuid
from argparse import ArgumentParser

from pydantic import BaseModel, ValidationError

from app.schemas.planning import PlanningProposalResponse
from app.schemas.planning_execution import ExecutionBatchView


class PlanningReport(BaseModel):
    proposal_id: uuid.UUID
    filename: str
    media_type: str = "text/markdown"
    markdown: str


class ExecutionReport(BaseModel):
    batch_id: uuid.UUID
    filename: str
    media_type: str = "text/markdown"
    markdown: str


def _inline(value: str) -> str:
    single_line = " ".join(value.split())
    return re.sub(r"([\\`*_{}\[\]<>#|])", r"\\\1", single_line)


def build_planning_report(proposal: PlanningProposalResponse) -> PlanningReport:
    """Render a proposal snapshot without changing its state."""
    lines = [
        "# Planning report",
        "",
        f"- Proposal: {proposal.id}",
        f"- Version: {proposal.plan_version}",
        f"- Status: {proposal.status}",
        f"- Horizon: {proposal.horizon}",
        f"- Period: {proposal.start_date} to {proposal.end_date}",
    ]
    if proposal.is_stale or proposal.is_expired:
        reason = _inline(proposal.freshness_reason or "Snapshot is no longer current")
        lines.append(f"- Freshness: {reason}")
    for bucket in ("must_do", "should_do", "optional", "deferred", "blocked"):
        items = sorted(
            (item for item in proposal.items if item.bucket == bucket),
            key=lambda item: (item.rank_position, str(item.id)),
        )
        if not items:
            continue
        lines.extend(["", f"## {bucket.replace('_', ' ').title()}", ""])
        for item in items:
            effort = (
                f"{item.estimated_hours:g}h" if item.estimated_hours is not None else "No estimate"
            )
            scheduled = str(item.scheduled_date) if item.scheduled_date else "Unscheduled"
            lines.append(
                f"- {item.rank_position}. {_inline(item.task_title)} · "
                f"{item.domain} · {scheduled} · {effort}"
            )
            for reason in item.blocker_reasons:
                lines.append(f"  - Blocker: {_inline(reason)}")
    if not proposal.items:
        lines.extend(["", "No planning items."])
    return PlanningReport(
        proposal_id=proposal.id,
        filename=f"planning-{proposal.id}.md",
        markdown="\n".join(lines) + "\n",
    )


def build_execution_report(batch: ExecutionBatchView) -> ExecutionReport:
    """Render the recorded state of an execution batch."""
    lines = [
        "# Execution report",
        "",
        f"- Batch: {batch.id}",
        f"- Proposal: {batch.planning_plan_id}",
        f"- Proposal version: {batch.planning_plan_version}",
        f"- Status: {_inline(batch.status)}",
        f"- Items: {batch.total_items} ({batch.eligible_items} eligible, "
        f"{batch.blocked_items} blocked)",
        f"- Last updated: {batch.updated_at.isoformat()}",
    ]
    if batch.retry_of_batch_id:
        lines.append(f"- Retry of: {batch.retry_of_batch_id}")
    if batch.failure_reason:
        lines.append(f"- Failure reason: {_inline(batch.failure_reason)}")
    if batch.items:
        lines.extend(["", "## Items", ""])
    else:
        lines.extend(["", "No execution items."])
    for item in sorted(batch.items, key=lambda row: (str(row.planning_plan_item_id), str(row.id))):
        lines.extend(
            [
                f"### Item {item.id}",
                "",
                f"- Plan item: {item.planning_plan_item_id}",
                f"- Status: {_inline(item.execution_status)}",
                f"- Outcome: {_inline(item.execution_outcome)}",
                f"- Verification: {_inline(item.verification_outcome)}",
                f"- Attempt: {item.attempt_number}",
                f"- Evidence submitted: {'yes' if item.evidence_submitted else 'no'}",
            ]
        )
        if item.blocker_reason:
            lines.append(f"- Blocker: {_inline(item.blocker_reason)}")
        lines.append("")
    return ExecutionReport(
        batch_id=batch.id,
        filename=f"execution-{batch.id}.md",
        markdown="\n".join(lines).rstrip() + "\n",
    )


def main(*, execution: bool = False) -> int:
    try:
        raw = sys.stdin.read()
        if execution:
            markdown = build_execution_report(ExecutionBatchView.model_validate_json(raw)).markdown
        else:
            markdown = build_planning_report(
                PlanningProposalResponse.model_validate_json(raw)
            ).markdown
    except ValidationError as exc:
        print(f"Invalid report input: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(markdown)
    return 0


if __name__ == "__main__":
    parser = ArgumentParser(description="Render a planning or execution snapshot as Markdown.")
    parser.add_argument(
        "--execution", action="store_true", help="Read an execution batch snapshot."
    )
    raise SystemExit(main(execution=parser.parse_args().execution))

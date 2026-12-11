"""Minimal mock tool executor with authorization, timeout, and idempotency guards."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import ExecutionRecord, PlanStep, Workflow
from app.orchestration.plan_validator import TOOL_MANIFESTS
from app.orchestration.policy import compute_step_payload_hash
from app.orchestration.state_machine import WorkflowState


class UnauthorizedExecutionError(Exception):
    """Raised when execution is attempted without ALLOW policy or valid workflow state."""


class DuplicateExecutionError(Exception):
    """Raised when a step or idempotency key has already been executed."""


class ExecutionFailedError(Exception):
    """Raised when tool execution fails or times out."""


def _mock_search(args: dict[str, Any]) -> dict[str, Any]:
    if args.get("simulate_error"):
        raise RuntimeError("Simulated mock search failure.")
    return {
        "tool": "research.mock_search",
        "mock": True,
        "query": str(args.get("query", "")),
        "results": [{"title": "Mock Result 1", "snippet": "Deterministic mock evidence item."}],
    }


def _mock_workspace_list(args: dict[str, Any]) -> dict[str, Any]:
    if args.get("simulate_error"):
        raise RuntimeError("Simulated mock workspace list failure.")
    return {
        "tool": "workspace.mock_list",
        "mock": True,
        "entries": ["README.md", "docs/PRD.md"],
    }


def _mock_task_create_or_update(args: dict[str, Any]) -> dict[str, Any]:
    if args.get("simulate_error"):
        raise RuntimeError("Simulated mock task operation failure.")
    return {
        "tool": "task.mock_create_or_update",
        "mock": True,
        "title": str(args.get("title", "Mock task")),
        "applied": True,
    }


def _mock_artifact_create(args: dict[str, Any]) -> dict[str, Any]:
    if args.get("simulate_error"):
        raise RuntimeError("Simulated mock artifact creation failure.")
    return {
        "tool": "artifact.mock_create",
        "mock": True,
        "title": str(args.get("title", "Mock Artifact")),
        "kind": str(args.get("kind", "summary")),
        "created": True,
    }


_MOCK_TOOL_REGISTRY: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "research.mock_search": _mock_search,
    "workspace.mock_list": _mock_workspace_list,
    "task.mock_create_or_update": _mock_task_create_or_update,
    "artifact.mock_create": _mock_artifact_create,
}


def execute_plan_step(
    db: Session,
    *,
    workflow: Workflow,
    step: PlanStep,
    timeout_seconds: float = 5.0,
    approved: bool = False,
) -> ExecutionRecord:
    """Execute a single authorized PlanStep using registered mock tools only."""
    if WorkflowState(workflow.state) != WorkflowState.RUNNING:
        raise UnauthorizedExecutionError(
            f"Cannot execute step '{step.step_key}' while workflow is in state '{workflow.state}'."
        )

    if step.policy_decision == "ALLOW":
        manifest = TOOL_MANIFESTS.get(step.tool_name)
        if manifest is None or manifest != (step.required_capability, step.risk_class):
            raise UnauthorizedExecutionError(
                f"Tool '{step.tool_name}' manifest mismatch for step '{step.step_key}'."
            )
    elif step.policy_decision == "REQUIRE_APPROVAL":
        if not approved:
            raise UnauthorizedExecutionError(
                f"Step '{step.step_key}' requires verified human approval before execution."
            )
    else:
        raise UnauthorizedExecutionError(
            f"Step '{step.step_key}' is not authorized (policy_decision={step.policy_decision})."
        )

    tool_fn = _MOCK_TOOL_REGISTRY.get(step.tool_name)
    if tool_fn is None:
        raise UnauthorizedExecutionError(
            f"Tool '{step.tool_name}' is not in the registered mock tool allowlist."
        )

    active_or_done = db.scalar(
        select(ExecutionRecord).where(
            ExecutionRecord.plan_step_id == step.id,
            ExecutionRecord.status.in_(["started", "succeeded"]),
        )
    )
    if active_or_done is not None:
        raise DuplicateExecutionError(f"Duplicate execution prevented for step '{step.step_key}'.")

    max_attempt = (
        db.scalar(
            select(func.max(ExecutionRecord.attempt_number)).where(
                ExecutionRecord.plan_step_id == step.id
            )
        )
        or 0
    )
    attempt_number = max_attempt + 1
    idempotency_key = f"{workflow.id}:{step.id}:attempt:{attempt_number}"
    payload_hash = compute_step_payload_hash(step)

    step.status = "running"
    record = ExecutionRecord(
        workflow_id=workflow.id,
        plan_id=step.plan_id,
        plan_step_id=step.id,
        attempt_number=attempt_number,
        idempotency_key=idempotency_key,
        tool_name=step.tool_name,
        input_payload_hash=payload_hash,
        status="started",
    )
    try:
        with db.begin_nested():
            db.add(record)
            db.flush()
    except IntegrityError as exc:
        raise DuplicateExecutionError(
            f"Concurrent duplicate execution prevented for step '{step.step_key}'."
        ) from exc

    args = dict(step.tool_args_json or {})
    if args.get("simulate_timeout"):
        record.status = "timed_out"
        record.error_message = f"Tool '{step.tool_name}' exceeded {timeout_seconds}s timeout."
        record.finished_at = datetime.now(UTC)
        step.status = "failed"
        db.flush()
        raise ExecutionFailedError(record.error_message)

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(tool_fn, args)
            output = future.result(timeout=timeout_seconds)
    except FuturesTimeoutError as exc:
        record.status = "timed_out"
        record.error_message = f"Tool '{step.tool_name}' exceeded {timeout_seconds}s timeout."
        record.finished_at = datetime.now(UTC)
        step.status = "failed"
        db.flush()
        raise ExecutionFailedError(record.error_message) from exc
    except Exception as exc:
        record.status = "failed"
        record.error_message = str(exc)
        record.finished_at = datetime.now(UTC)
        step.status = "failed"
        db.flush()
        raise ExecutionFailedError(record.error_message) from exc

    record.status = "succeeded"
    record.output_json = output
    record.finished_at = datetime.now(UTC)
    db.flush()
    return record

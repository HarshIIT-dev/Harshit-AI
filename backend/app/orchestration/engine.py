"""Workflow orchestration engine: state machine, agents, policy, executor, and verifier."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.models import (
    ApprovalRequest,
    ExecutionRecord,
    Plan,
    PlanStep,
    User,
    VerificationRecord,
    Workflow,
    WorkflowEvent,
)
from app.orchestration.agents import (
    OrchestratorClassifyInput,
    OrchestratorClassifyOutput,
    PlannerInput,
    PlannerOutput,
    ResearcherInput,
    ResearcherOutput,
    StrategistInput,
    StrategistOutput,
    VerifierInput,
    VerifierOutput,
    run_agent,
)
from app.orchestration.approvals import ApprovalValidationError, verify_and_consume_approval
from app.orchestration.executor import (
    DuplicateExecutionError,
    ExecutionFailedError,
    UnauthorizedExecutionError,
    execute_plan_step,
)
from app.orchestration.plan_validator import validate_proposed_plan
from app.orchestration.policy import compute_step_payload_hash, evaluate_step_policy
from app.orchestration.prompts import build_untrusted_user_prompt
from app.orchestration.provider import DeterministicMockProvider, ModelProvider, ProviderError
from app.orchestration.state_machine import (
    TERMINAL_STATES,
    InvalidStateTransitionError,
    WorkflowState,
    transition_workflow,
)
from app.services.audit import record_audit_event
from app.services.memory import MemoryNotFoundError
from app.services.memory_context import build_workflow_memory_context


def _fail_workflow(
    db: Session,
    workflow: Workflow,
    *,
    reason: str,
    error_class: str,
) -> Workflow:
    workflow.failure_info_json = {"error_class": error_class, "reason": reason}
    workflow.current_step = None
    transition_workflow(
        db,
        workflow,
        WorkflowState.FAILED,
        event_type="workflow.failed",
        reason=reason,
        metadata={"error_class": error_class},
    )
    record_audit_event(
        db,
        actor_id=workflow.user_id,
        event_type="workflow.failed",
        entity_type="workflow",
        entity_id=workflow.id,
        metadata={"error_class": error_class},
    )
    return workflow


def create_and_run_workflow(
    db: Session,
    *,
    user: User,
    original_request: str,
    goal_id: uuid.UUID | None = None,
    provider: ModelProvider | None = None,
) -> Workflow:
    """Create a persistent workflow and drive it deterministically through Phase 2 lifecycle."""
    active_provider = provider or DeterministicMockProvider()

    workflow = Workflow(
        user_id=user.id,
        goal_id=goal_id,
        original_request=original_request.strip(),
        state=WorkflowState.CREATED.value,
        state_version=1,
        metadata_json={"provider": active_provider.provider_name},
    )
    db.add(workflow)
    db.flush()

    db.add(
        WorkflowEvent(
            workflow_id=workflow.id,
            from_state=None,
            to_state=WorkflowState.CREATED.value,
            event_type="workflow.created",
            reason="Workflow created by user request.",
        )
    )
    record_audit_event(
        db,
        actor_id=user.id,
        event_type="workflow.created",
        entity_type="workflow",
        entity_id=workflow.id,
    )
    db.flush()

    # 0.5 Retrieve owner-scoped untrusted memory context (never injected into Verifier)
    memory_payload = None
    try:
        mem_pkg = build_workflow_memory_context(
            db,
            user_id=user.id,
            query=workflow.original_request,
            workflow_id=workflow.id,
            goal_id=goal_id,
        )
        memory_payload = mem_pkg.to_prompt_payload()
    except MemoryNotFoundError as exc:
        return _fail_workflow(db, workflow, reason=str(exc), error_class="MemoryNotFoundError")
    except SQLAlchemyError:
        raise
    except Exception as exc:
        record_audit_event(
            db,
            actor_id=user.id,
            event_type="memory.retrieval_skipped",
            entity_type="workflow",
            entity_id=workflow.id,
            metadata={"error_class": type(exc).__name__},
        )
        memory_payload = None

    # 1. VALIDATING: Orchestrator classifies request
    workflow.current_step = "orchestrator.classify"
    transition_workflow(
        db,
        workflow,
        WorkflowState.VALIDATING,
        event_type="workflow.validating",
        reason="Classifying request intent.",
    )
    try:
        classification = run_agent(
            db,
            workflow,
            role="orchestrator",
            agent_input=OrchestratorClassifyInput(
                workflow_id=str(workflow.id),
                original_request=workflow.original_request,
            ),
            response_schema=OrchestratorClassifyOutput,
            provider=active_provider,
            user_prompt=build_untrusted_user_prompt(
                user_request=workflow.original_request,
                memory_context=memory_payload,
            ),
        )
    except ProviderError as exc:
        return _fail_workflow(db, workflow, reason=str(exc), error_class=type(exc).__name__)

    workflow.intent_classification = classification.intent

    # 2. PLANNING: Researcher -> Strategist -> Planner
    transition_workflow(
        db,
        workflow,
        WorkflowState.PLANNING,
        event_type="workflow.planning",
        reason="Gathering evidence, analyzing options, and proposing plan.",
    )
    try:
        workflow.current_step = "researcher.gather"
        research = run_agent(
            db,
            workflow,
            role="researcher",
            agent_input=ResearcherInput(
                workflow_id=str(workflow.id),
                original_request=workflow.original_request,
            ),
            response_schema=ResearcherOutput,
            provider=active_provider,
            user_prompt=build_untrusted_user_prompt(
                user_request=workflow.original_request,
                memory_context=memory_payload,
            ),
        )

        recommendation = "Proceed safely."
        if classification.requires_strategy:
            workflow.current_step = "strategist.analyze"
            strategy = run_agent(
                db,
                workflow,
                role="strategist",
                agent_input=StrategistInput(
                    workflow_id=str(workflow.id),
                    original_request=workflow.original_request,
                    research_findings=research.findings,
                ),
                response_schema=StrategistOutput,
                provider=active_provider,
                user_prompt=build_untrusted_user_prompt(
                    user_request=workflow.original_request,
                    context_data={"research_findings": research.findings},
                    memory_context=memory_payload,
                ),
            )
            recommendation = strategy.recommendation

        workflow.current_step = "planner.propose"
        proposed_plan = run_agent(
            db,
            workflow,
            role="planner",
            agent_input=PlannerInput(
                workflow_id=str(workflow.id),
                original_request=workflow.original_request,
                recommendation=recommendation,
            ),
            response_schema=PlannerOutput,
            provider=active_provider,
            user_prompt=build_untrusted_user_prompt(
                user_request=workflow.original_request,
                context_data={"recommendation": recommendation},
                memory_context=memory_payload,
            ),
        )
    except ProviderError as exc:
        return _fail_workflow(db, workflow, reason=str(exc), error_class=type(exc).__name__)

    # 3. Deterministic Plan Validation (outside LLM)
    validation_errors = validate_proposed_plan(proposed_plan)
    plan = Plan(
        workflow_id=workflow.id,
        goal=proposed_plan.goal,
        validation_status="rejected" if validation_errors else "valid",
        validation_errors_json=validation_errors,
    )
    db.add(plan)
    db.flush()

    if validation_errors:
        return _fail_workflow(
            db,
            workflow,
            reason=f"Plan validation rejected: {'; '.join(validation_errors)}",
            error_class="PlanValidationError",
        )

    persisted_steps: list[PlanStep] = []
    for idx, step_in in enumerate(proposed_plan.steps, start=1):
        step = PlanStep(
            plan_id=plan.id,
            step_key=step_in.step_key,
            step_order=idx,
            title=step_in.title,
            description=step_in.description,
            dependencies_json=step_in.dependencies,
            required_capability=step_in.required_capability,
            risk_class=step_in.risk_class,
            expected_output=step_in.expected_output,
            verification_criteria=step_in.verification_criteria,
            tool_name=step_in.tool_name,
            tool_args_json=dict(step_in.tool_args),
            status="planned",
        )
        db.add(step)
        persisted_steps.append(step)
    db.flush()

    # 4. Deterministic Policy Evaluation (outside LLM)
    denied_reasons: list[str] = []
    approval_steps: list[tuple[PlanStep, str]] = []

    for step in persisted_steps:
        evaluation = evaluate_step_policy(user=user, workflow=workflow, step=step)
        step.policy_decision = evaluation.decision
        step.policy_reason = evaluation.reason

        if evaluation.decision == "DENY":
            step.status = "blocked"
            denied_reasons.append(f"{step.step_key}: {evaluation.reason}")
        elif evaluation.decision == "REQUIRE_APPROVAL":
            step.status = "awaiting_approval"
            approval_steps.append((step, evaluation.reason))
        else:
            step.status = "approved"
    db.flush()

    if denied_reasons:
        reason = "; ".join(denied_reasons)
        workflow.failure_info_json = {"error_class": "PolicyDenied", "reason": reason}
        workflow.current_step = None
        transition_workflow(
            db,
            workflow,
            WorkflowState.BLOCKED,
            event_type="workflow.blocked",
            reason=reason,
        )
        record_audit_event(
            db,
            actor_id=user.id,
            event_type="workflow.blocked",
            entity_type="workflow",
            entity_id=workflow.id,
            metadata={"reason": reason},
        )
        return workflow

    if approval_steps:
        for step, reason in approval_steps:
            db.add(
                ApprovalRequest(
                    workflow_id=workflow.id,
                    plan_id=plan.id,
                    plan_step_id=step.id,
                    user_id=user.id,
                    capability=step.required_capability,
                    risk_class=step.risk_class,
                    action_payload_json={
                        "tool_name": step.tool_name,
                        "required_capability": step.required_capability,
                        "tool_args": dict(step.tool_args_json or {}),
                    },
                    payload_hash=compute_step_payload_hash(step),
                    reason=reason,
                    status="PENDING",
                    expires_at=datetime.now(UTC) + timedelta(hours=24),
                )
            )
        workflow.current_step = approval_steps[0][0].step_key
        transition_workflow(
            db,
            workflow,
            WorkflowState.WAITING_APPROVAL,
            event_type="approval.requested",
            reason="One or more plan steps require human approval.",
        )
        record_audit_event(
            db,
            actor_id=user.id,
            event_type="workflow.waiting_approval",
            entity_type="workflow",
            entity_id=workflow.id,
        )
        return workflow

    # 5. READY -> execute and verify
    transition_workflow(
        db,
        workflow,
        WorkflowState.READY,
        event_type="workflow.ready",
        reason="All plan steps validated and approved by policy.",
    )
    return execute_ready_workflow(
        db,
        workflow=workflow,
        user=user,
        provider=active_provider,
        summary_prefix=classification.summary,
    )


def execute_ready_workflow(
    db: Session,
    *,
    workflow: Workflow,
    user: User,
    provider: ModelProvider | None = None,
    summary_prefix: str = "Approved workflow executed.",
) -> Workflow:
    """Execute a READY workflow after fresh policy, plan, and approval checks."""
    if workflow.user_id != user.id:
        raise UnauthorizedExecutionError("Only the workflow owner can execute this workflow.")
    if WorkflowState(workflow.state) != WorkflowState.READY:
        raise InvalidStateTransitionError(WorkflowState(workflow.state), WorkflowState.RUNNING)

    active_provider = provider or DeterministicMockProvider()
    plan = db.scalar(select(Plan).where(Plan.workflow_id == workflow.id))
    if plan is None or plan.validation_status != "valid":
        return _fail_workflow(
            db,
            workflow,
            reason="Workflow lacks a valid persisted plan.",
            error_class="IncompletePlanError",
        )

    persisted_steps = list(
        db.scalars(
            select(PlanStep).where(PlanStep.plan_id == plan.id).order_by(PlanStep.step_order.asc())
        ).all()
    )
    if not persisted_steps:
        return _fail_workflow(
            db,
            workflow,
            reason="Cannot execute workflow with zero plan steps.",
            error_class="IncompletePlanError",
        )

    transition_workflow(
        db,
        workflow,
        WorkflowState.RUNNING,
        event_type="workflow.running",
        reason="Executing approved mock plan steps.",
    )

    executed_records: dict[uuid.UUID, ExecutionRecord] = {}
    for step in persisted_steps:
        workflow.current_step = step.step_key

        # Fresh policy evaluation immediately before each step
        evaluation = evaluate_step_policy(user=user, workflow=workflow, step=step)
        step.policy_decision = evaluation.decision
        step.policy_reason = evaluation.reason

        if evaluation.decision == "DENY":
            step.status = "blocked"
            workflow.failure_info_json = {
                "error_class": "PolicyDenied",
                "reason": evaluation.reason,
            }
            workflow.current_step = None
            transition_workflow(
                db,
                workflow,
                WorkflowState.BLOCKED,
                event_type="workflow.blocked",
                reason=evaluation.reason,
            )
            return workflow

        approved = False
        if evaluation.decision == "REQUIRE_APPROVAL":
            try:
                verify_and_consume_approval(
                    db, user=user, workflow=workflow, plan=plan, step=step
                )
                approved = True
            except ApprovalValidationError as exc:
                step.status = "blocked"
                return _fail_workflow(
                    db, workflow, reason=str(exc), error_class="ApprovalValidationError"
                )

        try:
            exec_record = execute_plan_step(
                db, workflow=workflow, step=step, approved=approved
            )
            executed_records[step.id] = exec_record
        except (ExecutionFailedError, UnauthorizedExecutionError, DuplicateExecutionError) as exc:
            return _fail_workflow(db, workflow, reason=str(exc), error_class=type(exc).__name__)

    # VERIFYING: Independent verifier must pass all steps before SUCCEEDED
    transition_workflow(
        db,
        workflow,
        WorkflowState.VERIFYING,
        event_type="workflow.verifying",
        reason="Verifying executed step outputs against acceptance criteria.",
    )

    all_passed = True
    failure_reasons: list[str] = []
    for step in persisted_steps:
        workflow.current_step = f"verify:{step.step_key}"
        exec_rec = executed_records[step.id]
        try:
            verdict = run_agent(
                db,
                workflow,
                role="verifier",
                agent_input=VerifierInput(
                    workflow_id=str(workflow.id),
                    step_key=step.step_key,
                    expected_output=step.expected_output,
                    verification_criteria=step.verification_criteria,
                    actual_output=dict(exec_rec.output_json or {}),
                ),
                response_schema=VerifierOutput,
                provider=active_provider,
                user_prompt=build_untrusted_user_prompt(
                    user_request=f"Verify step {step.step_key}: {step.verification_criteria}",
                    context_data={"expected_output": step.expected_output},
                    tool_output=dict(exec_rec.output_json or {}),
                ),
            )
        except ProviderError as exc:
            return _fail_workflow(db, workflow, reason=str(exc), error_class=type(exc).__name__)

        ver_status = "passed" if verdict.passed else "failed"
        exec_rec.verification_status = ver_status
        db.add(
            VerificationRecord(
                workflow_id=workflow.id,
                plan_step_id=step.id,
                expected_result=step.expected_output,
                actual_result=verdict.actual_result,
                status=ver_status,
                evidence_json=dict(verdict.evidence),
                failure_explanation=verdict.failure_explanation,
            )
        )
        if verdict.passed:
            step.status = "verified"
        else:
            step.status = "failed"
            all_passed = False
            failure_reasons.append(
                verdict.failure_explanation or f"Step '{step.step_key}' failed verification."
            )
    db.flush()

    if not all_passed:
        return _fail_workflow(
            db,
            workflow,
            reason="; ".join(failure_reasons),
            error_class="VerificationFailedError",
        )

    for step in persisted_steps:
        exec_ok = db.scalar(
            select(ExecutionRecord.id).where(
                ExecutionRecord.workflow_id == workflow.id,
                ExecutionRecord.plan_step_id == step.id,
                ExecutionRecord.status == "succeeded",
            )
        )
        ver_ok = db.scalar(
            select(VerificationRecord.id).where(
                VerificationRecord.workflow_id == workflow.id,
                VerificationRecord.plan_step_id == step.id,
                VerificationRecord.status == "passed",
            )
        )
        if exec_ok is None or ver_ok is None:
            return _fail_workflow(
                db,
                workflow,
                reason=f"Step '{step.step_key}' lacks completed execution or passed verification.",
                error_class="IncompleteVerificationError",
            )

    workflow.current_step = None
    workflow.summary = (
        f"{summary_prefix} Completed and verified {len(persisted_steps)} mock step(s)."
    )
    transition_workflow(
        db,
        workflow,
        WorkflowState.SUCCEEDED,
        event_type="workflow.succeeded",
        reason="All steps executed and passed verification.",
    )
    record_audit_event(
        db,
        actor_id=user.id,
        event_type="workflow.succeeded",
        entity_type="workflow",
        entity_id=workflow.id,
        metadata={"steps_verified": len(persisted_steps)},
    )
    return workflow


def cancel_workflow(db: Session, *, workflow: Workflow, user: User) -> Workflow:
    """Cancel a non-terminal workflow."""
    current = WorkflowState(workflow.state)
    if current in TERMINAL_STATES:
        raise InvalidStateTransitionError(current, WorkflowState.CANCELLED)

    workflow.current_step = None
    transition_workflow(
        db,
        workflow,
        WorkflowState.CANCELLED,
        event_type="workflow.cancelled",
        reason="Workflow cancelled by user.",
    )
    record_audit_event(
        db,
        actor_id=user.id,
        event_type="workflow.cancelled",
        entity_type="workflow",
        entity_id=workflow.id,
    )
    return workflow

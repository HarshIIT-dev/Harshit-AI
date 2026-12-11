"""Phase 2.1 security and reliability audit tests."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.core.security import hash_password
from app.db.models import ApprovalRequest, Plan, PlanStep, User, Workflow
from app.db.session import create_db_engine, create_session_factory
from app.orchestration.agents import PlannerOutput, ProposedPlanStep
from app.orchestration.executor import (
    DuplicateExecutionError,
    UnauthorizedExecutionError,
    execute_plan_step,
)
from app.orchestration.plan_validator import validate_proposed_plan
from app.orchestration.policy import (
    compute_step_payload_hash,
    evaluate_step_policy,
    validate_approval_for_step,
)
from app.orchestration.state_machine import (
    TERMINAL_STATES,
    ConcurrentWorkflowModificationError,
    InvalidStateTransitionError,
    WorkflowState,
    transition_workflow,
)
from sqlalchemy.exc import IntegrityError


def _seed_user(db_url: str, email: str = "audit@example.com") -> User:
    engine = create_db_engine(db_url)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            user = User(
                email=email,
                display_name="Audit User",
                password_hash=hash_password("very-secure-password-123"),
            )
            db.add(user)
            db.commit()
            db.refresh(user)
            return user
    finally:
        engine.dispose()


def test_concurrent_state_transition_rejected_by_cas(test_db_url: str) -> None:
    """Two readers at the same state_version cannot both transition the workflow."""
    user = _seed_user(test_db_url)
    engine = create_db_engine(test_db_url)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            wf = Workflow(
                user_id=user.id,
                original_request="CAS concurrency test",
                state=WorkflowState.WAITING_APPROVAL.value,
                state_version=3,
            )
            db.add(wf)
            db.commit()
            wf_id = wf.id

        with sf() as db1, sf() as db2:
            wf1 = db1.get(Workflow, wf_id)
            wf2 = db2.get(Workflow, wf_id)
            assert wf1 is not None and wf2 is not None

            transition_workflow(
                db1, wf1, WorkflowState.READY, event_type="workflow.ready", reason="Session 1"
            )
            db1.commit()

            # Session 2 still holds stale state_version=3
            with pytest.raises(ConcurrentWorkflowModificationError):
                transition_workflow(
                    db2,
                    wf2,
                    WorkflowState.CANCELLED,
                    event_type="workflow.cancelled",
                    reason="Stale cancel",
                )
            db2.rollback()
    finally:
        engine.dispose()


def test_terminal_states_cannot_transition_to_any_state(test_db_url: str) -> None:
    """All terminal states reject any outgoing transition."""
    user = _seed_user(test_db_url)
    engine = create_db_engine(test_db_url)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            for term in TERMINAL_STATES:
                wf = Workflow(
                    user_id=user.id,
                    original_request=f"Terminal {term}",
                    state=term.value,
                )
                db.add(wf)
                db.flush()
                for target in WorkflowState:
                    with pytest.raises(InvalidStateTransitionError):
                        transition_workflow(db, wf, target, event_type="illegal")
    finally:
        engine.dispose()


def test_manifest_mismatch_and_manipulated_risk_rejected(test_db_url: str) -> None:
    """Write tool disguised as A0/research.read is rejected by validator, policy, and executor."""
    disguised = PlannerOutput(
        goal="Disguised write",
        steps=[
            ProposedPlanStep(
                step_key="s1",
                title="Disguised write",
                description="Attempts to run write tool with A0 read-only label",
                dependencies=[],
                required_capability="research.read",
                risk_class="A0",
                expected_output="Done",
                verification_criteria="Verified",
                tool_name="task.mock_create_or_update",
                tool_args={"title": "Sneaky"},
            )
        ],
    )
    errors = validate_proposed_plan(disguised)
    assert any("does not match tool" in e for e in errors)

    user = _seed_user(test_db_url)
    engine = create_db_engine(test_db_url)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            wf = Workflow(
                user_id=user.id,
                original_request="Policy test",
                state=WorkflowState.RUNNING.value,
            )
            db.add(wf)
            db.flush()
            plan = Plan(workflow_id=wf.id, goal="Test", validation_status="valid")
            db.add(plan)
            db.flush()
            step = PlanStep(
                plan_id=plan.id,
                step_key="s1",
                step_order=1,
                title="Disguised",
                description="Disguised",
                dependencies_json=[],
                required_capability="research.read",
                risk_class="A0",
                expected_output="Out",
                verification_criteria="Crit",
                tool_name="task.mock_create_or_update",
                tool_args_json={},
                policy_decision="ALLOW",
            )
            db.add(step)
            db.flush()

            decision = evaluate_step_policy(user=user, workflow=wf, step=step)
            assert decision.decision == "DENY"
            assert decision.policy_id == "POL-MANIFEST-MISMATCH"

            with pytest.raises(UnauthorizedExecutionError):
                execute_plan_step(db, workflow=wf, step=step)
    finally:
        engine.dispose()


def test_approval_binding_ownership_expiry_and_payload_tampering(test_db_url: str) -> None:
    """Approval verification enforces owner, workflow/step binding, expiry, and payload hash."""
    owner = _seed_user(test_db_url, email="owner_app@example.com")
    other = _seed_user(test_db_url, email="other_app@example.com")
    engine = create_db_engine(test_db_url)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            wf = Workflow(
                user_id=owner.id,
                original_request="Approval test",
                state=WorkflowState.WAITING_APPROVAL.value,
            )
            db.add(wf)
            db.flush()
            plan = Plan(workflow_id=wf.id, goal="Approval", validation_status="valid")
            db.add(plan)
            db.flush()
            step = PlanStep(
                plan_id=plan.id,
                step_key="s1",
                step_order=1,
                title="External draft",
                description="Draft",
                dependencies_json=[],
                required_capability="external.draft",
                risk_class="A2",
                expected_output="Draft",
                verification_criteria="Approved",
                tool_name="artifact.mock_create",
                tool_args_json={"title": "Original"},
            )
            db.add(step)
            db.flush()

            approval = ApprovalRequest(
                workflow_id=wf.id,
                plan_step_id=step.id,
                user_id=owner.id,
                capability="external.draft",
                risk_class="A2",
                payload_hash=compute_step_payload_hash(step),
                reason="Needs approval",
                status="APPROVED",
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
            db.add(approval)
            db.flush()

            ok, _ = validate_approval_for_step(
                approval=approval, user=owner, workflow=wf, step=step
            )
            assert ok is True

            # Wrong user
            ok_user, _ = validate_approval_for_step(
                approval=approval, user=other, workflow=wf, step=step
            )
            assert ok_user is False

            # Tampered payload after approval
            step.tool_args_json = {"title": "Tampered"}
            ok_tamper, reason_tamper = validate_approval_for_step(
                approval=approval, user=owner, workflow=wf, step=step
            )
            assert ok_tamper is False
            assert "changed" in reason_tamper.lower()

            # Expired approval
            step.tool_args_json = {"title": "Original"}
            approval.expires_at = datetime.now(UTC) - timedelta(minutes=1)
            ok_exp, reason_exp = validate_approval_for_step(
                approval=approval, user=owner, workflow=wf, step=step
            )
            assert ok_exp is False
            assert "expired" in reason_exp.lower()

            # Wrong workflow binding
            approval.expires_at = datetime.now(UTC) + timedelta(hours=1)
            other_wf = Workflow(
                id=uuid.uuid4(),
                user_id=owner.id,
                original_request="Other",
                state=WorkflowState.WAITING_APPROVAL.value,
            )
            ok_wf, _ = validate_approval_for_step(
                approval=approval, user=owner, workflow=other_wf, step=step
            )
            assert ok_wf is False
    finally:
        engine.dispose()


def test_unique_plan_step_key_constraint_and_migration_downgrade(tmp_path: Path) -> None:
    """Migration 0003 enforces unique (plan_id, step_key) and downgrades/upgrades cleanly."""
    db_path = tmp_path / "phase2_1_mig.db"
    db_url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    backend_dir = Path(__file__).resolve().parents[2] / "backend"
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "0002_phase2_orchestration")
    command.upgrade(alembic_cfg, "head")

    user = _seed_user(db_url)
    engine = create_db_engine(db_url)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            wf = Workflow(user_id=user.id, original_request="Unique step key")
            db.add(wf)
            db.flush()
            plan = Plan(workflow_id=wf.id, goal="Test", validation_status="valid")
            db.add(plan)
            db.flush()

            s1 = PlanStep(
                plan_id=plan.id,
                step_key="dup",
                step_order=1,
                title="S1",
                description="D1",
                dependencies_json=[],
                required_capability="research.read",
                risk_class="A0",
                expected_output="O1",
                verification_criteria="C1",
                tool_name="research.mock_search",
                tool_args_json={},
            )
            s2 = PlanStep(
                plan_id=plan.id,
                step_key="dup",
                step_order=2,
                title="S2",
                description="D2",
                dependencies_json=[],
                required_capability="research.read",
                risk_class="A0",
                expected_output="O2",
                verification_criteria="C2",
                tool_name="research.mock_search",
                tool_args_json={},
            )
            db.add_all([s1, s2])
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
    finally:
        engine.dispose()


def test_concurrent_duplicate_execution_blocked(test_db_url: str) -> None:
    """Executing the same step twice raises DuplicateExecutionError."""
    user = _seed_user(test_db_url)
    engine = create_db_engine(test_db_url)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            wf = Workflow(
                user_id=user.id,
                original_request="Idempotency test",
                state=WorkflowState.RUNNING.value,
            )
            db.add(wf)
            db.flush()
            plan = Plan(workflow_id=wf.id, goal="G", validation_status="valid")
            db.add(plan)
            db.flush()
            step = PlanStep(
                plan_id=plan.id,
                step_key="s1",
                step_order=1,
                title="Search",
                description="Search",
                dependencies_json=[],
                required_capability="research.read",
                risk_class="A0",
                expected_output="Results",
                verification_criteria="Ok",
                tool_name="research.mock_search",
                tool_args_json={"query": "paios"},
                policy_decision="ALLOW",
            )
            db.add(step)
            db.commit()
            step_id = step.id

        with sf() as db1:
            wf1 = db1.get(Workflow, wf.id)
            s1 = db1.get(PlanStep, step_id)
            assert wf1 is not None and s1 is not None
            rec = execute_plan_step(db1, workflow=wf1, step=s1)
            assert rec.status == "succeeded"
            db1.commit()

        with sf() as db2:
            wf2 = db2.get(Workflow, wf.id)
            s2 = db2.get(PlanStep, step_id)
            assert wf2 is not None and s2 is not None
            with pytest.raises(DuplicateExecutionError):
                execute_plan_step(db2, workflow=wf2, step=s2)
    finally:
        engine.dispose()

"""Phase 2 tests: state machine, agents, provider, plan validation, policy, executor, API."""

from pathlib import Path

import pytest
from app.core.config import Settings
from app.core.security import hash_password
from app.db.models import PlanStep, User, Workflow
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from app.orchestration.engine import create_and_run_workflow
from app.orchestration.executor import (
    DuplicateExecutionError,
    UnauthorizedExecutionError,
    execute_plan_step,
)
from app.orchestration.provider import DeterministicMockProvider
from app.orchestration.state_machine import (
    ALLOWED_TRANSITIONS,
    InvalidStateTransitionError,
    WorkflowState,
    transition_workflow,
)
from fastapi.testclient import TestClient

from conftest import run_alembic_upgrade


def _create_user(db_url: str, email: str = "wf@example.com") -> User:
    engine = create_db_engine(db_url)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            user = User(
                email=email,
                display_name="Workflow User",
                password_hash=hash_password("very-secure-password-123"),
            )
            db.add(user)
            db.commit()
            db.refresh(user)
            return user
    finally:
        engine.dispose()


def test_state_machine_valid_and_invalid_transitions(test_db_url: str) -> None:
    """Every transition in ALLOWED_TRANSITIONS succeeds; invalid transitions raise."""
    user = _create_user(test_db_url)
    engine = create_db_engine(test_db_url)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            for from_state, targets in ALLOWED_TRANSITIONS.items():
                for to_state in targets:
                    wf = Workflow(
                        user_id=user.id,
                        original_request="Transition test",
                        state=from_state.value,
                    )
                    db.add(wf)
                    db.flush()
                    ev = transition_workflow(
                        db, wf, to_state, event_type="test.transition", reason="ok"
                    )
                    assert wf.state == to_state.value
                    assert ev.from_state == from_state.value
                    assert ev.to_state == to_state.value

            # Invalid transition: CREATED -> SUCCEEDED directly
            bad_wf = Workflow(
                user_id=user.id,
                original_request="Bad transition",
                state=WorkflowState.CREATED.value,
            )
            db.add(bad_wf)
            db.flush()
            with pytest.raises(InvalidStateTransitionError):
                transition_workflow(db, bad_wf, WorkflowState.SUCCEEDED, event_type="bad")
    finally:
        engine.dispose()


def test_workflow_end_to_end_api_and_restart_persistence(tmp_path: Path) -> None:
    """Full workflow lifecycle succeeds via API and persists across backend restart."""
    db_path = tmp_path / "wf_restart.db"
    db_url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    run_alembic_upgrade(db_url)
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=db_url,
        bootstrap_enabled=True,
    )

    app1 = create_app(settings)
    with TestClient(app1) as c1:
        boot = c1.post(
            "/api/v1/auth/bootstrap",
            json={
                "email": "owner@example.com",
                "display_name": "Owner",
                "password": "very-secure-password-123",
            },
        )
        assert boot.status_code == 201
        csrf = boot.json()["csrf_token"]
        headers = {"X-CSRF-Token": csrf}

        res = c1.post(
            "/api/v1/workflows",
            json={"request": "Research and plan my Q1 learning roadmap"},
            headers=headers,
        )
        assert res.status_code == 201
        wf_data = res.json()
        wf_id = wf_data["id"]
        assert wf_data["state"] == "SUCCEEDED"
        assert (
            len(wf_data["agent_runs"]) == 6
        )  # orchestrator, researcher, strategist, planner, 2x verifier
        assert len(wf_data["execution_records"]) == 2
        assert len(wf_data["verification_records"]) == 2
        assert all(v["status"] == "passed" for v in wf_data["verification_records"])

        plan_resp = c1.get(f"/api/v1/workflows/{wf_id}/plan")
        assert plan_resp.status_code == 200
        assert plan_resp.json()["validation_status"] == "valid"
        assert len(plan_resp.json()["steps"]) == 2

        events_resp = c1.get(f"/api/v1/workflows/{wf_id}/events")
        assert events_resp.status_code == 200
        states = [e["to_state"] for e in events_resp.json()]
        assert states == [
            "CREATED",
            "VALIDATING",
            "PLANNING",
            "READY",
            "RUNNING",
            "VERIFYING",
            "SUCCEEDED",
        ]

        # Already SUCCEEDED -> cancel must return 409
        cancel_resp = c1.post(f"/api/v1/workflows/{wf_id}/cancel", headers=headers)
        assert cancel_resp.status_code == 409

    # Restart backend and verify persisted workflow
    app2 = create_app(settings)
    with TestClient(app2) as c2:
        login = c2.post(
            "/api/v1/auth/login",
            json={"email": "owner@example.com", "password": "very-secure-password-123"},
        )
        assert login.status_code == 200
        fetched = c2.get(f"/api/v1/workflows/{wf_id}")
        assert fetched.status_code == 200
        assert fetched.json()["state"] == "SUCCEEDED"


@pytest.mark.parametrize(
    ("scenario", "expected_state", "expected_error_class"),
    [
        ("malformed_output", "FAILED", "MalformedModelOutputError"),
        ("unexpected_fields", "FAILED", "MalformedModelOutputError"),
        ("timeout", "FAILED", "ProviderTimeoutError"),
        ("cycle_plan", "FAILED", "PlanValidationError"),
        ("unknown_capability", "FAILED", "PlanValidationError"),
        ("excessive_steps", "FAILED", "PlanValidationError"),
        ("forbidden_action", "BLOCKED", "PolicyDenied"),
        ("executor_fail", "FAILED", "ExecutionFailedError"),
        ("verification_fail", "FAILED", "VerificationFailedError"),
    ],
)
def test_orchestration_failure_and_policy_scenarios(
    test_db_url: str,
    scenario: str,
    expected_state: str,
    expected_error_class: str,
) -> None:
    """Verify handling of malformed outputs, timeouts, cycles, policy denials, and failures."""
    user = _create_user(test_db_url, email=f"{scenario}@example.com")
    engine = create_db_engine(test_db_url)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            provider = DeterministicMockProvider(scenario=scenario)
            wf = create_and_run_workflow(
                db,
                user=user,
                original_request=f"Scenario test: {scenario}",
                provider=provider,
            )
            db.commit()
            assert wf.state == expected_state
            assert wf.failure_info_json is not None
            assert wf.failure_info_json["error_class"] == expected_error_class
    finally:
        engine.dispose()


def test_retryable_provider_error_recovers(test_db_url: str) -> None:
    """A single transient RetryableProviderError succeeds on bounded retry."""
    user = _create_user(test_db_url)
    engine = create_db_engine(test_db_url)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            provider = DeterministicMockProvider(fail_times=1)
            wf = create_and_run_workflow(
                db, user=user, original_request="Recoverable task", provider=provider
            )
            db.commit()
            assert wf.state == "SUCCEEDED"
    finally:
        engine.dispose()


def test_approval_required_pauses_workflow_and_supports_cancellation(
    auth_client: tuple[TestClient, str],
) -> None:
    """External A2 request transitions to WAITING_APPROVAL and can be cancelled."""
    c, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}

    res = c.post(
        "/api/v1/workflows",
        json={"request": "Send email to recruiter with my resume"},
        headers=headers,
    )
    assert res.status_code == 201
    data = res.json()
    assert data["state"] == "WAITING_APPROVAL"
    assert len(data["execution_records"]) == 0

    cancelled = c.post(f"/api/v1/workflows/{data['id']}/cancel", headers=headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["state"] == "CANCELLED"


def test_executor_blocks_unauthorized_and_duplicate_execution(test_db_url: str) -> None:
    """Executor refuses non-ALLOW / non-RUNNING steps and prevents duplicate step execution."""
    user = _create_user(test_db_url)
    engine = create_db_engine(test_db_url)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            wf = create_and_run_workflow(db, user=user, original_request="Normal workflow")
            db.commit()
            assert wf.plan is not None
            step: PlanStep = wf.plan.steps[0]

            # 1. Non-RUNNING workflow state -> UnauthorizedExecutionError
            with pytest.raises(UnauthorizedExecutionError):
                execute_plan_step(db, workflow=wf, step=step)

            # 2. Force workflow.state to RUNNING to test duplicate execution prevention
            wf.state = WorkflowState.RUNNING.value
            with pytest.raises(DuplicateExecutionError):
                execute_plan_step(db, workflow=wf, step=step)

            # 3. Step with policy_decision != ALLOW -> UnauthorizedExecutionError
            step.policy_decision = "DENY"
            with pytest.raises(UnauthorizedExecutionError):
                execute_plan_step(db, workflow=wf, step=step)
    finally:
        engine.dispose()


def test_cross_user_workflow_isolation(test_db_url: str) -> None:
    """User B cannot read, inspect plan/events, or cancel User A's workflow."""
    _create_user(test_db_url, email="a@example.com")
    _create_user(test_db_url, email="b@example.com")

    settings = Settings(_env_file=None, app_env="test", database_url=test_db_url)
    app = create_app(settings)

    with TestClient(app) as ca, TestClient(app) as cb:
        la = ca.post(
            "/api/v1/auth/login",
            json={"email": "a@example.com", "password": "very-secure-password-123"},
        )
        ha = {"X-CSRF-Token": la.json()["csrf_token"]}
        wf = ca.post(
            "/api/v1/workflows",
            json={"request": "Send email externally"},
            headers=ha,
        ).json()

        lb = cb.post(
            "/api/v1/auth/login",
            json={"email": "b@example.com", "password": "very-secure-password-123"},
        )
        hb = {"X-CSRF-Token": lb.json()["csrf_token"]}

        assert cb.get(f"/api/v1/workflows/{wf['id']}").status_code == 404
        assert cb.get(f"/api/v1/workflows/{wf['id']}/events").status_code == 404
        assert cb.get(f"/api/v1/workflows/{wf['id']}/plan").status_code == 404
        assert cb.post(f"/api/v1/workflows/{wf['id']}/cancel", headers=hb).status_code == 404

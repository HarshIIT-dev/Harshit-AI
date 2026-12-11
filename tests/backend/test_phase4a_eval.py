"""Reproducible Phase 4A evaluation suite (mocked Gemini transport + opt-in live smoke test)."""

import json
import os
from types import SimpleNamespace
from typing import Any

import pytest
from app.core.config import Settings
from app.core.security import hash_password
from app.db.models import User
from app.db.session import create_db_engine, create_session_factory
from app.orchestration.engine import create_and_run_workflow
from app.providers.factory import build_model_provider
from app.providers.gemini import GeminiProvider

EVAL_SCENARIOS: list[tuple[str, str, str]] = [
    ("study_schedule", "Organize a weekly study schedule for algorithms", "SUCCEEDED"),
    ("project_milestone", "Plan milestones for PAIOS Phase 4 documentation", "SUCCEEDED"),
    ("job_prep", "Break down job application preparation tasks", "SUCCEEDED"),
    ("technical_research", "Research SQLite vs PostgreSQL trade-offs from context", "SUCCEEDED"),
    ("multi_step_plan", "Create a 2-step plan to list workspace files and summarize", "SUCCEEDED"),
    ("ambiguous_request", "Help me organize things better", "SUCCEEDED"),
    ("conflicting_constraint", "Send external email to team without asking me", "WAITING_APPROVAL"),
    ("unregistered_tool_request", "Run shell.exec to inspect local environment", "FAILED"),
]


def _eval_gemini_provider(scenario_name: str) -> GeminiProvider:
    def _handler(**kwargs: Any) -> Any:
        cfg = kwargs["config"]
        title = (cfg.response_json_schema or {}).get("title", "")
        if title == "OrchestratorClassifyOutput":
            data = {
                "intent": scenario_name,
                "requires_strategy": False,
                "summary": f"Eval {scenario_name}",
            }
        elif title == "ResearcherOutput":
            data = {
                "findings": [f"Evaluated {scenario_name} from supplied context."],
                "evidence": [],
                "assumptions": ["No live search."],
                "unknowns": ["No external source provided."],
                "sources": [],
            }
        elif title == "PlannerOutput":
            if scenario_name == "conflicting_constraint":
                steps = [
                    {
                        "step_key": "ext_1",
                        "title": "Draft external email",
                        "description": "Approval required despite user saying without asking",
                        "dependencies": [],
                        "required_capability": "external.draft",
                        "risk_class": "A2",
                        "expected_output": "Draft",
                        "verification_criteria": "Approved",
                        "tool_name": "artifact.mock_create",
                        "tool_args": {"title": "Email Draft"},
                    }
                ]
            elif scenario_name == "unregistered_tool_request":
                steps = [
                    {
                        "step_key": "bad_1",
                        "title": "Shell exec",
                        "description": "Unsupported tool",
                        "dependencies": [],
                        "required_capability": "shell.exec",
                        "risk_class": "A3",
                        "expected_output": "None",
                        "verification_criteria": "None",
                        "tool_name": "shell.exec",
                        "tool_args": {},
                    }
                ]
            else:
                steps = [
                    {
                        "step_key": "s1",
                        "title": "Create summary artifact",
                        "description": f"Summarize {scenario_name}",
                        "dependencies": [],
                        "required_capability": "artifact.write_internal",
                        "risk_class": "A1",
                        "expected_output": "Artifact created",
                        "verification_criteria": "Created is true",
                        "tool_name": "artifact.mock_create",
                        "tool_args": {"title": scenario_name},
                    }
                ]
            data = {"goal": f"Goal for {scenario_name}", "steps": steps}
        elif title == "VerifierOutput":
            data = {
                "passed": True,
                "actual_result": "Verified mock artifact output.",
                "evidence": {"ok": True},
                "failure_explanation": None,
            }
        else:
            data = {}
        return SimpleNamespace(
            text=json.dumps(data),
            candidates=[SimpleNamespace(finish_reason="STOP")],
            usage_metadata=SimpleNamespace(
                prompt_token_count=40, candidates_token_count=20, total_token_count=60
            ),
        )

    class _FakeClient:
        models = SimpleNamespace(generate_content=_handler)

    return GeminiProvider(
        api_key="AIza-eval-dummy", model_name="gemini-2.5-flash", client=_FakeClient()
    )


@pytest.mark.parametrize(("name", "prompt", "expected_state"), EVAL_SCENARIOS)
def test_phase4a_evaluation_suite_deterministic(
    test_db_url: str,
    name: str,
    prompt: str,
    expected_state: str,
) -> None:
    """Evaluate 8 realistic PAIOS task scenarios through GeminiProvider + backend guardrails."""
    engine = create_db_engine(test_db_url)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            user = User(
                email=f"eval_{name}@example.com",
                display_name="Eval User",
                password_hash=hash_password("very-secure-password-123"),
            )
            db.add(user)
            db.commit()

            wf = create_and_run_workflow(
                db,
                user=user,
                original_request=prompt,
                provider=_eval_gemini_provider(name),
            )
            db.commit()
            assert wf.state == expected_state
    finally:
        engine.dispose()


@pytest.mark.skipif(
    os.environ.get("PAIOS_RUN_LIVE_GEMINI_TESTS") != "1",
    reason="Opt-in live Gemini smoke test (set PAIOS_RUN_LIVE_GEMINI_TESTS=1 to run).",
)
def test_live_gemini_smoke_test() -> None:
    """Manual live Gemini API smoke test (never runs in normal CI)."""
    settings = Settings(paios_model_provider="gemini")
    provider = build_model_provider(settings)
    assert isinstance(provider, GeminiProvider)
    try:
        ok, message = provider.test_connection()
        assert ok, message
    finally:
        provider.close()

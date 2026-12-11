"""Typed agent interfaces and bounded execution runner."""

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.db.models import AgentRun, Workflow
from app.orchestration.provider import (
    ModelProvider,
    ProviderTimeoutError,
    RetryableProviderError,
    StructuredGenerationRequest,
)


class StrictAgentOutput(BaseModel):
    """Base class for all untrusted model outputs: forbids unknown fields."""

    model_config = ConfigDict(extra="forbid")


class OrchestratorClassifyInput(BaseModel):
    workflow_id: str
    original_request: str


class OrchestratorClassifyOutput(StrictAgentOutput):
    intent: str = Field(min_length=1, max_length=64)
    requires_strategy: bool = True
    summary: str = Field(min_length=1, max_length=1000)


class EvidenceItem(StrictAgentOutput):
    claim: str
    source: str
    confidence: float = Field(ge=0.0, le=1.0)


class ResearcherInput(BaseModel):
    workflow_id: str
    original_request: str


class ResearcherOutput(StrictAgentOutput):
    findings: list[str]
    evidence: list[EvidenceItem]
    assumptions: list[str]
    unknowns: list[str]
    sources: list[str]


class StrategyOption(StrictAgentOutput):
    name: str
    pros: list[str]
    cons: list[str]


class StrategistInput(BaseModel):
    workflow_id: str
    original_request: str
    research_findings: list[str]


class StrategistOutput(StrictAgentOutput):
    options: list[StrategyOption]
    risks: list[str]
    trade_offs: list[str]
    recommendation: str
    confidence: float = Field(ge=0.0, le=1.0)


RiskClass = Literal["A0", "A1", "A2", "A3"]


class ProposedPlanStep(StrictAgentOutput):
    step_key: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=2000)
    dependencies: list[str] = Field(default_factory=list)
    required_capability: str = Field(min_length=1, max_length=64)
    risk_class: str = Field(min_length=1, max_length=16)
    expected_output: str = Field(min_length=1, max_length=1000)
    verification_criteria: str = Field(min_length=1, max_length=1000)
    tool_name: str = Field(min_length=1, max_length=100)
    tool_args: dict[str, object] = Field(default_factory=dict)


class PlannerInput(BaseModel):
    workflow_id: str
    original_request: str
    recommendation: str


class PlannerOutput(StrictAgentOutput):
    goal: str = Field(min_length=1, max_length=1000)
    steps: list[ProposedPlanStep]


class VerifierInput(BaseModel):
    workflow_id: str
    step_key: str
    expected_output: str
    verification_criteria: str
    actual_output: dict[str, object] | None


class VerifierOutput(StrictAgentOutput):
    passed: bool
    actual_result: str
    evidence: dict[str, object]
    failure_explanation: str | None = None


_SYSTEM_PROMPTS: dict[str, str] = {
    "orchestrator": "Classify the user request intent and summarize workflow scope.",
    "researcher": "Gather structured evidence, separate facts from assumptions, note unknowns.",
    "strategist": "Compare feasible options, identify risks and trade-offs, recommend safely.",
    "planner": "Decompose the goal into ordered, verifiable steps with explicit dependencies.",
    "verifier": "Verify actual execution output against expected output and criteria.",
}


def run_agent[T: StrictAgentOutput](
    db: Session,
    workflow: Workflow,
    *,
    role: str,
    agent_input: BaseModel,
    response_schema: type[T],
    provider: ModelProvider,
    user_prompt: str,
    timeout_seconds: float = 10.0,
    max_retries: int = 1,
) -> T:
    """Invoke a bounded agent role via ModelProvider and persist an AgentRun record."""
    run = AgentRun(
        workflow_id=workflow.id,
        agent_role=role,
        model_provider=provider.provider_name,
        model_name=provider.model_name,
        schema_version="1.0",
        input_json=agent_input.model_dump(mode="json"),
        status="started",
    )
    db.add(run)
    db.flush()

    req = StructuredGenerationRequest(
        agent_role=role,
        system_prompt=_SYSTEM_PROMPTS.get(role, "Execute bounded agent role."),
        user_prompt=user_prompt,
        timeout_seconds=timeout_seconds,
    )

    attempts = 0
    while True:
        attempts += 1
        try:
            result = provider.generate_structured(req, response_schema)
            run.output_json = result.output.model_dump(mode="json")
            run.token_usage_json = result.token_usage.model_dump(mode="json")
            run.status = "completed"
            run.finished_at = datetime.now(UTC)
            db.flush()
            return result.output
        except ProviderTimeoutError as exc:
            if attempts <= max_retries:
                continue
            run.status = "timed_out"
            run.error_message = str(exc)
            run.finished_at = datetime.now(UTC)
            db.flush()
            raise
        except RetryableProviderError as exc:
            if attempts <= max_retries:
                continue
            run.status = "failed"
            run.error_message = str(exc)
            run.finished_at = datetime.now(UTC)
            db.flush()
            raise
        except Exception as exc:
            run.status = "failed"
            run.error_message = str(exc)
            run.finished_at = datetime.now(UTC)
            db.flush()
            raise

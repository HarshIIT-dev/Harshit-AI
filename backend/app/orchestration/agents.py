"""Typed agent interfaces and bounded execution runner."""

import random
import time
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.logging import correlation_id_ctx
from app.db.models import AgentRun, Workflow
from app.orchestration.prompts import ROLE_SYSTEM_PROMPTS
from app.orchestration.provider import (
    MalformedModelOutputError,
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


def run_agent[T: StrictAgentOutput](
    db: Session,
    workflow: Workflow,
    *,
    role: str,
    agent_input: BaseModel,
    response_schema: type[T],
    provider: ModelProvider,
    user_prompt: str,
    timeout_seconds: float = 45.0,
    max_retries: int = 1,
    backoff_base_seconds: float = 0.0,
) -> T:
    """Invoke a bounded agent role via ModelProvider and persist an AgentRun record."""
    corr_id = correlation_id_ctx.get()
    run = AgentRun(
        workflow_id=workflow.id,
        agent_role=role,
        model_provider=provider.provider_name,
        model_name=provider.model_name,
        schema_version="1.0",
        input_json=agent_input.model_dump(mode="json"),
        status="started",
        metadata_json={"correlation_id": corr_id, "retry_count": 0},
    )
    db.add(run)
    db.flush()

    req = StructuredGenerationRequest(
        agent_role=role,
        system_prompt=ROLE_SYSTEM_PROMPTS.get(role, "Execute bounded agent role."),
        user_prompt=user_prompt,
        timeout_seconds=timeout_seconds,
    )

    attempts = 0
    retry_count = 0
    while True:
        attempts += 1
        try:
            result = provider.generate_structured(req, response_schema)
            run.output_json = result.output.model_dump(mode="json")
            run.token_usage_json = result.token_usage.model_dump(mode="json")
            run.metadata_json = {
                "correlation_id": result.correlation_id or corr_id,
                "latency_ms": result.latency_ms,
                "retry_count": retry_count,
                "response_status": result.response_status,
                "validation_passed": result.validation_passed,
                "timestamp": datetime.now(UTC).isoformat(),
            }
            run.status = "completed"
            run.finished_at = datetime.now(UTC)
            db.flush()
            return result.output
        except ProviderTimeoutError as exc:
            if attempts <= max_retries:
                retry_count += 1
                if backoff_base_seconds > 0:
                    delay = backoff_base_seconds * (2 ** (retry_count - 1))
                    time.sleep(delay + random.uniform(0, delay * 0.25))
                continue
            run.status = "timed_out"
            run.error_message = str(exc)
            run.metadata_json = {
                "correlation_id": corr_id,
                "retry_count": retry_count,
                "response_status": "timed_out",
                "validation_passed": False,
                "timestamp": datetime.now(UTC).isoformat(),
            }
            run.finished_at = datetime.now(UTC)
            db.flush()
            raise
        except RetryableProviderError as exc:
            if attempts <= max_retries:
                retry_count += 1
                if backoff_base_seconds > 0:
                    delay = backoff_base_seconds * (2 ** (retry_count - 1))
                    time.sleep(delay + random.uniform(0, delay * 0.25))
                continue
            run.status = "failed"
            run.error_message = str(exc)
            run.metadata_json = {
                "correlation_id": corr_id,
                "retry_count": retry_count,
                "response_status": "error",
                "validation_passed": False,
                "timestamp": datetime.now(UTC).isoformat(),
            }
            run.finished_at = datetime.now(UTC)
            db.flush()
            raise
        except MalformedModelOutputError as exc:
            run.status = "failed"
            run.error_message = str(exc)
            run.metadata_json = {
                "correlation_id": corr_id,
                "retry_count": retry_count,
                "response_status": "malformed_output",
                "validation_passed": False,
                "timestamp": datetime.now(UTC).isoformat(),
            }
            run.finished_at = datetime.now(UTC)
            db.flush()
            raise
        except Exception as exc:
            run.status = "failed"
            run.error_message = str(exc)
            run.metadata_json = {
                "correlation_id": corr_id,
                "retry_count": retry_count,
                "response_status": "error",
                "validation_passed": False,
                "timestamp": datetime.now(UTC).isoformat(),
            }
            run.finished_at = datetime.now(UTC)
            db.flush()
            raise

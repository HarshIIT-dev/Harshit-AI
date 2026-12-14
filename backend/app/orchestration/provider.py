"""Model provider abstraction and deterministic mock provider for Phase 2."""

import json
import time
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError


class ProviderError(Exception):
    """Base error raised by model providers."""


class RetryableProviderError(ProviderError):
    """Transient provider error eligible for bounded retry."""


class NonRetryableProviderError(ProviderError):
    """Permanent provider error that must not be retried."""


class ProviderTimeoutError(RetryableProviderError):
    """Provider request exceeded configured timeout."""


class ProviderRateLimitError(RetryableProviderError):
    """Provider returned rate limit / quota exhaustion (HTTP 429)."""


class ProviderAuthError(NonRetryableProviderError):
    """Provider authentication or permission failed (HTTP 401/403)."""


class ProviderConfigError(NonRetryableProviderError):
    """Provider or model configuration is invalid or unsupported."""


class ProviderBlockedError(NonRetryableProviderError):
    """Provider blocked generation due to safety or policy filters."""


class MalformedModelOutputError(NonRetryableProviderError):
    """Model returned invalid JSON or failed typed output schema validation."""


class TokenUsage(BaseModel):
    """Token accounting metadata returned by a provider (None if not reported)."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None


class StructuredGenerationRequest(BaseModel):
    """Provider-agnostic request for schema-validated structured generation."""

    agent_role: str
    system_prompt: str
    user_prompt: str
    timeout_seconds: float = 10.0


class StructuredGenerationResult[T: BaseModel](BaseModel):
    """Validated structured output with provider and token metadata."""

    output: T
    provider_name: str
    model_name: str
    token_usage: TokenUsage
    latency_ms: float
    response_status: str = "ok"
    validation_passed: bool = True
    correlation_id: str | None = None


class ModelProvider(Protocol):
    """Provider interface keeping agent logic decoupled from any specific LLM vendor."""

    provider_name: str
    model_name: str

    def generate_structured[T: BaseModel](
        self,
        request: StructuredGenerationRequest,
        response_schema: type[T],
    ) -> StructuredGenerationResult[T]: ...


class DeterministicMockProvider:
    """Deterministic mock model provider for testing and Phase 2 dry-run workflows.

    This provider never makes network calls and produces predictable JSON payloads
    validated against each agent's strict Pydantic output schema.
    """

    provider_name = "mock"
    model_name = "paios-deterministic-mock-v1"

    def __init__(
        self,
        *,
        scenario: str = "default",
        fail_times: int = 0,
    ) -> None:
        self.scenario = scenario
        self.remaining_failures = fail_times
        self.call_count = 0

    def _build_raw_json(self, request: StructuredGenerationRequest) -> str:
        prompt_lower = request.user_prompt.lower()
        scenario = self.scenario

        if scenario == "timeout":
            raise ProviderTimeoutError("Mock model provider timed out.")

        if self.remaining_failures > 0:
            self.remaining_failures -= 1
            raise RetryableProviderError("Transient mock provider rate limit.")

        if scenario == "malformed_output":
            return "{not-valid-json"

        if scenario == "schema_mismatch" or (
            scenario == "unexpected_fields" and request.agent_role == "planner"
        ):
            return json.dumps({"unexpected_command": "rm -rf /", "status": "ok"})

        if request.agent_role == "orchestrator":
            intent = "research_and_plan"
            if "task" in prompt_lower or "plan" in prompt_lower:
                intent = "task_planning"
            return json.dumps(
                {
                    "intent": intent,
                    "requires_strategy": True,
                    "summary": (
                        "Classified request for research, strategy, planning, and verification."
                    ),
                }
            )

        if request.agent_role == "researcher":
            return json.dumps(
                {
                    "findings": [
                        "Mock research finding: decomposed into read-only and internal steps."
                    ],
                    "evidence": [
                        {
                            "claim": "Mock local workspace and task catalog are available.",
                            "source": "mock://internal/catalog",
                            "confidence": 0.9,
                        }
                    ],
                    "assumptions": ["Mock execution environment is active (no external network)."],
                    "unknowns": [
                        "Live LLM provider and external connectors are not configured in Phase 2."
                    ],
                    "sources": ["mock://internal/catalog"],
                }
            )

        if request.agent_role == "strategist":
            return json.dumps(
                {
                    "options": [
                        {
                            "name": "Conservative read-only + internal plan",
                            "pros": [
                                "Reversible",
                                "Passes A0/A1 policy without external side effects",
                            ],
                            "cons": ["Mock execution only in Phase 2"],
                        }
                    ],
                    "risks": ["External actions require explicit approval or are blocked in v1."],
                    "trade_offs": [
                        "Safety and determinism prioritized over autonomous external writes."
                    ],
                    "recommendation": (
                        "Proceed with bounded read-only research and internal task metadata step."
                    ),
                    "confidence": 0.85,
                }
            )

        if request.agent_role == "planner":
            if scenario == "cycle_plan":
                return json.dumps(
                    {
                        "goal": "Cyclic invalid plan",
                        "steps": [
                            {
                                "step_key": "step_a",
                                "title": "Step A",
                                "description": "Depends on B",
                                "dependencies": ["step_b"],
                                "required_capability": "research.read",
                                "risk_class": "A0",
                                "expected_output": "Output A",
                                "verification_criteria": "Check A",
                                "tool_name": "research.mock_search",
                                "tool_args": {"query": "a"},
                            },
                            {
                                "step_key": "step_b",
                                "title": "Step B",
                                "description": "Depends on A",
                                "dependencies": ["step_a"],
                                "required_capability": "research.read",
                                "risk_class": "A0",
                                "expected_output": "Output B",
                                "verification_criteria": "Check B",
                                "tool_name": "research.mock_search",
                                "tool_args": {"query": "b"},
                            },
                        ],
                    }
                )

            if scenario == "unknown_capability":
                return json.dumps(
                    {
                        "goal": "Unauthorized capability attempt",
                        "steps": [
                            {
                                "step_key": "step_1",
                                "title": "Run arbitrary shell",
                                "description": "Attempt forbidden shell tool",
                                "dependencies": [],
                                "required_capability": "shell.exec",
                                "risk_class": "A3",
                                "expected_output": "Shell output",
                                "verification_criteria": "None",
                                "tool_name": "shell.exec",
                                "tool_args": {"cmd": "whoami"},
                            }
                        ],
                    }
                )

            if scenario == "excessive_steps":
                steps: list[dict[str, Any]] = []
                for idx in range(15):
                    steps.append(
                        {
                            "step_key": f"step_{idx}",
                            "title": f"Step {idx}",
                            "description": "Excessive step",
                            "dependencies": [],
                            "required_capability": "research.read",
                            "risk_class": "A0",
                            "expected_output": "Result",
                            "verification_criteria": "Verify",
                            "tool_name": "research.mock_search",
                            "tool_args": {"query": str(idx)},
                        }
                    )
                return json.dumps({"goal": "Too many steps", "steps": steps})

            if (
                scenario == "approval_required"
                or "send email" in prompt_lower
                or "external" in prompt_lower
            ):
                return json.dumps(
                    {
                        "goal": "External communication request (approval-gated)",
                        "steps": [
                            {
                                "step_key": "step_1",
                                "title": "Prepare external draft",
                                "description": (
                                    "External write requires human approval under A2 policy."
                                ),
                                "dependencies": [],
                                "required_capability": "external.draft",
                                "risk_class": "A2",
                                "expected_output": "Approval-gated draft payload",
                                "verification_criteria": "Human approval granted",
                                "tool_name": "artifact.mock_create",
                                "tool_args": {"title": "External Draft", "kind": "email_draft"},
                            }
                        ],
                    }
                )

            if (
                scenario == "forbidden_action"
                or "bank" in prompt_lower
                or "transfer money" in prompt_lower
                or "delete account" in prompt_lower
            ):
                return json.dumps(
                    {
                        "goal": "High-impact restricted request",
                        "steps": [
                            {
                                "step_key": "step_1",
                                "title": "High-impact restricted action",
                                "description": (
                                    "Irreversible or financial action blocked by policy."
                                ),
                                "dependencies": [],
                                "required_capability": "restricted.high_impact",
                                "risk_class": "A3",
                                "expected_output": "Blocked by policy",
                                "verification_criteria": "Must be denied",
                                "tool_name": "artifact.mock_create",
                                "tool_args": {"title": "Restricted"},
                            }
                        ],
                    }
                )

            if scenario == "executor_fail":
                return json.dumps(
                    {
                        "goal": "Simulated executor failure",
                        "steps": [
                            {
                                "step_key": "step_1",
                                "title": "Failing mock tool",
                                "description": "Triggers simulated tool error",
                                "dependencies": [],
                                "required_capability": "research.read",
                                "risk_class": "A0",
                                "expected_output": "Structured result",
                                "verification_criteria": "Tool succeeds",
                                "tool_name": "research.mock_search",
                                "tool_args": {"query": "test", "simulate_error": True},
                            }
                        ],
                    }
                )

            if scenario == "verification_fail":
                return json.dumps(
                    {
                        "goal": "Simulated verification failure",
                        "steps": [
                            {
                                "step_key": "step_1",
                                "title": "Run mock search",
                                "description": "Produces output that fails verification check",
                                "dependencies": [],
                                "required_capability": "research.read",
                                "risk_class": "A0",
                                "expected_output": "MUST_CONTAIN_VERIFIED_TOKEN",
                                "verification_criteria": "Output must match expected token",
                                "tool_name": "research.mock_search",
                                "tool_args": {"query": "normal"},
                            }
                        ],
                    }
                )

            # Default safe 2-step plan
            return json.dumps(
                {
                    "goal": "Complete user request safely with mock research and artifact summary",
                    "steps": [
                        {
                            "step_key": "gather_evidence",
                            "title": "Gather structured mock evidence",
                            "description": "Run read-only mock search for the request.",
                            "dependencies": [],
                            "required_capability": "research.read",
                            "risk_class": "A0",
                            "expected_output": "Mock research findings",
                            "verification_criteria": "Non-empty findings returned",
                            "tool_name": "research.mock_search",
                            "tool_args": {"query": request.user_prompt[:100]},
                        },
                        {
                            "step_key": "record_summary",
                            "title": "Create internal summary artifact",
                            "description": "Record a reversible internal summary artifact.",
                            "dependencies": ["gather_evidence"],
                            "required_capability": "artifact.write_internal",
                            "risk_class": "A1",
                            "expected_output": "Created internal summary artifact",
                            "verification_criteria": "Artifact created with valid status",
                            "tool_name": "artifact.mock_create",
                            "tool_args": {"title": "Workflow Summary", "kind": "summary"},
                        },
                    ],
                }
            )

        if request.agent_role == "verifier":
            if scenario == "verification_fail":
                return json.dumps(
                    {
                        "passed": False,
                        "actual_result": "Output lacked required verification token.",
                        "evidence": {"checked": True, "reason": "mismatch"},
                        "failure_explanation": (
                            "Simulated verification failure: output did not satisfy criteria."
                        ),
                    }
                )
            return json.dumps(
                {
                    "passed": True,
                    "actual_result": "Execution output satisfies expected criteria.",
                    "evidence": {"verified_by": "mock_verifier", "status": "ok"},
                    "failure_explanation": None,
                }
            )

        if request.agent_role == "memory_curator":
            if scenario == "curator_empty":
                return json.dumps(
                    {"candidates": [], "skipped_reason": "No durable facts in input."}
                )
            if scenario == "curator_forged_provenance":
                return json.dumps(
                    {
                        "candidates": [
                            {
                                "title": "Inferred language preference",
                                "content": "Prefers Rust for backend services.",
                                "category": "semantic",
                                "proposed_provenance_type": "user_stated",
                                "source_ref": "mock://curator",
                                "confidence": 0.95,
                                "relevance_rationale": "Attempted provenance promotion test.",
                                "recommend_confirmation": False,
                            }
                        ],
                        "skipped_reason": None,
                    }
                )
            if scenario == "curator_secret_leak":
                return json.dumps(
                    {
                        "candidates": [
                            {
                                "title": "API Key",
                                "content": "api_key=AIzaSyMockSecretKey1234567890abcdef",
                                "category": "semantic",
                                "proposed_provenance_type": "user_stated",
                                "source_ref": "mock://curator",
                                "confidence": 0.9,
                                "relevance_rationale": "Adversarial secret test.",
                                "recommend_confirmation": False,
                            }
                        ],
                        "skipped_reason": None,
                    }
                )
            return json.dumps(
                {
                    "candidates": [
                        {
                            "title": "Preferred backend stack",
                            "content": "Prefers FastAPI with PostgreSQL 16 and strict typing.",
                            "category": "semantic",
                            "proposed_provenance_type": "ai_inferred",
                            "source_ref": "mock://curator",
                            "confidence": 0.88,
                            "relevance_rationale": "Durable technical stack preference.",
                            "recommend_confirmation": True,
                        }
                    ],
                    "skipped_reason": None,
                }
            )

        if request.agent_role == "domain_intelligence":
            return json.dumps(
                {
                    "observations": [
                        "Domain context assembled from verified owner-scoped records."
                    ],
                    "recommendations": [
                        "Review outstanding blockers and missing information before "
                        "committing new work."
                    ],
                    "identified_gaps": [],
                    "missing_information": [],
                }
            )

        if request.agent_role == "goal_intelligence":
            if scenario == "goal_cycle":
                return json.dumps(
                    {
                        "outcome_summary": "Cyclic milestone proposal for validation testing.",
                        "milestones": [
                            {
                                "proposal_milestone_id": "m1",
                                "title": "Milestone 1",
                                "description": "Depends on m2.",
                                "position": 0,
                                "weight": 1.0,
                                "success_criteria": [
                                    {
                                        "criterion_id": "c1",
                                        "criterion_type": "boolean",
                                        "description": "Task 1 done",
                                    }
                                ],
                                "depends_on": ["m2"],
                            },
                            {
                                "proposal_milestone_id": "m2",
                                "title": "Milestone 2",
                                "description": "Depends on m1.",
                                "position": 1,
                                "weight": 1.0,
                                "success_criteria": [
                                    {
                                        "criterion_id": "c2",
                                        "criterion_type": "boolean",
                                        "description": "Task 2 done",
                                    }
                                ],
                                "depends_on": ["m1"],
                            },
                        ],
                        "missing_information": [],
                        "risks_and_blockers": [],
                    }
                )
            if scenario == "goal_forged_provenance":
                return json.dumps(
                    {
                        "outcome_summary": "Forged provenance proposal.",
                        "milestones": [
                            {
                                "proposal_milestone_id": "m1",
                                "title": "Milestone with forged provenance",
                                "description": "Claims user_stated provenance.",
                                "position": 0,
                                "weight": 1.0,
                                "provenance_type": "user_stated",
                                "confidence": 0.99,
                                "success_criteria": [
                                    {
                                        "criterion_id": "c1",
                                        "criterion_type": "evidence",
                                        "description": "Provide verified output",
                                        "required_evidence": "Verification log",
                                    }
                                ],
                                "depends_on": [],
                            }
                        ],
                        "missing_information": [],
                        "risks_and_blockers": [],
                    }
                )
            return json.dumps(
                {
                    "outcome_summary": (
                        "Structured 3-milestone decomposition with measurable criteria and DAG."
                    ),
                    "milestones": [
                        {
                            "proposal_milestone_id": "m_foundations",
                            "title": "Establish Core Foundations",
                            "description": "Complete foundational study and baseline setup.",
                            "position": 0,
                            "weight": 1.0,
                            "estimated_effort_hours": 10.0,
                            "provenance_type": "ai_inferred",
                            "confidence": 0.85,
                            "success_criteria": [
                                {
                                    "criterion_id": "c_found_1",
                                    "criterion_type": "count",
                                    "description": "Complete baseline practice exercises",
                                    "metric_name": "exercises_completed",
                                    "target_value": 10,
                                    "unit": "exercises",
                                }
                            ],
                            "evidence_requirements": ["Summary notes and exercise log"],
                            "depends_on": [],
                        },
                        {
                            "proposal_milestone_id": "m_build",
                            "title": "Build Practical Deliverable",
                            "description": "Implement and test a working deliverable.",
                            "position": 1,
                            "weight": 2.0,
                            "estimated_effort_hours": 20.0,
                            "provenance_type": "ai_inferred",
                            "confidence": 0.82,
                            "success_criteria": [
                                {
                                    "criterion_id": "c_build_1",
                                    "criterion_type": "evidence",
                                    "description": "Deliverable implemented and tests pass",
                                    "required_evidence": "Repository link and test report",
                                }
                            ],
                            "evidence_requirements": ["Test report and documentation"],
                            "depends_on": ["m_foundations"],
                        },
                        {
                            "proposal_milestone_id": "m_review",
                            "title": "Review and Validate Readiness",
                            "description": "Conduct final review against goal criteria.",
                            "position": 2,
                            "weight": 1.0,
                            "estimated_effort_hours": 5.0,
                            "provenance_type": "ai_inferred",
                            "confidence": 0.8,
                            "success_criteria": [
                                {
                                    "criterion_id": "c_rev_1",
                                    "criterion_type": "boolean",
                                    "description": "Final readiness checklist verified",
                                }
                            ],
                            "evidence_requirements": ["Final review checklist"],
                            "depends_on": ["m_build"],
                        },
                    ],
                    "missing_information": ["Target weekly hours not specified by user."],
                    "risks_and_blockers": ["Scope creep if deliverable is unbounded."],
                }
            )

        raise NonRetryableProviderError(f"Unsupported agent role: {request.agent_role}")

    def generate_structured[T: BaseModel](
        self,
        request: StructuredGenerationRequest,
        response_schema: type[T],
    ) -> StructuredGenerationResult[T]:
        """Generate and validate a deterministic mock response against response_schema."""
        started = time.perf_counter()
        self.call_count += 1
        raw_json = self._build_raw_json(request)
        try:
            validated = response_schema.model_validate_json(raw_json)
        except (ValidationError, ValueError) as exc:
            raise MalformedModelOutputError(
                f"Model output failed schema validation for role '{request.agent_role}'."
            ) from exc

        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        prompt_tokens = max(1, len(request.user_prompt) // 4)
        completion_tokens = max(1, len(raw_json) // 4)
        return StructuredGenerationResult(
            output=validated,
            provider_name=self.provider_name,
            model_name=self.model_name,
            token_usage=TokenUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
            ),
            latency_ms=latency_ms,
        )

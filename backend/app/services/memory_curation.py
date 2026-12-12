"""Phase 5C Memory Curator schemas and bounded proposal-only agent runner."""

from __future__ import annotations

import random
import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.orchestration.agents import StrictAgentOutput
from app.orchestration.prompts import ROLE_SYSTEM_PROMPTS, build_untrusted_user_prompt
from app.orchestration.provider import (
    ModelProvider,
    ProviderTimeoutError,
    RetryableProviderError,
    StructuredGenerationRequest,
    StructuredGenerationResult,
)

MemoryCategory = Literal["semantic", "episodic", "procedural", "project", "goal", "working"]
ProvenanceType = Literal[
    "user_stated",
    "user_confirmed",
    "document_derived",
    "workflow_derived",
    "external_import",
    "ai_inferred",
]
SourceChannel = Literal[
    "user_direct",
    "user_confirmed",
    "document",
    "workflow",
    "external_import",
    "agent_inference",
]


class MemoryCandidateProposal(StrictAgentOutput):
    """Structured memory candidate proposed by the Memory Curator (untrusted until admitted)."""

    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=3, max_length=4000)
    category: MemoryCategory
    proposed_provenance_type: ProvenanceType
    source_ref: str | None = Field(default=None, max_length=255)
    # Note: model confidence is an uncalibrated estimate, not a verified probability.
    confidence: float = Field(ge=0.0, le=1.0)
    relevance_rationale: str = Field(min_length=1, max_length=1000)
    potential_conflict_with_id: str | None = Field(default=None, max_length=64)
    conflict_or_duplicate_note: str | None = Field(default=None, max_length=500)
    recommend_confirmation: bool = True
    project_id: str | None = Field(default=None, max_length=64)
    goal_id: str | None = Field(default=None, max_length=64)
    working_ttl_hours: int | None = Field(default=None, ge=1, le=168)


class MemoryCurationProposal(StrictAgentOutput):
    """Bounded list of candidate memories proposed by the Memory Curator."""

    candidates: list[MemoryCandidateProposal] = Field(default_factory=list, max_length=10)
    skipped_reason: str | None = Field(default=None, max_length=500)


class TrustedSourceContext(BaseModel):
    """Backend-trusted origin metadata used by the Admission Gate (never set by Gemini)."""

    user_id: uuid.UUID
    source_channel: SourceChannel
    source_ref: str | None = Field(default=None, max_length=255)
    source_workflow_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    goal_id: uuid.UUID | None = None
    allow_auto_admit_low_risk: bool = False


def curate_memory_candidates(
    *,
    provider: ModelProvider,
    source_text: str,
    existing_memories_summary: list[dict[str, Any]] | None = None,
    source_context_hint: dict[str, Any] | None = None,
    timeout_seconds: float = 45.0,
    max_retries: int = 1,
    backoff_base_seconds: float = 0.0,
) -> tuple[MemoryCurationProposal, StructuredGenerationResult[MemoryCurationProposal]]:
    """Invoke the proposal-only Memory Curator via ModelProvider (no DB writes, no tools)."""
    context_payload: dict[str, Any] = {}
    if source_context_hint:
        context_payload["source_context"] = source_context_hint
    if existing_memories_summary:
        # Cap supplied existing summaries to prevent unbounded prompt growth
        context_payload["existing_memories"] = existing_memories_summary[:20]

    req = StructuredGenerationRequest(
        agent_role="memory_curator",
        system_prompt=ROLE_SYSTEM_PROMPTS["memory_curator"],
        user_prompt=build_untrusted_user_prompt(
            user_request=source_text,
            context_data=context_payload or None,
        ),
        timeout_seconds=timeout_seconds,
    )

    attempts = 0
    while True:
        attempts += 1
        try:
            result = provider.generate_structured(req, MemoryCurationProposal)
            return result.output, result
        except (ProviderTimeoutError, RetryableProviderError):
            if attempts <= max_retries:
                if backoff_base_seconds > 0:
                    delay = backoff_base_seconds * (2 ** (attempts - 1))
                    time.sleep(delay + random.uniform(0, delay * 0.25))
                continue
            raise

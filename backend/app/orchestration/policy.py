"""Deterministic policy engine evaluated outside the LLM before execution."""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from app.db.models import ApprovalRequest, PlanStep, User, Workflow
from app.orchestration.plan_validator import TOOL_MANIFESTS
from app.orchestration.state_machine import WorkflowState

PolicyDecision = Literal["ALLOW", "REQUIRE_APPROVAL", "DENY"]

_READ_ONLY_CAPABILITIES = frozenset({"research.read", "workspace.read"})
_INTERNAL_REVERSIBLE_CAPABILITIES = frozenset({"task.write_internal", "artifact.write_internal"})
_APPROVAL_GATED_CAPABILITIES = frozenset({"external.draft"})
_FORBIDDEN_CAPABILITIES = frozenset({"restricted.high_impact"})


@dataclass(frozen=True)
class PolicyEvaluation:
    """Deterministic authorization decision for a single plan step."""

    decision: PolicyDecision
    policy_id: str
    reason: str


def compute_step_payload_hash(step: PlanStep) -> str:
    """Compute canonical SHA-256 hash of a step's tool and arguments for approval binding."""
    canonical = json.dumps(
        {
            "tool_name": step.tool_name,
            "required_capability": step.required_capability,
            "tool_args": step.tool_args_json,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def evaluate_step_policy(
    *,
    user: User,
    workflow: Workflow,
    step: PlanStep,
) -> PolicyEvaluation:
    """Deterministically evaluate whether a PlanStep may execute.

    Model-generated claims of safety are never trusted or consulted here.
    """
    if user.status != "active":
        return PolicyEvaluation(
            decision="DENY",
            policy_id="POL-USER-INACTIVE",
            reason="User account is not active.",
        )

    if WorkflowState(workflow.state) not in {
        WorkflowState.PLANNING,
        WorkflowState.READY,
        WorkflowState.RUNNING,
    }:
        return PolicyEvaluation(
            decision="DENY",
            policy_id="POL-WORKFLOW-STATE",
            reason=f"Workflow state '{workflow.state}' is not eligible for execution.",
        )

    if step.risk_class == "A3" or step.required_capability in _FORBIDDEN_CAPABILITIES:
        return PolicyEvaluation(
            decision="DENY",
            policy_id="POL-A3-FORBIDDEN",
            reason=(
                "High-impact, financial, medical, legal, employment, security-sensitive, "
                "or irreversible actions are prohibited from autonomous execution in Phase 2."
            ),
        )

    if step.risk_class == "A2" or step.required_capability in _APPROVAL_GATED_CAPABILITIES:
        return PolicyEvaluation(
            decision="REQUIRE_APPROVAL",
            policy_id="POL-A2-APPROVAL",
            reason=(
                "External communication or consequential actions require explicit human approval."
            ),
        )

    manifest = TOOL_MANIFESTS.get(step.tool_name)
    if manifest is None or manifest != (step.required_capability, step.risk_class):
        return PolicyEvaluation(
            decision="DENY",
            policy_id="POL-MANIFEST-MISMATCH",
            reason=(
                f"Tool '{step.tool_name}' manifest does not authorize capability "
                f"'{step.required_capability}' at risk_class '{step.risk_class}'."
            ),
        )

    if step.risk_class == "A0" and step.required_capability in _READ_ONLY_CAPABILITIES:
        return PolicyEvaluation(
            decision="ALLOW",
            policy_id="POL-A0-READONLY",
            reason="Read-only research/listing capability permitted within workflow bounds.",
        )

    if step.risk_class == "A1" and step.required_capability in _INTERNAL_REVERSIBLE_CAPABILITIES:
        return PolicyEvaluation(
            decision="ALLOW",
            policy_id="POL-A1-INTERNAL",
            reason="Reversible internal mock metadata operation permitted within workflow bounds.",
        )

    # Fail closed on any unrecognized combination
    return PolicyEvaluation(
        decision="DENY",
        policy_id="POL-FAIL-CLOSED",
        reason=(
            f"Denied by fail-closed policy for capability '{step.required_capability}' "
            f"and risk_class '{step.risk_class}'."
        ),
    )


def validate_approval_for_step(
    *,
    approval: ApprovalRequest,
    user: User,
    workflow: Workflow,
    step: PlanStep,
) -> tuple[bool, str]:
    """Deterministically verify an ApprovalRequest is valid, owned, unexpired, and untampered."""
    if approval.user_id != user.id:
        return False, "Approval does not belong to the workflow owner."
    if approval.workflow_id != workflow.id or approval.plan_step_id != step.id:
        return False, "Approval is bound to a different workflow or step."
    if approval.status != "APPROVED":
        return False, f"Approval status is '{approval.status}', not 'APPROVED'."
    if approval.expires_at is not None:
        exp = (
            approval.expires_at.replace(tzinfo=UTC)
            if approval.expires_at.tzinfo is None
            else approval.expires_at.astimezone(UTC)
        )
        if exp <= datetime.now(UTC):
            return False, "Approval has expired."
    expected_hash = compute_step_payload_hash(step)
    if approval.payload_hash != expected_hash:
        return False, "Step payload changed after approval was granted."
    return True, "Approval verified."

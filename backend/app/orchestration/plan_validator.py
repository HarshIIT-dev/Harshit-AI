"""Deterministic plan validation, capability allowlist, and cycle detection."""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.orchestration.agents import PlannerOutput

MAX_PLAN_STEPS = 12

VALID_RISK_CLASSES: frozenset[str] = frozenset({"A0", "A1", "A2", "A3"})

KNOWN_CAPABILITIES: frozenset[str] = frozenset(
    {
        "research.read",
        "workspace.read",
        "task.write_internal",
        "artifact.write_internal",
        "external.draft",
        "restricted.high_impact",
    }
)

REGISTERED_MOCK_TOOLS: frozenset[str] = frozenset(
    {
        "research.mock_search",
        "workspace.mock_list",
        "task.mock_create_or_update",
        "artifact.mock_create",
    }
)

# Authoritative backend mapping from tool_name -> (required_capability, risk_class)
TOOL_MANIFESTS: dict[str, tuple[str, str]] = {
    "research.mock_search": ("research.read", "A0"),
    "workspace.mock_list": ("workspace.read", "A0"),
    "task.mock_create_or_update": ("task.write_internal", "A1"),
    "artifact.mock_create": ("artifact.write_internal", "A1"),
}


class PlanValidationError(Exception):
    """Raised when a proposed plan fails deterministic structural or safety validation."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("; ".join(errors))


def validate_proposed_plan(plan: PlannerOutput) -> list[str]:
    """Validate proposed plan structure, capabilities, risk classes, and DAG acyclicity.

    Returns a list of validation error messages (empty list means valid).
    """
    errors: list[str] = []

    if not plan.goal.strip():
        errors.append("Plan goal must not be empty.")

    if not plan.steps:
        errors.append("Plan must contain at least one step.")
        return errors

    if len(plan.steps) > MAX_PLAN_STEPS:
        errors.append(f"Plan exceeds maximum step limit ({len(plan.steps)} > {MAX_PLAN_STEPS}).")

    seen_keys: set[str] = set()
    for step in plan.steps:
        if step.step_key in seen_keys:
            errors.append(f"Duplicate step_key '{step.step_key}'.")
        seen_keys.add(step.step_key)

        if step.required_capability not in KNOWN_CAPABILITIES:
            errors.append(
                f"Step '{step.step_key}' requests unknown or unsupported capability "
                f"'{step.required_capability}'."
            )

        if step.tool_name not in REGISTERED_MOCK_TOOLS:
            errors.append(f"Step '{step.step_key}' references unsupported tool '{step.tool_name}'.")

        if step.risk_class not in VALID_RISK_CLASSES:
            errors.append(f"Step '{step.step_key}' has invalid risk_class '{step.risk_class}'.")

        manifest = TOOL_MANIFESTS.get(step.tool_name)
        if manifest is not None and step.risk_class in ("A0", "A1"):
            expected_cap, expected_risk = manifest
            if step.required_capability != expected_cap or step.risk_class != expected_risk:
                errors.append(
                    f"Step '{step.step_key}' capability/risk ({step.required_capability}/"
                    f"{step.risk_class}) does not match tool '{step.tool_name}' manifest "
                    f"({expected_cap}/{expected_risk})."
                )

    # Validate dependencies & detect cycles using Kahn's topological sort
    in_degree: dict[str, int] = {step.step_key: 0 for step in plan.steps}
    dependents: dict[str, list[str]] = {step.step_key: [] for step in plan.steps}

    for step in plan.steps:
        for dep in step.dependencies:
            if dep == step.step_key:
                errors.append(f"Step '{step.step_key}' cannot depend on itself.")
            elif dep not in seen_keys:
                errors.append(f"Step '{step.step_key}' references unknown dependency '{dep}'.")
            else:
                in_degree[step.step_key] += 1
                dependents[dep].append(step.step_key)

    queue: deque[str] = deque(k for k, deg in in_degree.items() if deg == 0)
    visited = 0
    while queue:
        current = queue.popleft()
        visited += 1
        for child in dependents[current]:
            in_degree[child] -= 1
            if in_degree[child] == 0:
                queue.append(child)

    if visited != len(seen_keys):
        errors.append("Plan contains circular dependencies.")

    return errors

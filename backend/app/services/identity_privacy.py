"""Centralized recursive identity-context privacy boundary for Phase 6C."""

from __future__ import annotations

from typing import Any

from app.schemas.domains import PrimaryDomain
from app.schemas.personal_context import UnifiedIdentityContext
from app.services.memory_sensitivity import screen_memory_sensitivity

MAX_IDENTITY_SANITIZE_DEPTH = 6
_OMITTED = object()

_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "secret",
    "token",
    "password",
    "passwd",
    "pwd",
    "api_key",
    "apikey",
    "private_key",
    "access_key",
    "auth",
    "credential",
    "ssn",
    "social_security",
    "passport",
    "iban",
    "routing",
    "card",
    "cvv",
    "bank",
    "medical",
    "patient",
    "diagnosis",
    "health_record",
)

_DOMAIN_ALLOWED_PREFERENCE_KEYS: dict[PrimaryDomain, frozenset[str]] = {
    "career": frozenset({"target_roles", "target_industries", "work_style", "preferred_stack"}),
    "learning": frozenset({"learning_style", "study_pace", "preferred_topics"}),
    "projects": frozenset({"preferred_stack", "work_style", "coding_conventions"}),
    "personal": frozenset(
        {"timezone", "daily_routine", "work_style", "communication_style", "theme"}
    ),
}

_DOMAIN_ALLOWED_CONSTRAINT_KEYS: dict[PrimaryDomain, frozenset[str]] = {
    "career": frozenset({"max_hours_per_week", "location", "remote_only"}),
    "learning": frozenset({"max_hours_per_week", "study_hours_per_week"}),
    "projects": frozenset({"max_hours_per_week", "deployment_target"}),
    "personal": frozenset({"max_hours_per_week", "quiet_hours", "energy_budget"}),
}


def _is_sensitive_key(key: str) -> bool:
    norm = key.strip().lower()
    return any(tok in norm for tok in _SENSITIVE_KEY_TOKENS)


def _is_sensitive_text(key_name: str, text: str) -> bool:
    res1 = screen_memory_sensitivity(title=key_name, content=text)
    if res1.blocked:
        return True
    if key_name:
        res2 = screen_memory_sensitivity(title="", content=f"{key_name}={text}")
        if res2.blocked:
            return True
    return False


def sanitize_identity_value(
    value: Any,
    *,
    key_name: str = "",
    depth: int = 0,
) -> Any:
    """Recursively sanitize nested JSON identity values; returns _OMITTED if unsafe/too deep."""
    if depth > MAX_IDENTITY_SANITIZE_DEPTH:
        return _OMITTED

    if key_name and _is_sensitive_key(key_name):
        return _OMITTED

    if value is None or isinstance(value, (bool, int, float)):
        return value

    if isinstance(value, str):
        if _is_sensitive_text(key_name, value):
            return _OMITTED
        return value

    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for raw_k, raw_v in value.items():
            if not isinstance(raw_k, str):
                continue
            sanitized_v = sanitize_identity_value(raw_v, key_name=raw_k, depth=depth + 1)
            if sanitized_v is not _OMITTED:
                cleaned[raw_k] = sanitized_v
        if value and not cleaned:
            return _OMITTED
        return cleaned

    if isinstance(value, (list, tuple)):
        cleaned_list: list[Any] = []
        for item in value:
            sanitized_item = sanitize_identity_value(item, key_name="", depth=depth + 1)
            if sanitized_item is not _OMITTED:
                cleaned_list.append(sanitized_item)
        if value and not cleaned_list:
            return _OMITTED
        return cleaned_list

    return _OMITTED


def _sanitize_allowlisted_mapping(
    mapping: dict[str, Any],
    *,
    allowed_keys: frozenset[str],
) -> dict[str, Any]:
    """Fail-closed allowlist + recursive value screening for preferences/constraints."""
    result: dict[str, Any] = {}
    for k, v in mapping.items():
        if not isinstance(k, str):
            continue
        norm_k = k.strip().lower()
        if norm_k not in allowed_keys:
            continue
        sanitized = sanitize_identity_value(v, key_name=norm_k, depth=1)
        if sanitized is not _OMITTED:
            result[norm_k] = sanitized
    return result


def sanitize_identity_for_domain(
    identity: UnifiedIdentityContext,
    *,
    domain: PrimaryDomain,
) -> UnifiedIdentityContext:
    """Return a domain-scoped, allowlisted, recursively sanitized UnifiedIdentityContext."""
    bg = ""
    if identity.background_summary and not _is_sensitive_text(
        "background_summary", identity.background_summary
    ):
        bg = identity.background_summary

    skills: list[str] = []
    if domain in ("career", "learning", "projects"):
        for s in identity.skills:
            if isinstance(s, str) and not _is_sensitive_text("skill", s):
                skills.append(s)

    principles: list[str] = []
    for p in identity.principles:
        if isinstance(p, str) and not _is_sensitive_text("principle", p):
            principles.append(p)

    safe_prefs = _sanitize_allowlisted_mapping(
        identity.preferences,
        allowed_keys=_DOMAIN_ALLOWED_PREFERENCE_KEYS[domain],
    )
    safe_constraints = _sanitize_allowlisted_mapping(
        identity.constraints,
        allowed_keys=_DOMAIN_ALLOWED_CONSTRAINT_KEYS[domain],
    )

    return UnifiedIdentityContext(
        configured=identity.configured,
        user_id=identity.user_id,
        preferred_name=identity.preferred_name,
        version=identity.version,
        background_summary=bg,
        skills=skills,
        principles=principles,
        preferences=safe_prefs,
        constraints=safe_constraints,
        reserved_decisions=[],
        provenance=identity.provenance,
    )

"""Deterministic sensitivity screening for memory candidates (independent of LLM)."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class SensitivityScreeningResult:
    """Safe screening verdict containing reason codes only (never raw matched secrets)."""

    blocked: bool
    reason_codes: list[str]
    category_flags: list[str]


_SENSITIVITY_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "SECRET_API_KEY_PREFIX",
        "credential",
        re.compile(
            r"(AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|"
            r"AKIA[0-9A-Z]{16}|AQ\.[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})"
        ),
    ),
    (
        "PRIVATE_KEY_MATERIAL",
        "credential",
        re.compile(r"-----BEGIN\s+(?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----"),
    ),
    (
        "BEARER_OR_JWT_TOKEN",
        "credential",
        re.compile(
            r"(eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}|"
            r"\bbearer\s+[A-Za-z0-9._-]{16,})",
            re.IGNORECASE,
        ),
    ),
    (
        "CREDENTIAL_ASSIGNMENT",
        "credential",
        re.compile(
            r"(?i)(?:[a-z0-9_]*(?:password|passwd|api[_-]?key|secret[_-]?key|"
            r"aws[_-]?secret|aws[_-]?access[_-]?key[_-]?id|private[_-]?key|"
            r"access[_-]?token|refresh[_-]?token|client[_-]?secret|auth[_-]?token|"
            r"[a-z0-9_]+_secret)\b\s*[:=]\s*\S+|\bpwd\b\s*[:=]\s*\S+|"
            r"\b(?:my\s+)?password\s+is\s+\S+)"
        ),
    ),
    (
        "GOVERNMENT_ID_SSN",
        "government_id",
        re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)"),
    ),
    (
        "GOVERNMENT_ID_LABELED",
        "government_id",
        re.compile(
            r"(?i)\b(?:ssn|social security(?: number)?|passport(?: number)?|"
            r"tax\s*id|aadhaar|pan\s*card)\b\s*(?:is|:|=)?\s*[A-Z0-9-]{6,}"
        ),
    ),
    (
        "FINANCIAL_ACCOUNT_IDENTIFIER",
        "financial",
        re.compile(
            r"(?i)\b(?:routing\s*number|bank\s*account(?:\s*number)?|iban|swift\s*code)\b"
            r"\s*(?:is|:|=)?\s*[A-Z0-9-]{6,}"
        ),
    ),
    (
        "SENSITIVE_MEDICAL_INFO",
        "health",
        re.compile(
            r"(?i)\b(?:medical\s+diagnosis|diagnosed\s+with|prescription\s+for|"
            r"blood\s+type\s+is|patient\s+id)\b"
        ),
    ),
)

_CARD_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")


def _passes_luhn(digits: str) -> bool:
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    total = 0
    reverse_digits = digits[::-1]
    for idx, ch in enumerate(reverse_digits):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def screen_memory_sensitivity(*, title: str, content: str) -> SensitivityScreeningResult:
    """Deterministically screen title and content for secrets, PII, and excluded categories.

    Returns safe reason codes only; never logs or echoes matched secret material.
    """
    combined = f"{title}\n{content}"
    reasons: list[str] = []
    flags: list[str] = []

    for code, category_flag, pattern in _SENSITIVITY_PATTERNS:
        if pattern.search(combined):
            if code not in reasons:
                reasons.append(code)
            if category_flag not in flags:
                flags.append(category_flag)

    for match in _CARD_CANDIDATE_RE.finditer(combined):
        digits = re.sub(r"[ -]", "", match.group(0))
        if _passes_luhn(digits):
            if "PAYMENT_CARD_NUMBER" not in reasons:
                reasons.append("PAYMENT_CARD_NUMBER")
            if "financial" not in flags:
                flags.append("financial")
            break

    return SensitivityScreeningResult(
        blocked=bool(reasons),
        reason_codes=reasons,
        category_flags=flags,
    )

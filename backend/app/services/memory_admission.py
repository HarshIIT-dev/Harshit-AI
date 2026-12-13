"""Deterministic Phase 5C Memory Admission Gate, provenance validator, and conflict checks."""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Goal, MemoryItem, Project, User, Workflow
from app.services.audit import record_audit_event
from app.services.memory import (
    DEFAULT_SOURCE_TRUST_BY_PROVENANCE,
    MemoryNotFoundError,
    MemoryPersistenceError,
    confirm_memory,
    create_memory,
    create_memory_relationship,
)
from app.services.memory_curation import (
    MemoryCandidateProposal,
    MemoryCurationProposal,
    TrustedSourceContext,
)
from app.services.memory_sensitivity import screen_memory_sensitivity

AdmissionDecision = Literal[
    "ACCEPT",
    "PENDING_CONFIRMATION",
    "REJECT",
    "DUPLICATE",
    "CONFLICT",
]

_HIGH_TRUST_PROVENANCES = frozenset({"user_stated", "user_confirmed"})
_AUTO_ADMIT_CHANNEL_PROVENANCE: dict[str, tuple[str, str]] = {
    "user_direct": ("user_stated", "high"),
    "user_confirmed": ("user_confirmed", "high"),
    "document": ("document_derived", "medium"),
    "workflow": ("workflow_derived", "medium"),
    "external_import": ("external_import", "low"),
    "agent_inference": ("ai_inferred", "low"),
}
_PREFERENCE_PREFIX_RE = re.compile(
    r"^(?:prefers?|preferred|uses?|primary|default|target)\s+(.+?)"
    r"(?:\s+(?:for|over|instead of)\s+(.+))?$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DuplicateConflictResult:
    """Result of owner-scoped duplicate and conflict inspection."""

    is_duplicate: bool = False
    is_conflict: bool = False
    matched_memory_id: uuid.UUID | None = None
    conflicting_memory_id: uuid.UUID | None = None
    overwrites_user_stated: bool = False
    reason_code: str = "NEW_CANDIDATE"


@dataclass(frozen=True)
class AdmissionResult:
    """Deterministic outcome of evaluating a single memory candidate."""

    decision: AdmissionDecision
    reason_codes: list[str] = field(default_factory=list)
    memory_id: uuid.UUID | None = None
    matched_memory_id: uuid.UUID | None = None
    conflicting_memory_id: uuid.UUID | None = None
    provenance_type: str | None = None
    source_trust: str | None = None


def _normalize_text(text: str) -> str:
    return " ".join(text.strip().lower().split())


def _content_hash(content: str) -> str:
    return hashlib.sha256(" ".join(content.strip().split()).encode("utf-8")).hexdigest()


def validate_provenance_and_trust(
    *,
    proposed_provenance: str,
    source_context: TrustedSourceContext,
) -> tuple[str, str]:
    """Derive authoritative provenance and source_trust from trusted application context.

    Gemini proposals can never promote an unconfirmed or inferred source into
    'user_stated' or 'user_confirmed'.
    """
    channel_prov, channel_trust = _AUTO_ADMIT_CHANNEL_PROVENANCE[source_context.source_channel]

    if source_context.source_channel in ("agent_inference", "external_import"):
        return channel_prov, channel_trust

    if source_context.source_channel in ("document", "workflow"):
        if proposed_provenance == "ai_inferred":
            return "ai_inferred", "low"
        return channel_prov, channel_trust

    # user_direct or user_confirmed: never promote if the proposal itself marked ai_inferred
    if proposed_provenance == "ai_inferred":
        return "ai_inferred", "low"
    return channel_prov, DEFAULT_SOURCE_TRUST_BY_PROVENANCE.get(channel_prov, channel_trust)


def _are_values_contradictory(existing_content: str, candidate_content: str) -> bool:
    norm_existing = _normalize_text(existing_content)
    norm_candidate = _normalize_text(candidate_content)
    if norm_existing == norm_candidate:
        return False

    # Check "Key: Value" / "Key is Value" assertions
    for sep in (":", " is "):
        if sep in norm_existing and sep in norm_candidate:
            k1, v1 = norm_existing.split(sep, 1)
            k2, v2 = norm_candidate.split(sep, 1)
            if k1.strip() == k2.strip() and v1.strip() != v2.strip():
                return True

    # Check "Prefers X for Z" vs "Prefers Y for Z"
    m1 = _PREFERENCE_PREFIX_RE.match(norm_existing)
    m2 = _PREFERENCE_PREFIX_RE.match(norm_candidate)
    if m1 and m2:
        scope1 = (m1.group(2) or "").strip()
        scope2 = (m2.group(2) or "").strip()
        if scope1 == scope2 and m1.group(1).strip() != m2.group(1).strip():
            return True

    return False


def detect_duplicate_and_conflict(
    db: Session,
    *,
    user_id: uuid.UUID,
    candidate: MemoryCandidateProposal,
    authoritative_provenance: str,
) -> DuplicateConflictResult:
    """Check owner-scoped active/pending memories for exact duplicates or contradictions."""
    cand_hash = _content_hash(candidate.content)
    norm_title = _normalize_text(candidate.title)
    norm_content = _normalize_text(candidate.content)
    now = datetime.now(UTC)

    stmt = select(MemoryItem).where(
        MemoryItem.user_id == user_id,
        MemoryItem.status.in_(("active", "pending")),
        (MemoryItem.expires_at.is_(None)) | (MemoryItem.expires_at > now),
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()

    existing_items = list(db.scalars(stmt.order_by(MemoryItem.updated_at.desc()).limit(200)).all())

    for item in existing_items:
        if item.category == candidate.category and (
            item.content_hash == cand_hash or _normalize_text(item.content) == norm_content
        ):
            return DuplicateConflictResult(
                is_duplicate=True,
                matched_memory_id=item.id,
                reason_code="EXACT_OR_NORMALIZED_DUPLICATE",
            )

    for item in existing_items:
        same_title = bool(norm_title) and _normalize_text(item.title) == norm_title
        same_cat = item.category == candidate.category
        explicit_conflict_hint = (
            candidate.potential_conflict_with_id is not None
            and str(item.id) == candidate.potential_conflict_with_id
        )
        contradictory = same_cat and (
            same_title or _are_values_contradictory(item.content, candidate.content)
        )
        if explicit_conflict_hint or contradictory:
            overwrites_user = (
                item.provenance_type in _HIGH_TRUST_PROVENANCES
                and authoritative_provenance not in _HIGH_TRUST_PROVENANCES
            )
            return DuplicateConflictResult(
                is_conflict=True,
                conflicting_memory_id=item.id,
                overwrites_user_stated=overwrites_user,
                reason_code=(
                    "CONFLICTS_WITH_USER_STATED"
                    if overwrites_user
                    else "POTENTIAL_CONFLICT_DETECTED"
                ),
            )

    return DuplicateConflictResult()


def _validate_optional_owned_refs(db: Session, source_context: TrustedSourceContext) -> None:
    if source_context.project_id is not None:
        owned = db.scalar(
            select(Project.id).where(
                Project.id == source_context.project_id,
                Project.user_id == source_context.user_id,
            )
        )
        if owned is None:
            raise MemoryNotFoundError("Project not found for authenticated user.")
    if source_context.goal_id is not None:
        owned = db.scalar(
            select(Goal.id).where(
                Goal.id == source_context.goal_id,
                Goal.user_id == source_context.user_id,
            )
        )
        if owned is None:
            raise MemoryNotFoundError("Goal not found for authenticated user.")
    if source_context.source_workflow_id is not None:
        owned = db.scalar(
            select(Workflow.id).where(
                Workflow.id == source_context.source_workflow_id,
                Workflow.user_id == source_context.user_id,
            )
        )
        if owned is None:
            raise MemoryNotFoundError("Workflow not found for authenticated user.")


def evaluate_and_admit_candidate(
    db: Session,
    *,
    candidate: MemoryCandidateProposal,
    source_context: TrustedSourceContext,
) -> AdmissionResult:
    """Deterministically evaluate a single candidate and persist only if policy permits."""
    _validate_optional_owned_refs(db, source_context)

    if db.bind is not None and db.bind.dialect.name == "postgresql":
        # Serialize concurrent admission checks for the same user on PostgreSQL
        db.execute(select(User.id).where(User.id == source_context.user_id).with_for_update())

    # 1. Deterministic sensitivity gate (runs independently of Gemini)
    screening = screen_memory_sensitivity(title=candidate.title, content=candidate.content)
    if screening.blocked:
        record_audit_event(
            db,
            actor_id=source_context.user_id,
            event_type="memory.admission_rejected",
            entity_type="memory_candidate",
            entity_id=None,
            metadata={
                "decision": "REJECT",
                "reason_codes": screening.reason_codes,
                "category_flags": screening.category_flags,
            },
        )
        db.flush()
        return AdmissionResult(
            decision="REJECT",
            reason_codes=screening.reason_codes,
        )

    # 2. Authoritative provenance & source trust
    auth_prov, auth_trust = validate_provenance_and_trust(
        proposed_provenance=candidate.proposed_provenance_type,
        source_context=source_context,
    )

    # 3. Working-memory TTL enforcement
    expires_at: datetime | None = None
    if candidate.category == "working":
        ttl_hours = candidate.working_ttl_hours or 24
        expires_at = datetime.now(UTC) + timedelta(hours=ttl_hours)

    # 4. Duplicate & conflict detection
    dup_conflict = detect_duplicate_and_conflict(
        db,
        user_id=source_context.user_id,
        candidate=candidate,
        authoritative_provenance=auth_prov,
    )
    if dup_conflict.is_duplicate:
        record_audit_event(
            db,
            actor_id=source_context.user_id,
            event_type="memory.admission_duplicate",
            entity_type="memory_item",
            entity_id=dup_conflict.matched_memory_id,
            metadata={"decision": "DUPLICATE", "reason_code": dup_conflict.reason_code},
        )
        db.flush()
        return AdmissionResult(
            decision="DUPLICATE",
            reason_codes=[dup_conflict.reason_code],
            matched_memory_id=dup_conflict.matched_memory_id,
            provenance_type=auth_prov,
            source_trust=auth_trust,
        )

    source_ref = source_context.source_ref or candidate.source_ref

    if dup_conflict.is_conflict:
        pending_item = create_memory(
            db,
            user_id=source_context.user_id,
            category=candidate.category,
            title=candidate.title,
            content=candidate.content,
            provenance_type=auth_prov,
            source_trust=auth_trust,
            source_ref=source_ref,
            source_workflow_id=source_context.source_workflow_id,
            project_id=source_context.project_id,
            goal_id=source_context.goal_id,
            confidence=candidate.confidence,
            confirmation_status="unconfirmed",
            status="pending",
            expires_at=expires_at,
            actor_type="curator" if auth_prov == "ai_inferred" else "user",
        )
        if dup_conflict.conflicting_memory_id is not None:
            create_memory_relationship(
                db,
                user_id=source_context.user_id,
                source_memory_id=pending_item.id,
                target_memory_id=dup_conflict.conflicting_memory_id,
                relation_type="contradicts",
            )
        record_audit_event(
            db,
            actor_id=source_context.user_id,
            event_type="memory.admission_conflict",
            entity_type="memory_item",
            entity_id=pending_item.id,
            metadata={
                "decision": "CONFLICT",
                "reason_code": dup_conflict.reason_code,
                "conflicting_memory_id": str(dup_conflict.conflicting_memory_id),
            },
        )
        db.flush()
        return AdmissionResult(
            decision="CONFLICT",
            reason_codes=[dup_conflict.reason_code],
            memory_id=pending_item.id,
            conflicting_memory_id=dup_conflict.conflicting_memory_id,
            provenance_type=auth_prov,
            source_trust=auth_trust,
        )

    # 5. Deterministic admission decision: ACCEPT vs PENDING_CONFIRMATION
    can_auto_accept = False
    reason_codes: list[str] = []

    if auth_prov in _HIGH_TRUST_PROVENANCES:
        can_auto_accept = True
        reason_codes.append("TRUSTED_USER_PROVENANCE")
    elif (
        source_context.allow_auto_admit_low_risk
        and auth_prov in ("workflow_derived", "document_derived")
        and candidate.category in ("episodic", "project", "goal", "working")
        and candidate.confidence >= 0.80
        and not candidate.recommend_confirmation
    ):
        can_auto_accept = True
        reason_codes.append("POLICY_AUTO_ADMIT_LOW_RISK")
    else:
        reason_codes.append("REQUIRES_USER_CONFIRMATION")

    decision: AdmissionDecision = "ACCEPT" if can_auto_accept else "PENDING_CONFIRMATION"
    persisted = create_memory(
        db,
        user_id=source_context.user_id,
        category=candidate.category,
        title=candidate.title,
        content=candidate.content,
        provenance_type=auth_prov,
        source_trust=auth_trust,
        source_ref=source_ref,
        source_workflow_id=source_context.source_workflow_id,
        project_id=source_context.project_id,
        goal_id=source_context.goal_id,
        confidence=candidate.confidence,
        confirmation_status="confirmed" if can_auto_accept else "unconfirmed",
        status="active" if can_auto_accept else "pending",
        expires_at=expires_at,
        actor_type="user" if auth_prov in _HIGH_TRUST_PROVENANCES else "curator",
    )
    record_audit_event(
        db,
        actor_id=source_context.user_id,
        event_type="memory.admission_decided",
        entity_type="memory_item",
        entity_id=persisted.id,
        metadata={
            "decision": decision,
            "provenance_type": auth_prov,
            "source_trust": auth_trust,
            "reason_codes": reason_codes,
        },
    )
    db.flush()
    return AdmissionResult(
        decision=decision,
        reason_codes=reason_codes,
        memory_id=persisted.id,
        provenance_type=auth_prov,
        source_trust=auth_trust,
    )


def admit_curation_proposal(
    db: Session,
    *,
    proposal: MemoryCurationProposal,
    source_context: TrustedSourceContext,
) -> list[AdmissionResult]:
    """Evaluate and admit all candidates in a MemoryCurationProposal deterministically."""
    return [
        evaluate_and_admit_candidate(db, candidate=cand, source_context=source_context)
        for cand in proposal.candidates
    ]


def confirm_candidate_memory(
    db: Session,
    *,
    user_id: uuid.UUID,
    memory_id: uuid.UUID,
    confirm: bool = True,
) -> MemoryItem:
    """Atomically and idempotently confirm or reject a pending memory candidate.

    Revalidates ownership, status, expiration, sensitivity screening, duplicates, and
    conflicts before activating. Confirmation records user confirmation of the candidate
    without ever overwriting or deleting conflicting existing memories.
    """
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(select(User.id).where(User.id == user_id).with_for_update())

    item = db.scalar(
        select(MemoryItem).where(MemoryItem.id == memory_id, MemoryItem.user_id == user_id)
    )
    if item is None:
        raise MemoryNotFoundError("Memory item not found.")

    # Idempotent return if already in the target confirmed/rejected state
    if confirm and item.status == "active" and item.confirmation_status == "confirmed":
        return item
    if not confirm and item.status == "archived" and item.confirmation_status == "rejected":
        return item

    if item.status in ("archived", "superseded"):
        raise MemoryPersistenceError(f"Memory in status '{item.status}' cannot be confirmed.")

    now = datetime.now(UTC)
    if item.expires_at is not None:
        exp = item.expires_at if item.expires_at.tzinfo else item.expires_at.replace(tzinfo=UTC)
        if exp <= now:
            raise MemoryPersistenceError("Expired memory cannot be confirmed.")

    if not confirm:
        return confirm_memory(db, user_id=user_id, memory_id=memory_id, confirm=False)

    # Re-run deterministic sensitivity screening
    screening = screen_memory_sensitivity(title=item.title, content=item.content)
    if screening.blocked:
        confirm_memory(db, user_id=user_id, memory_id=memory_id, confirm=False)
        record_audit_event(
            db,
            actor_id=user_id,
            event_type="memory.confirmation_rejected_sensitive",
            entity_type="memory_item",
            entity_id=item.id,
            metadata={"reason_codes": screening.reason_codes},
        )
        db.flush()
        raise MemoryPersistenceError("Candidate rejected by sensitivity screening.")

    # Re-check against other active memories belonging to the same user
    other_actives = list(
        db.scalars(
            select(MemoryItem).where(
                MemoryItem.user_id == user_id,
                MemoryItem.id != item.id,
                MemoryItem.status == "active",
                (MemoryItem.expires_at.is_(None)) | (MemoryItem.expires_at > now),
            )
        ).all()
    )
    norm_item_content = _normalize_text(item.content)
    norm_item_title = _normalize_text(item.title)

    for other in other_actives:
        if other.category == item.category and (
            other.content_hash == item.content_hash
            or _normalize_text(other.content) == norm_item_content
        ):
            raise MemoryPersistenceError("Duplicate active memory already exists.")

    for other in other_actives:
        same_title = bool(norm_item_title) and _normalize_text(other.title) == norm_item_title
        if other.category == item.category and (
            same_title or _are_values_contradictory(other.content, item.content)
        ):
            # Record contradicts link if not already present; preserve both records intact
            from app.db.models import MemoryRelationship

            existing_rel = db.scalar(
                select(MemoryRelationship).where(
                    MemoryRelationship.source_memory_id == item.id,
                    MemoryRelationship.target_memory_id == other.id,
                    MemoryRelationship.relation_type == "contradicts",
                )
            )
            if existing_rel is None:
                create_memory_relationship(
                    db,
                    user_id=user_id,
                    source_memory_id=item.id,
                    target_memory_id=other.id,
                    relation_type="contradicts",
                )

    return confirm_memory(db, user_id=user_id, memory_id=memory_id, confirm=True)

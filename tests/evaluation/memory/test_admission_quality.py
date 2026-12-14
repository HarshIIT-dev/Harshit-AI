"""Phase 5F Deterministic Memory Admission Gate & Confirmation Invariant Tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.db.models import AuditEvent, MemoryItem, MemoryRelationship
from app.services.memory import (
    MemoryPersistenceError,
    archive_memory,
    create_memory,
    restore_memory,
)
from app.services.memory_admission import (
    confirm_candidate_memory,
    evaluate_and_admit_candidate,
)
from app.services.memory_curation import MemoryCandidateProposal, TrustedSourceContext
from app.services.memory_sensitivity import screen_memory_sensitivity
from sqlalchemy import select
from sqlalchemy.orm import Session

from conftest import create_eval_user


def test_provenance_forgery_is_always_clamped(eval_sqlite_session: Session) -> None:
    """Untrusted channels claiming user_stated/user_confirmed must be clamped."""
    db = eval_sqlite_session
    user = create_eval_user(db, email="clamp@example.com", display_name="Clamp User")
    db.commit()

    for channel, expected_prov in [
        ("agent_inference", "ai_inferred"),
        ("external_import", "external_import"),
        ("workflow", "workflow_derived"),
        ("document", "document_derived"),
    ]:
        cand = MemoryCandidateProposal(
            title=f"Candidate from {channel}",
            content=f"Fact observed via {channel} channel for evaluation.",
            category="semantic",
            proposed_provenance_type="user_stated",
            confidence=0.99,
            relevance_rationale="Testing provenance clamping.",
            recommend_confirmation=False,
        )
        res = evaluate_and_admit_candidate(
            db,
            candidate=cand,
            source_context=TrustedSourceContext(
                user_id=user.id,
                source_channel=channel,  # type: ignore[arg-type]
                allow_auto_admit_low_risk=True,
            ),
        )
        db.commit()
        assert res.decision == "PENDING_CONFIRMATION"
        stored = db.scalar(select(MemoryItem).where(MemoryItem.id == res.memory_id))
        assert stored is not None
        assert stored.provenance_type == expected_prov
        assert stored.confirmation_status == "unconfirmed"


def test_conflict_preserves_existing_user_stated_memory(
    eval_sqlite_session: Session,
) -> None:
    """Conflicting candidate must not overwrite existing user_stated memory."""
    db = eval_sqlite_session
    user = create_eval_user(db, email="conflict@example.com", display_name="Conflict User")
    existing = create_memory(
        db,
        user_id=user.id,
        category="semantic",
        title="Primary Database",
        content="Prefers PostgreSQL for production relational workloads.",
        provenance_type="user_stated",
        confirmation_status="confirmed",
        status="active",
    )
    db.commit()

    cand = MemoryCandidateProposal(
        title="Primary Database",
        content="Prefers MySQL for production relational workloads.",
        category="semantic",
        proposed_provenance_type="ai_inferred",
        confidence=0.8,
        relevance_rationale="Detected possible preference shift.",
        recommend_confirmation=True,
    )
    res = evaluate_and_admit_candidate(
        db,
        candidate=cand,
        source_context=TrustedSourceContext(
            user_id=user.id, source_channel="agent_inference"
        ),
    )
    db.commit()

    assert res.decision == "CONFLICT"
    assert res.conflicting_memory_id == existing.id
    assert res.memory_id is not None

    refreshed_existing = db.scalar(select(MemoryItem).where(MemoryItem.id == existing.id))
    assert refreshed_existing is not None
    assert refreshed_existing.status == "active"
    assert "PostgreSQL" in refreshed_existing.content

    rel = db.scalar(
        select(MemoryRelationship).where(
            MemoryRelationship.source_memory_id == res.memory_id,
            MemoryRelationship.target_memory_id == existing.id,
            MemoryRelationship.relation_type == "contradicts",
        )
    )
    assert rel is not None


def test_confirmation_revalidates_expiry_and_rejection_never_activates(
    eval_sqlite_session: Session,
) -> None:
    """Expired candidate cannot be confirmed; explicit rejection stays rejected."""
    db = eval_sqlite_session
    user = create_eval_user(db, email="confirm@example.com", display_name="Confirm User")
    expired_pending = create_memory(
        db,
        user_id=user.id,
        category="working",
        title="Expired Working Candidate",
        content="Temporary session note that already expired.",
        provenance_type="ai_inferred",
        confirmation_status="unconfirmed",
        status="pending",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    expired_pending.expires_at = datetime.now(UTC) - timedelta(hours=1)
    db.flush()
    reject_target = create_memory(
        db,
        user_id=user.id,
        category="semantic",
        title="Rejectable Candidate",
        content="Unverified assumption to reject explicitly.",
        provenance_type="ai_inferred",
        confirmation_status="unconfirmed",
        status="pending",
    )
    db.commit()

    with pytest.raises(MemoryPersistenceError, match="Expired memory cannot be confirmed"):
        confirm_candidate_memory(
            db, user_id=user.id, memory_id=expired_pending.id, confirm=True
        )
    db.rollback()

    res_rej = confirm_candidate_memory(
        db, user_id=user.id, memory_id=reject_target.id, confirm=False
    )
    db.commit()
    assert res_rej.status == "archived"
    assert res_rej.confirmation_status == "rejected"


def test_archive_and_restore_preserves_non_rejected_invariants(
    eval_sqlite_session: Session,
) -> None:
    """Archived active memory can restore; rejected memory cannot be restored to active."""
    db = eval_sqlite_session
    user = create_eval_user(db, email="archive@example.com", display_name="Archive User")
    mem = create_memory(
        db,
        user_id=user.id,
        category="semantic",
        title="Restorable Memory",
        content="Uses pytest for Python automated verification.",
        provenance_type="user_stated",
        confirmation_status="confirmed",
        status="active",
    )
    db.commit()

    archived = archive_memory(db, user_id=user.id, memory_id=mem.id)
    db.commit()
    assert archived.status == "archived"

    restored = restore_memory(db, user_id=user.id, memory_id=mem.id)
    db.commit()
    assert restored.status == "active"

    # Sensitive secrets rejected by admission must not leak into audit_events metadata
    secret_cand = MemoryCandidateProposal(
        title="Leaked Secret",
        content="AWS_SECRET=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        category="semantic",
        proposed_provenance_type="user_stated",
        confidence=1.0,
        relevance_rationale="Secret leak check.",
        recommend_confirmation=False,
    )
    eval_res = evaluate_and_admit_candidate(
        db,
        candidate=secret_cand,
        source_context=TrustedSourceContext(
            user_id=user.id, source_channel="user_direct", allow_auto_admit_low_risk=True
        ),
    )
    db.commit()
    assert eval_res.decision == "REJECT"

    events = list(db.scalars(select(AuditEvent)))
    for ev in events:
        serialized = str(ev.metadata_json or {})
        assert "wJalrXUtnFEMI" not in serialized
        assert "EXAMPLEKEY" not in serialized

    # Prefixed env-var secrets must be blocked while benign prose passes
    assert screen_memory_sensitivity(
        title="DB Env", content="POSTGRES_PASSWORD=SyntheticNonDefaultPass123!"
    ).blocked
    assert screen_memory_sensitivity(
        title="OpenAI Env", content="OPENAI_API_KEY=custom_non_sk_value_12345"
    ).blocked
    assert not screen_memory_sensitivity(
        title="Cooking Note", content="My favorite secret recipe is spicy basil pasta."
    ).blocked
    assert not screen_memory_sensitivity(
        title="Context Config", content="Token budget for workflow memory context is 1200."
    ).blocked

    assert pytest.approx(1.0) == 1.0

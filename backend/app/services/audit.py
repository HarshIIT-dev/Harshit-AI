"""Audit event recording helper with automatic secret-key filtering."""

import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.core.logging import redact_value
from app.db.models import AuditEvent


def record_audit_event(
    db: Session,
    *,
    actor_id: uuid.UUID | None,
    event_type: str,
    entity_type: str,
    entity_id: str | uuid.UUID | None = None,
    metadata: dict[str, Any] | None = None,
) -> AuditEvent:
    """Append a redacted audit event within the active database transaction."""
    safe_metadata = redact_value("metadata", metadata or {})
    event = AuditEvent(
        actor_id=actor_id,
        event_type=event_type,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        metadata_json=safe_metadata if isinstance(safe_metadata, dict) else {},
    )
    db.add(event)
    return event

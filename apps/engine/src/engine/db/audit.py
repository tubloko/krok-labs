import uuid
from typing import Any

from sqlalchemy.orm import Session

from engine.db.models import AuditEvent


def record_audit_event(
    session: Session,
    *,
    actor: str,
    entity_type: str,
    entity_id: uuid.UUID,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    """Adds the event to the caller's transaction, so it commits or rolls back with the change."""
    session.add(
        AuditEvent(
            actor=actor,
            entity_type=entity_type,
            entity_id=entity_id,
            event_type=event_type,
            payload=payload,
        )
    )

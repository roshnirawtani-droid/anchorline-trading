"""Append-only audit trail of everything the system does."""
from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.models import AuditLog

log = logging.getLogger("anchorline")


def audit(
    db: Session,
    actor: str,
    action: str,
    entity: str = "",
    entity_id: object = "",
    details: dict | None = None,
    level: str = "info",
) -> AuditLog:
    entry = AuditLog(
        actor=actor,
        action=action,
        entity=entity,
        entity_id=str(entity_id) if entity_id is not None else "",
        details=details or {},
        level=level,
    )
    db.add(entry)
    db.flush()
    getattr(log, "warning" if level == "warning" else "error" if level == "error" else "info")(
        "%s %s %s:%s %s", actor, action, entity, entity_id, details or ""
    )
    return entry

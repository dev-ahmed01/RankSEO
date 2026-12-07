"""Append-only audit trail helpers.

Audit rows are never updated or deleted by application code: a correction is a
new event. Values recorded for metadata changes keep both the previous and the
new value so a reviewer can reconstruct any change.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import AuditEvent, User


def record_audit(
    session: Session,
    *,
    action: str,
    workspace_id: str | None = None,
    actor: User | None = None,
    actor_user_id: str | None = None,
    actor_email: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    summary: str | None = None,
    metadata: dict[str, Any] | None = None,
    previous_value: Any = None,
    new_value: Any = None,
    ip_hash: str | None = None,
) -> AuditEvent:
    payload: dict[str, Any] = dict(metadata or {})
    if previous_value is not None:
        payload["previous_value"] = previous_value
    if new_value is not None:
        payload["new_value"] = new_value
    event = AuditEvent(
        workspace_id=workspace_id,
        actor_user_id=actor.id if actor else actor_user_id,
        actor_email=actor.email if actor else actor_email,
        action=action,
        target_type=target_type,
        target_id=target_id,
        summary=summary,
        metadata_json=_scrub(payload),
        ip_hash=ip_hash,
    )
    session.add(event)
    return event


SENSITIVE_KEYS = {
    "password", "token", "refresh_token", "access_token", "client_secret", "secret",
    "private_key", "signing_key", "authorization", "cookie", "api_key", "credential",
}


def _scrub(payload: dict[str, Any], depth: int = 0) -> dict[str, Any]:
    """Drop anything credential-shaped before it reaches the audit log."""
    if depth > 4:
        return {}
    out: dict[str, Any] = {}
    for key, value in payload.items():
        lowered = str(key).lower()
        if any(marker in lowered for marker in SENSITIVE_KEYS):
            out[key] = "[redacted]"
        elif isinstance(value, dict):
            out[key] = _scrub(value, depth + 1)
        elif isinstance(value, (list, tuple)):
            out[key] = [
                _scrub(item, depth + 1) if isinstance(item, dict) else item for item in list(value)[:50]
            ]
        else:
            out[key] = value
    return out


def recent_events(session: Session, workspace_id: str, limit: int = 50) -> list[AuditEvent]:
    return list(
        session.execute(
            select(AuditEvent)
            .where(AuditEvent.workspace_id == workspace_id)
            .order_by(AuditEvent.created_at.desc())
            .limit(min(limit, 200))
        ).scalars()
    )

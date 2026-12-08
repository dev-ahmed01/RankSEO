"""Phase 12.6: data privacy and account management.

Deletion is a scheduled request with a grace period, not an instant
hard-delete - consistent with the rest of this codebase's bias toward
reversible steps over irreversible ones. The actual purge job (reading
AccountDeletionRequest rows whose scheduled_for has passed) is NOT
wired into the Celery beat schedule this batch - tracked explicitly in
docs/FEATURE_COMPLETENESS.md, not silently skipped.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from ..audit import record_audit
from ..deps import SessionDep, WorkspaceOwnerDep, api_error
from ..models import (
    AccountDeletionRequest,
    AuditEvent,
    Membership,
    Site,
    Subscription,
)

router = APIRouter(tags=["privacy"])

DELETION_GRACE_PERIOD_DAYS = 14


class DataExportOut(BaseModel):
    exported_at: datetime
    workspace: dict
    sites: list[dict]
    members: list[dict]
    subscription: dict | None
    recent_audit_events: list[dict]


@router.get("/workspaces/{workspace_id}/privacy/export", response_model=DataExportOut)
def export_workspace_data(context: WorkspaceOwnerDep, db: SessionDep) -> DataExportOut:
    """A reasonable, documented export of the account's own data - not a
    raw table dump, since internal ids/audit-log internals of other
    tenants are never relevant and must never leak via this path (every
    query below is scoped to context.id already)."""
    workspace = context.workspace
    sites = list(db.execute(select(Site).where(Site.workspace_id == context.id, Site.archived_at.is_(None))).scalars())
    members = db.execute(select(Membership).where(Membership.workspace_id == context.id)).scalars().all()
    subscription = db.execute(select(Subscription).where(Subscription.workspace_id == context.id)).scalar_one_or_none()
    recent_events = list(
        db.execute(select(AuditEvent).where(AuditEvent.workspace_id == context.id).order_by(AuditEvent.created_at.desc()).limit(500)).scalars()
    )

    record_audit(db, workspace_id=context.id, action="privacy.data_exported", actor=context.principal.user, target_type="workspace", target_id=context.id, summary="Workspace owner exported their data")
    db.commit()

    return DataExportOut(
        exported_at=datetime.now(timezone.utc),
        workspace={"id": workspace.id, "name": workspace.name, "kind": workspace.kind, "created_at": workspace.created_at.isoformat()},
        sites=[{"id": s.id, "name": s.name, "origin": s.origin, "url_prefix": s.url_prefix, "is_verified": s.is_verified} for s in sites],
        members=[{"user_id": m.user_id, "role": m.role} for m in members],
        subscription={"status": subscription.status, "plan_id": subscription.plan_id} if subscription else None,
        recent_audit_events=[{"action": e.action, "summary": e.summary, "created_at": e.created_at.isoformat()} for e in recent_events],
    )


class DeletionRequestIn(BaseModel):
    reason: str | None = None


class DeletionRequestOut(BaseModel):
    id: str
    status: str
    scheduled_for: datetime


@router.post("/workspaces/{workspace_id}/privacy/delete", response_model=DeletionRequestOut)
def request_workspace_deletion(payload: DeletionRequestIn, context: WorkspaceOwnerDep, db: SessionDep) -> DeletionRequestOut:
    existing = db.execute(
        select(AccountDeletionRequest).where(AccountDeletionRequest.workspace_id == context.id, AccountDeletionRequest.status == "pending")
    ).scalar_one_or_none()
    if existing is not None:
        return DeletionRequestOut(id=existing.id, status=existing.status, scheduled_for=existing.scheduled_for)

    scheduled_for = datetime.now(timezone.utc) + timedelta(days=DELETION_GRACE_PERIOD_DAYS)
    request = AccountDeletionRequest(
        workspace_id=context.id, requested_by_id=context.principal.user.id, reason=payload.reason,
        scheduled_for=scheduled_for, status="pending",
    )
    db.add(request)
    record_audit(db, workspace_id=context.id, action="privacy.deletion_requested", actor=context.principal.user, target_type="workspace", target_id=context.id, summary=f"Deletion requested, scheduled for {scheduled_for.date().isoformat()}")
    db.commit()
    return DeletionRequestOut(id=request.id, status=request.status, scheduled_for=request.scheduled_for)


@router.post("/workspaces/{workspace_id}/privacy/delete/cancel")
def cancel_workspace_deletion(context: WorkspaceOwnerDep, db: SessionDep) -> dict:
    request = db.execute(
        select(AccountDeletionRequest).where(AccountDeletionRequest.workspace_id == context.id, AccountDeletionRequest.status == "pending")
    ).scalar_one_or_none()
    if request is None:
        raise api_error(404, "no_pending_deletion", "No pending deletion request for this workspace.")
    request.status = "cancelled"
    record_audit(db, workspace_id=context.id, action="privacy.deletion_cancelled", actor=context.principal.user, target_type="workspace", target_id=context.id, summary="Deletion request cancelled")
    db.commit()
    return {"cancelled": True}

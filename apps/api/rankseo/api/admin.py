"""Phase 12.5: product administration - separate from workspace
ownership. Every endpoint here requires PlatformAdminDep
(User.is_platform_admin), never a workspace role; a workspace owner
has no access to this router merely by owning their own workspace.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import func, select

from ..audit import record_audit
from ..db import utcnow
from ..deps import PlatformAdminCsrfDep, PlatformAdminDep, SessionDep, api_error
from ..models import JobRun, Plan, PlatformAlert, Site, Subscription, Workspace

router = APIRouter(prefix="/admin", tags=["admin"])


class AdminWorkspaceOut(BaseModel):
    id: str
    name: str
    kind: str
    site_count: int
    plan_code: str | None
    subscription_status: str | None
    suspended: bool
    created_at: datetime


@router.get("/workspaces", response_model=list[AdminWorkspaceOut])
def list_workspaces(_: PlatformAdminDep, db: SessionDep, limit: int = 200) -> list[AdminWorkspaceOut]:
    rows = db.execute(
        select(Workspace, func.count(Site.id), Subscription.status, Plan.code)
        .outerjoin(Site, (Site.workspace_id == Workspace.id) & (Site.archived_at.is_(None)))
        .outerjoin(Subscription, Subscription.workspace_id == Workspace.id)
        .outerjoin(Plan, Plan.id == Subscription.plan_id)
        .group_by(Workspace.id, Subscription.status, Plan.code)
        .order_by(Workspace.created_at.desc())
        .limit(limit)
    ).all()
    return [
        AdminWorkspaceOut(
            id=workspace.id, name=workspace.name, kind=workspace.kind, site_count=int(count or 0),
            plan_code=plan_code, subscription_status=sub_status, suspended=workspace.suspended_at is not None,
            created_at=workspace.created_at,
        )
        for workspace, count, sub_status, plan_code in rows
    ]


class SuspendRequest(BaseModel):
    reason: str


@router.post("/workspaces/{workspace_id}/suspend")
def suspend_workspace(workspace_id: str, payload: SuspendRequest, admin: PlatformAdminCsrfDep, db: SessionDep) -> dict:
    workspace = db.get(Workspace, workspace_id)
    if workspace is None:
        raise api_error(404, "workspace_not_found", "Workspace not found.")
    workspace.suspended_at = utcnow()
    workspace.suspended_reason = payload.reason
    workspace.suspended_by_id = admin.user.id
    record_audit(db, workspace_id=workspace_id, action="admin.workspace_suspended", actor=admin.user, target_type="workspace", target_id=workspace_id, summary=f"Platform admin suspended this workspace: {payload.reason}")
    db.commit()
    return {"suspended": True}


@router.post("/workspaces/{workspace_id}/unsuspend")
def unsuspend_workspace(workspace_id: str, admin: PlatformAdminCsrfDep, db: SessionDep) -> dict:
    workspace = db.get(Workspace, workspace_id)
    if workspace is None:
        raise api_error(404, "workspace_not_found", "Workspace not found.")
    workspace.suspended_at = None
    workspace.suspended_reason = None
    workspace.suspended_by_id = None
    record_audit(db, workspace_id=workspace_id, action="admin.workspace_unsuspended", actor=admin.user, target_type="workspace", target_id=workspace_id, summary="Platform admin lifted the suspension")
    db.commit()
    return {"suspended": False}


class SystemHealthOut(BaseModel):
    jobs_queued: int
    jobs_running: int
    jobs_failed_last_24h: int
    jobs_succeeded_last_24h: int
    open_alerts: int
    total_workspaces: int
    total_sites: int


@router.get("/system-health", response_model=SystemHealthOut)
def system_health(_: PlatformAdminDep, db: SessionDep) -> SystemHealthOut:
    since = utcnow() - timedelta(hours=24)
    def _count(status: str, *, since_filter: bool = False) -> int:
        stmt = select(func.count(JobRun.id)).where(JobRun.status == status)
        if since_filter:
            stmt = stmt.where(JobRun.finished_at >= since)
        return int(db.execute(stmt).scalar_one())

    return SystemHealthOut(
        jobs_queued=_count("queued"), jobs_running=_count("running"),
        jobs_failed_last_24h=_count("failed", since_filter=True), jobs_succeeded_last_24h=_count("succeeded", since_filter=True),
        open_alerts=int(db.execute(select(func.count(PlatformAlert.id)).where(PlatformAlert.resolved_at.is_(None))).scalar_one()),
        total_workspaces=int(db.execute(select(func.count(Workspace.id))).scalar_one()),
        total_sites=int(db.execute(select(func.count(Site.id)).where(Site.archived_at.is_(None))).scalar_one()),
    )


class AlertOut(BaseModel):
    id: str
    severity: str
    category: str
    summary: str
    workspace_id: str | None
    created_at: datetime
    resolved_at: datetime | None


@router.get("/alerts", response_model=list[AlertOut])
def list_alerts(_: PlatformAdminDep, db: SessionDep, include_resolved: bool = False) -> list[AlertOut]:
    stmt = select(PlatformAlert).order_by(PlatformAlert.created_at.desc()).limit(200)
    if not include_resolved:
        stmt = stmt.where(PlatformAlert.resolved_at.is_(None))
    return [AlertOut.model_validate(alert) for alert in db.execute(stmt).scalars()]


@router.post("/alerts/{alert_id}/resolve")
def resolve_alert(alert_id: str, admin: PlatformAdminCsrfDep, db: SessionDep) -> dict:
    alert = db.get(PlatformAlert, alert_id)
    if alert is None:
        raise api_error(404, "alert_not_found", "Alert not found.")
    alert.resolved_at = datetime.now(timezone.utc)
    db.commit()
    return {"resolved": True}

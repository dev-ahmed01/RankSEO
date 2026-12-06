"""Jobs, audit log, overview dashboard and health checks."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Query
from sqlalchemy import func, or_, select, text

from ..audit import record_audit
from ..config import get_settings
from ..deps import (
    CsrfPrincipalDep,
    PaginationDep,
    PrincipalDep,
    SessionDep,
    SiteDep,
    WorkspaceDep,
    api_error,
)
from ..jobs import request_cancel
from ..models import JOB_QUEUED, JOB_RUNNING, AuditEvent, JobRun, Membership
from ..schemas import (
    AuditEventOut,
    HealthOut,
    JobOut,
    OverviewOut,
    PageMeta,
    Paginated,
)
from ..services.analytics import overview_payload

log = logging.getLogger(__name__)
router = APIRouter(tags=["system"])


# -------------------------------------------------------------------- health
@router.get("/health", response_model=HealthOut, tags=["health"])
def health(db: SessionDep) -> HealthOut:
    from .. import __version__

    settings = get_settings()
    checks: dict[str, object] = {}
    database_status = "ok"
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        database_status = f"error: {type(exc).__name__}"
    migrations_applied: bool | None = None
    try:
        version = db.execute(text("SELECT version_num FROM alembic_version")).scalar_one_or_none()
        migrations_applied = version is not None
        checks["alembic_version"] = version
    except Exception:  # noqa: BLE001 - table absent before the first migration
        migrations_applied = False

    queue: dict[str, int] = {}
    try:
        for status_value, count in db.execute(
            select(JobRun.status, func.count(JobRun.id))
            .where(JobRun.status.in_((JOB_QUEUED, JOB_RUNNING)))
            .group_by(JobRun.status)
        ).all():
            queue[status_value] = int(count)
    except Exception:  # noqa: BLE001
        queue = {}

    checks["google_oauth_configured"] = bool(settings.google_client_id and settings.google_client_secret)
    checks["token_encryption_configured"] = bool(settings.token_encryption_key)
    return HealthOut(
        status="ok" if database_status == "ok" else "degraded",
        version=__version__,
        environment=settings.env,
        database=database_status,
        migrations_applied=migrations_applied,
        worker_queue=queue,
        checks=checks,
    )


@router.get("/health/live", tags=["health"])
def liveness() -> dict[str, str]:
    return {"status": "ok"}


# ---------------------------------------------------------------------- jobs
@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: str, principal: PrincipalDep, db: SessionDep) -> JobOut:
    """Jobs are read through the caller's memberships, so cross-tenant ids 404."""
    row = db.execute(
        select(JobRun)
        .join(Membership, Membership.workspace_id == JobRun.workspace_id)
        .where(JobRun.id == job_id, Membership.user_id == principal.user.id)
    ).scalar_one_or_none()
    if row is None:
        raise api_error(404, "job_not_found", "Job not found.")
    return JobOut.model_validate(row)


@router.post("/jobs/{job_id}/cancel", response_model=JobOut)
def cancel_job(job_id: str, principal: CsrfPrincipalDep, db: SessionDep) -> JobOut:
    row = db.execute(
        select(JobRun)
        .join(Membership, Membership.workspace_id == JobRun.workspace_id)
        .where(
            JobRun.id == job_id,
            Membership.user_id == principal.user.id,
            Membership.role.in_(("owner", "editor")),
        )
    ).scalar_one_or_none()
    if row is None:
        raise api_error(404, "job_not_found", "Job not found.")
    if not request_cancel(db, row):
        raise api_error(409, "job_already_finished", f"That job is already {row.status}.")
    record_audit(
        db,
        workspace_id=row.workspace_id,
        action="job.cancel_requested",
        actor=principal.user,
        target_type="job_run",
        target_id=row.id,
        summary=f"Cancellation requested for {row.kind}",
    )
    db.commit()
    return JobOut.model_validate(row)


@router.get("/workspaces/{workspace_id}/jobs", response_model=Paginated[JobOut])
def list_jobs(
    context: WorkspaceDep,
    db: SessionDep,
    paging: PaginationDep,
    site_id: str | None = None,
    kind: str | None = Query(default=None, max_length=40),
    status_filter: str | None = Query(default=None, alias="status", max_length=20),
) -> Paginated[JobOut]:
    filters = [JobRun.workspace_id == context.id]
    if site_id:
        filters.append(JobRun.site_id == site_id)
    if kind:
        filters.append(JobRun.kind == kind)
    if status_filter:
        filters.append(JobRun.status.in_([s.strip() for s in status_filter.split(",") if s.strip()]))
    total = db.execute(select(func.count(JobRun.id)).where(*filters)).scalar_one()
    rows = list(
        db.execute(
            select(JobRun)
            .where(*filters)
            .order_by(JobRun.queued_at.desc())
            .limit(paging.limit)
            .offset(paging.offset)
        ).scalars()
    )
    return Paginated[JobOut](
        items=[JobOut.model_validate(row) for row in rows],
        meta=PageMeta(
            total=int(total),
            limit=paging.limit,
            offset=paging.offset,
            has_more=paging.offset + len(rows) < int(total),
            sort="queued_at",
            order="desc",
        ),
    )


# --------------------------------------------------------------------- audit
@router.get("/workspaces/{workspace_id}/audit", response_model=Paginated[AuditEventOut])
def list_audit(
    context: WorkspaceDep,
    db: SessionDep,
    paging: PaginationDep,
    action: str | None = Query(default=None, max_length=80),
    search: str | None = Query(default=None, max_length=200),
) -> Paginated[AuditEventOut]:
    filters = [AuditEvent.workspace_id == context.id]
    if action:
        filters.append(AuditEvent.action.like(f"{action}%"))
    if search:
        needle = f"%{search.strip().lower()}%"
        filters.append(
            or_(
                func.lower(func.coalesce(AuditEvent.summary, "")).like(needle),
                func.lower(func.coalesce(AuditEvent.actor_email, "")).like(needle),
                func.lower(AuditEvent.action).like(needle),
            )
        )
    total = db.execute(select(func.count(AuditEvent.id)).where(*filters)).scalar_one()
    rows = list(
        db.execute(
            select(AuditEvent)
            .where(*filters)
            .order_by(AuditEvent.created_at.desc())
            .limit(paging.limit)
            .offset(paging.offset)
        ).scalars()
    )
    return Paginated[AuditEventOut](
        items=[AuditEventOut.model_validate(row) for row in rows],
        meta=PageMeta(
            total=int(total),
            limit=paging.limit,
            offset=paging.offset,
            has_more=paging.offset + len(rows) < int(total),
            sort="created_at",
            order="desc",
        ),
    )


# ------------------------------------------------------------------ overview
@router.get("/sites/{site_id}/overview", response_model=OverviewOut)
def site_overview(
    context: SiteDep, db: SessionDep, window_days: int = Query(default=28, ge=7, le=180)
) -> OverviewOut:
    return overview_payload(db, context, window_days=window_days)

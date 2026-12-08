"""Phase 9.1-9.3: competitor registration, monitoring, and gap opportunities."""

from __future__ import annotations

from fastapi import APIRouter, status
from sqlalchemy import func, select

from ..audit import record_audit
from ..billing.usage import UsageLimitExceeded, check_standing_limit
from ..deps import PaginationDep, SessionDep, SiteDep, SiteEditorDep, api_error
from ..jobs import DuplicateJobError, enqueue
from ..models import CompetitorDomain, CompetitorPageSnapshot
from ..schemas import (
    CompetitorDomainOut,
    CompetitorPageSnapshotOut,
    CreateCompetitorDomainRequest,
    PageMeta,
    Paginated,
    UpdateCompetitorDomainRequest,
)
from ..tasks import JOB_COMPETITOR_MONITOR

router = APIRouter(tags=["competitive"])

MAX_MONITORING_SCOPE = 20


@router.get("/sites/{site_id}/competitors", response_model=list[CompetitorDomainOut])
def list_competitors(context: SiteDep, db: SessionDep) -> list[CompetitorDomainOut]:
    rows = db.execute(
        select(CompetitorDomain).where(CompetitorDomain.site_id == context.id, CompetitorDomain.workspace_id == context.workspace_id).order_by(CompetitorDomain.created_at.desc())
    ).scalars()
    return [CompetitorDomainOut.model_validate(r) for r in rows]


@router.post("/sites/{site_id}/competitors", response_model=CompetitorDomainOut, status_code=status.HTTP_201_CREATED)
def create_competitor(payload: CreateCompetitorDomainRequest, context: SiteEditorDep, db: SessionDep) -> CompetitorDomainOut:
    domain = payload.domain.strip().lower().removeprefix("https://").removeprefix("http://").split("/")[0]
    existing = db.execute(select(CompetitorDomain).where(CompetitorDomain.site_id == context.id, CompetitorDomain.domain == domain)).scalar_one_or_none()
    if existing is not None:
        raise api_error(409, "competitor_already_registered", f"'{domain}' is already registered for this site.", field="domain")

    current_monitors = db.execute(select(func.count(CompetitorDomain.id)).where(CompetitorDomain.workspace_id == context.workspace_id)).scalar_one()
    try:
        check_standing_limit(db, context.workspace_id, "max_competitor_monitors", current_monitors)
    except UsageLimitExceeded as exc:
        raise api_error(
            402, "plan_limit_exceeded",
            f"This workspace's plan allows up to {exc.limit} competitor monitor(s); it already has {exc.current}. Upgrade the plan to add another.",
            field="domain",
        ) from exc

    competitor = CompetitorDomain(
        workspace_id=context.workspace_id, site_id=context.id, name=payload.name.strip(), domain=domain,
        geographic_markets=payload.geographic_markets, business_category=payload.business_category,
        relevant_services=payload.relevant_services, monitoring_scope=payload.monitoring_scope[:MAX_MONITORING_SCOPE],
        notes=payload.notes, monitoring_frequency=payload.monitoring_frequency,
        created_by_id=context.workspace.principal.user.id,
    )
    db.add(competitor)
    db.flush()
    record_audit(db, workspace_id=context.workspace_id, action="competitor.registered", actor=context.workspace.principal.user, target_type="competitor_domain", target_id=competitor.id, summary=f"Registered competitor {domain}")
    db.commit()
    return CompetitorDomainOut.model_validate(competitor)


@router.patch("/sites/{site_id}/competitors/{competitor_id}", response_model=CompetitorDomainOut)
def update_competitor(competitor_id: str, payload: UpdateCompetitorDomainRequest, context: SiteEditorDep, db: SessionDep) -> CompetitorDomainOut:
    competitor = db.execute(select(CompetitorDomain).where(CompetitorDomain.id == competitor_id, CompetitorDomain.site_id == context.id, CompetitorDomain.workspace_id == context.workspace_id)).scalar_one_or_none()
    if competitor is None:
        raise api_error(404, "competitor_not_found", "Competitor not found.")
    data = payload.model_dump(exclude_unset=True)
    if "monitoring_scope" in data and data["monitoring_scope"] is not None:
        data["monitoring_scope"] = data["monitoring_scope"][:MAX_MONITORING_SCOPE]
    for key, value in data.items():
        setattr(competitor, key, value)
    db.commit()
    return CompetitorDomainOut.model_validate(competitor)


@router.delete("/sites/{site_id}/competitors/{competitor_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_competitor(competitor_id: str, context: SiteEditorDep, db: SessionDep) -> None:
    competitor = db.execute(select(CompetitorDomain).where(CompetitorDomain.id == competitor_id, CompetitorDomain.site_id == context.id, CompetitorDomain.workspace_id == context.workspace_id)).scalar_one_or_none()
    if competitor is None:
        raise api_error(404, "competitor_not_found", "Competitor not found.")
    db.delete(competitor)
    db.commit()


@router.get("/sites/{site_id}/competitors/{competitor_id}/snapshots", response_model=Paginated[CompetitorPageSnapshotOut])
def list_competitor_snapshots(competitor_id: str, context: SiteDep, db: SessionDep, paging: PaginationDep) -> Paginated[CompetitorPageSnapshotOut]:
    filters = [CompetitorPageSnapshot.competitor_id == competitor_id, CompetitorPageSnapshot.site_id == context.id, CompetitorPageSnapshot.workspace_id == context.workspace_id]
    total = db.execute(select(func.count(CompetitorPageSnapshot.id)).where(*filters)).scalar_one()
    rows = list(db.execute(select(CompetitorPageSnapshot).where(*filters).order_by(CompetitorPageSnapshot.fetched_at.desc()).limit(paging.limit).offset(paging.offset)).scalars())
    return Paginated[CompetitorPageSnapshotOut](
        items=[CompetitorPageSnapshotOut.model_validate(r) for r in rows],
        meta=PageMeta(total=int(total), limit=paging.limit, offset=paging.offset, has_more=paging.offset + len(rows) < int(total), sort="fetched_at", order="desc"),
    )


@router.post("/sites/{site_id}/competitors/{competitor_id}/monitor", status_code=status.HTTP_202_ACCEPTED)
def start_competitor_monitor(competitor_id: str, context: SiteEditorDep, db: SessionDep) -> dict[str, object]:
    competitor = db.execute(select(CompetitorDomain).where(CompetitorDomain.id == competitor_id, CompetitorDomain.site_id == context.id, CompetitorDomain.workspace_id == context.workspace_id)).scalar_one_or_none()
    if competitor is None:
        raise api_error(404, "competitor_not_found", "Competitor not found.")
    try:
        job = enqueue(
            db, kind=JOB_COMPETITOR_MONITOR, workspace_id=context.workspace_id, site_id=context.id,
            payload={"competitor_id": competitor.id}, idempotency_key=f"competitor_monitor:{competitor.id}",
            created_by_id=context.workspace.principal.user.id,
        )
    except DuplicateJobError as exc:
        raise api_error(409, "monitor_already_queued", "This competitor is already being monitored.", hint=f"Existing job: {exc.existing.id}") from exc
    db.commit()
    return {"job_id": job.id, "status": job.status}

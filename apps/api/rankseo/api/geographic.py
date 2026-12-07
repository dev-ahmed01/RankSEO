"""Phase 9.5-9.7: geographic entities, business locations, and local SEO readiness."""

from __future__ import annotations

from fastapi import APIRouter, status
from sqlalchemy import select

from ..audit import record_audit
from ..deps import SessionDep, SiteDep, SiteEditorDep, api_error
from ..jobs import DuplicateJobError, enqueue
from ..models import BusinessLocation, GeographicEntity, LocalSeoAssessment
from ..schemas import (
    BusinessLocationOut,
    CreateBusinessLocationRequest,
    GeographicEntityOut,
    LocalSeoAssessmentOut,
)
from ..tasks import JOB_GEO_AEO_SYNC

router = APIRouter(tags=["geographic"])


@router.get("/sites/{site_id}/geo/entities", response_model=list[GeographicEntityOut])
def list_geographic_entities(context: SiteDep, db: SessionDep) -> list[GeographicEntityOut]:
    rows = db.execute(
        select(GeographicEntity).where(GeographicEntity.site_id == context.id, GeographicEntity.workspace_id == context.workspace_id)
        .order_by(GeographicEntity.observed_impressions.desc())
    ).scalars()
    return [GeographicEntityOut.model_validate(r) for r in rows]


@router.get("/sites/{site_id}/geo/locations", response_model=list[BusinessLocationOut])
def list_business_locations(context: SiteDep, db: SessionDep) -> list[BusinessLocationOut]:
    rows = db.execute(select(BusinessLocation).where(BusinessLocation.site_id == context.id, BusinessLocation.workspace_id == context.workspace_id)).scalars()
    return [BusinessLocationOut.model_validate(r) for r in rows]


@router.post("/sites/{site_id}/geo/locations", response_model=BusinessLocationOut, status_code=status.HTTP_201_CREATED)
def create_business_location(payload: CreateBusinessLocationRequest, context: SiteEditorDep, db: SessionDep) -> BusinessLocationOut:
    location = BusinessLocation(workspace_id=context.workspace_id, site_id=context.id, **payload.model_dump())
    db.add(location)
    db.flush()
    record_audit(db, workspace_id=context.workspace_id, action="business_location.created", actor=context.workspace.principal.user, target_type="business_location", target_id=location.id, summary=f"Added location {location.name}")
    db.commit()
    return BusinessLocationOut.model_validate(location)


@router.delete("/sites/{site_id}/geo/locations/{location_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_business_location(location_id: str, context: SiteEditorDep, db: SessionDep) -> None:
    location = db.execute(select(BusinessLocation).where(BusinessLocation.id == location_id, BusinessLocation.site_id == context.id, BusinessLocation.workspace_id == context.workspace_id)).scalar_one_or_none()
    if location is None:
        raise api_error(404, "business_location_not_found", "Business location not found.")
    db.delete(location)
    db.commit()


@router.get("/sites/{site_id}/geo/local-seo", response_model=LocalSeoAssessmentOut | None)
def get_local_seo_assessment(context: SiteDep, db: SessionDep) -> LocalSeoAssessmentOut | None:
    row = db.execute(
        select(LocalSeoAssessment).where(LocalSeoAssessment.site_id == context.id, LocalSeoAssessment.workspace_id == context.workspace_id)
        .order_by(LocalSeoAssessment.created_at.desc()).limit(1)
    ).scalar_one_or_none()
    return LocalSeoAssessmentOut.model_validate(row) if row else None


@router.post("/sites/{site_id}/geo/sync", status_code=status.HTTP_202_ACCEPTED)
def start_geo_aeo_sync(context: SiteEditorDep, db: SessionDep) -> dict[str, object]:
    try:
        job = enqueue(
            db, kind=JOB_GEO_AEO_SYNC, workspace_id=context.workspace_id, site_id=context.id,
            payload={"trigger": "manual"}, idempotency_key=f"geo_aeo_sync:{context.id}",
            created_by_id=context.workspace.principal.user.id,
        )
    except DuplicateJobError as exc:
        raise api_error(409, "sync_already_queued", "A geographic/AEO sync for this site is already queued or running.", hint=f"Existing job: {exc.existing.id}") from exc
    db.commit()
    return {"job_id": job.id, "status": job.status}

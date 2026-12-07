"""Phase 9.8-9.11: GEO/AEO readiness and user-supplied AI visibility observations."""

from __future__ import annotations

from fastapi import APIRouter, status
from sqlalchemy import func, select

from ..audit import record_audit
from ..deps import PaginationDep, SessionDep, SiteDep, SiteEditorDep, api_error
from ..models import AiVisibilityObservation, GeoAeoReadinessSnapshot
from ..schemas import (
    AiVisibilityObservationOut,
    CreateAiVisibilityObservationRequest,
    GeoAeoReadinessOut,
    PageMeta,
    Paginated,
)

router = APIRouter(tags=["aeo"])


@router.get("/sites/{site_id}/aeo/readiness", response_model=GeoAeoReadinessOut | None)
def get_geo_aeo_readiness(context: SiteDep, db: SessionDep) -> GeoAeoReadinessOut | None:
    row = db.execute(
        select(GeoAeoReadinessSnapshot).where(GeoAeoReadinessSnapshot.site_id == context.id, GeoAeoReadinessSnapshot.workspace_id == context.workspace_id)
        .order_by(GeoAeoReadinessSnapshot.created_at.desc()).limit(1)
    ).scalar_one_or_none()
    return GeoAeoReadinessOut.model_validate(row) if row else None


@router.get("/sites/{site_id}/aeo/observations", response_model=Paginated[AiVisibilityObservationOut])
def list_ai_visibility_observations(context: SiteDep, db: SessionDep, paging: PaginationDep) -> Paginated[AiVisibilityObservationOut]:
    filters = [AiVisibilityObservation.site_id == context.id, AiVisibilityObservation.workspace_id == context.workspace_id]
    total = db.execute(select(func.count(AiVisibilityObservation.id)).where(*filters)).scalar_one()
    rows = list(
        db.execute(select(AiVisibilityObservation).where(*filters).order_by(AiVisibilityObservation.observed_date.desc()).limit(paging.limit).offset(paging.offset)).scalars()
    )
    return Paginated[AiVisibilityObservationOut](
        items=[AiVisibilityObservationOut.model_validate(r) for r in rows],
        meta=PageMeta(total=int(total), limit=paging.limit, offset=paging.offset, has_more=paging.offset + len(rows) < int(total), sort="observed_date", order="desc"),
    )


@router.post("/sites/{site_id}/aeo/observations", response_model=AiVisibilityObservationOut, status_code=status.HTTP_201_CREATED)
def create_ai_visibility_observation(payload: CreateAiVisibilityObservationRequest, context: SiteEditorDep, db: SessionDep) -> AiVisibilityObservationOut:
    observation = AiVisibilityObservation(
        workspace_id=context.workspace_id, site_id=context.id, recorded_by_user_id=context.workspace.principal.user.id,
        **payload.model_dump(),
    )
    db.add(observation)
    db.flush()
    record_audit(
        db, workspace_id=context.workspace_id, action="ai_visibility_observation.recorded", actor=context.workspace.principal.user,
        target_type="ai_visibility_observation", target_id=observation.id,
        summary=f"Recorded {observation.source_platform} observation for '{observation.query}'",
    )
    db.commit()
    return AiVisibilityObservationOut.model_validate(observation)


@router.delete("/sites/{site_id}/aeo/observations/{observation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_ai_visibility_observation(observation_id: str, context: SiteEditorDep, db: SessionDep) -> None:
    observation = db.execute(
        select(AiVisibilityObservation).where(AiVisibilityObservation.id == observation_id, AiVisibilityObservation.site_id == context.id, AiVisibilityObservation.workspace_id == context.workspace_id)
    ).scalar_one_or_none()
    if observation is None:
        raise api_error(404, "observation_not_found", "AI visibility observation not found.")
    db.delete(observation)
    db.commit()

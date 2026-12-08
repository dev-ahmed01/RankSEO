"""Phase 8: content gaps, internal linking recommendations, and the job
that computes them. Content decay is deliberately surfaced through the
existing /sites/{id}/opportunities endpoint (type=content_decay) rather
than a new one - see docs/CONTENT_INTELLIGENCE.md.
"""

from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Query, status
from sqlalchemy import func, select

from ..audit import record_audit
from ..content.linking import compute_link_graph_stats
from ..deps import PaginationDep, SessionDep, SiteDep, SiteEditorDep, api_error, validated_sort
from ..jobs import DuplicateJobError, enqueue
from ..models import (
    CONTENT_GAP_STATES,
    LINK_RECOMMENDATION_STATES,
    ContentGapBrief,
    InternalLinkRecommendation,
    Page,
)
from ..schemas import (
    ContentGapBriefOut,
    InternalLinkRecommendationOut,
    LinkGraphStatsOut,
    PageMeta,
    Paginated,
    UpdateContentGapBriefRequest,
    UpdateLinkRecommendationRequest,
)
from ..tasks import JOB_CONTENT_INTELLIGENCE

router = APIRouter(tags=["content"])

GAP_SORTS = {"priority": ContentGapBrief.priority, "coverage_score": ContentGapBrief.coverage_score, "updated_at": ContentGapBrief.updated_at}
LINK_SORTS = {
    "estimated_benefit": InternalLinkRecommendation.estimated_benefit,
    "topic_similarity": InternalLinkRecommendation.topic_similarity,
    "updated_at": InternalLinkRecommendation.updated_at,
}


@router.get("/sites/{site_id}/content/gaps", response_model=Paginated[ContentGapBriefOut])
def list_content_gaps(
    context: SiteDep, db: SessionDep, paging: PaginationDep,
    status_filter: str | None = Query(default=None, alias="status", max_length=20),
) -> Paginated[ContentGapBriefOut]:
    sort_field = validated_sort(paging, GAP_SORTS, "priority")
    filters = [ContentGapBrief.site_id == context.id, ContentGapBrief.workspace_id == context.workspace_id]
    if status_filter:
        if status_filter not in CONTENT_GAP_STATES:
            raise api_error(422, "invalid_status", f"Unknown status: {status_filter}.", field="status")
        filters.append(ContentGapBrief.status == status_filter)
    total = db.execute(select(func.count(ContentGapBrief.id)).where(*filters)).scalar_one()
    column = GAP_SORTS[sort_field]
    ordered = column.desc() if paging.order == "desc" else column.asc()
    rows = list(db.execute(select(ContentGapBrief).where(*filters).order_by(ordered).limit(paging.limit).offset(paging.offset)).scalars())
    return Paginated[ContentGapBriefOut](
        items=[ContentGapBriefOut.model_validate(r) for r in rows],
        meta=PageMeta(total=int(total), limit=paging.limit, offset=paging.offset, has_more=paging.offset + len(rows) < int(total), sort=sort_field, order=paging.order),
    )


@router.patch("/sites/{site_id}/content/gaps/{gap_id}", response_model=ContentGapBriefOut)
def update_content_gap(gap_id: str, payload: UpdateContentGapBriefRequest, context: SiteEditorDep, db: SessionDep) -> ContentGapBriefOut:
    gap = db.execute(select(ContentGapBrief).where(ContentGapBrief.id == gap_id, ContentGapBrief.site_id == context.id, ContentGapBrief.workspace_id == context.workspace_id)).scalar_one_or_none()
    if gap is None:
        raise api_error(404, "content_gap_not_found", "Content gap brief not found.")
    previous = gap.status
    gap.status = payload.status
    if payload.note:
        gap.status_note = payload.note.strip()[:2000]
    record_audit(
        db, workspace_id=context.workspace_id, action=f"content_gap.{payload.status}", actor=context.workspace.principal.user,
        target_type="content_gap_brief", target_id=gap.id, summary=f"{gap.title} -> {payload.status}",
        previous_value={"status": previous}, new_value={"status": payload.status},
    )
    db.commit()
    return ContentGapBriefOut.model_validate(gap)


@router.get("/sites/{site_id}/content/linking", response_model=Paginated[InternalLinkRecommendationOut])
def list_link_recommendations(
    context: SiteDep, db: SessionDep, paging: PaginationDep,
    status_filter: str | None = Query(default=None, alias="status", max_length=20),
) -> Paginated[InternalLinkRecommendationOut]:
    sort_field = validated_sort(paging, LINK_SORTS, "estimated_benefit")
    filters = [InternalLinkRecommendation.site_id == context.id, InternalLinkRecommendation.workspace_id == context.workspace_id]
    if status_filter:
        if status_filter not in LINK_RECOMMENDATION_STATES:
            raise api_error(422, "invalid_status", f"Unknown status: {status_filter}.", field="status")
        filters.append(InternalLinkRecommendation.status == status_filter)
    total = db.execute(select(func.count(InternalLinkRecommendation.id)).where(*filters)).scalar_one()
    column = LINK_SORTS[sort_field]
    ordered = column.desc() if paging.order == "desc" else column.asc()
    rows = list(db.execute(select(InternalLinkRecommendation).where(*filters).order_by(ordered).limit(paging.limit).offset(paging.offset)).scalars())
    return Paginated[InternalLinkRecommendationOut](
        items=[InternalLinkRecommendationOut.model_validate(r) for r in rows],
        meta=PageMeta(total=int(total), limit=paging.limit, offset=paging.offset, has_more=paging.offset + len(rows) < int(total), sort=sort_field, order=paging.order),
    )


@router.patch("/sites/{site_id}/content/linking/{rec_id}", response_model=InternalLinkRecommendationOut)
def update_link_recommendation(rec_id: str, payload: UpdateLinkRecommendationRequest, context: SiteEditorDep, db: SessionDep) -> InternalLinkRecommendationOut:
    rec = db.execute(select(InternalLinkRecommendation).where(InternalLinkRecommendation.id == rec_id, InternalLinkRecommendation.site_id == context.id, InternalLinkRecommendation.workspace_id == context.workspace_id)).scalar_one_or_none()
    if rec is None:
        raise api_error(404, "link_recommendation_not_found", "Internal link recommendation not found.")
    previous = rec.status
    rec.status = payload.status
    if payload.note:
        rec.status_note = payload.note.strip()[:2000]
    record_audit(
        db, workspace_id=context.workspace_id, action=f"internal_link_recommendation.{payload.status}", actor=context.workspace.principal.user,
        target_type="internal_link_recommendation", target_id=rec.id, summary=f"{rec.source_page_url} -> {rec.destination_page_url}: {payload.status}",
        previous_value={"status": previous}, new_value={"status": payload.status},
    )
    db.commit()
    return InternalLinkRecommendationOut.model_validate(rec)


@router.get("/sites/{site_id}/content/linking-stats", response_model=LinkGraphStatsOut)
def get_link_graph_stats(context: SiteDep, db: SessionDep) -> LinkGraphStatsOut:
    pages = list(db.execute(select(Page).where(Page.site_id == context.id, Page.workspace_id == context.workspace_id, Page.is_active.is_(True))).scalars())
    stats = compute_link_graph_stats(pages)
    # LinkGraphStats is a slots=True dataclass - no instance __dict__,
    # confirmed by actually calling this route and getting an
    # AttributeError (the same bug existed in tasks.py's
    # content_intelligence job, fixed there too).
    return LinkGraphStatsOut(**asdict(stats))


@router.post("/sites/{site_id}/content/runs", status_code=status.HTTP_202_ACCEPTED)
def start_content_intelligence_run(context: SiteEditorDep, db: SessionDep) -> dict[str, object]:
    try:
        job = enqueue(
            db, kind=JOB_CONTENT_INTELLIGENCE, workspace_id=context.workspace_id, site_id=context.id,
            payload={"trigger": "manual"}, idempotency_key=f"content_intelligence:{context.id}",
            created_by_id=context.workspace.principal.user.id,
        )
    except DuplicateJobError as exc:
        raise api_error(409, "run_already_queued", "A content intelligence run for this site is already queued or running.", hint=f"Existing job: {exc.existing.id}") from exc
    record_audit(db, workspace_id=context.workspace_id, action="content_intelligence.queued", actor=context.workspace.principal.user, target_type="site", target_id=context.id, summary="Queued a content intelligence run")
    db.commit()
    return {"job_id": job.id, "status": job.status}

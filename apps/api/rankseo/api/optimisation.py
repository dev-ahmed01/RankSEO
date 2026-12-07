"""Phase 4 — the Optimisation module's HTTP surface.

Every route here resolves through ``SiteDep``/``SiteEditorDep`` exactly like
the Phase 3 opportunities router, so cross-tenant isolation is inherited for
free (a recommendation belonging to another tenant's site 404s, never 403s —
see ``docs/security.md``).
"""

from __future__ import annotations

from fastapi import APIRouter, Query
from sqlalchemy import func, select

from ..audit import record_audit
from ..deps import PaginationDep, SessionDep, SiteDep, SiteEditorDep, api_error, validated_sort
from ..jobs import DuplicateJobError, enqueue
from ..models import (
    RECOMMENDATION_UNDER_REVIEW,
    MetadataCandidate,
    MetadataCandidateValidation,
    Opportunity,
    OptimisationApproval,
    OptimisationRecommendation,
    Page,
)
from ..optimisation.profile import get_or_build_profile
from ..optimisation.recommendations import (
    TransitionError,
    apply_transition,
    generate_for_opportunity,
    generate_for_page,
)
from ..optimisation.scoring import MetadataWeights
from ..schemas import (
    BulkGenerateRequest,
    BulkUpdateRecommendationRequest,
    GenerateRequest,
    MetadataCandidateOut,
    MetadataCandidateValidationOut,
    MetadataScoringSettingsOut,
    OptimisationApprovalOut,
    OptimisationRecommendationDetailOut,
    OptimisationRecommendationOut,
    OptimisationSummaryOut,
    PageMeta,
    PageProfileOut,
    Paginated,
    UpdateMetadataScoringSettingsRequest,
    UpdateRecommendationRequest,
)
from ..tasks import JOB_METADATA_GENERATION

router = APIRouter(tags=["optimisation"])

RECOMMENDATION_SORTS = {
    "quality_score": OptimisationRecommendation.quality_score,
    "created_at": OptimisationRecommendation.created_at,
    "updated_at": OptimisationRecommendation.updated_at,
    "status": OptimisationRecommendation.status,
}


def _page_url(session: SessionDep, page_id: str) -> tuple[str | None, str | None]:
    page = session.get(Page, page_id)
    if page is None:
        return None, None
    return page.url, page.url_path


def _recommendation_out(session: SessionDep, row: OptimisationRecommendation) -> OptimisationRecommendationOut:
    out = OptimisationRecommendationOut.model_validate(row)
    out.page_url, out.page_path = _page_url(session, row.page_id)
    return out


def _candidate_out(session: SessionDep, candidate: MetadataCandidate) -> MetadataCandidateOut:
    validations = session.execute(
        select(MetadataCandidateValidation).where(MetadataCandidateValidation.candidate_id == candidate.id)
    ).scalars()
    out = MetadataCandidateOut.model_validate(candidate)
    out.validations = [MetadataCandidateValidationOut.model_validate(v) for v in validations]
    return out


# ------------------------------------------------------------------ profile
@router.get("/sites/{site_id}/pages/{page_id}/profile", response_model=PageProfileOut)
def get_page_profile(page_id: str, context: SiteDep, db: SessionDep) -> PageProfileOut:
    page = db.get(Page, page_id)
    if page is None or page.site_id != context.id:
        raise api_error(404, "page_not_found", "Page not found.")
    row = get_or_build_profile(db, page=page, site=context.site)
    db.commit()
    return PageProfileOut.model_validate(row)


# --------------------------------------------------------------- generation
@router.post("/sites/{site_id}/optimisation/generate", response_model=OptimisationRecommendationOut)
def generate_recommendation(payload: GenerateRequest, context: SiteEditorDep, db: SessionDep) -> OptimisationRecommendationOut:
    if not payload.page_id and not payload.opportunity_id:
        raise api_error(422, "target_required", "Provide either page_id or opportunity_id.", field="page_id")

    weights = MetadataWeights.from_settings(
        (getattr(context.site.business_profile, "scoring_settings", None) or {}).get("metadata_scoring")
        if context.site.business_profile
        else None
    )
    if payload.opportunity_id:
        opportunity = db.execute(
            select(Opportunity).where(Opportunity.id == payload.opportunity_id, Opportunity.site_id == context.id)
        ).scalar_one_or_none()
        if opportunity is None:
            raise api_error(404, "opportunity_not_found", "Opportunity not found.")
        outcome = generate_for_opportunity(db, opportunity=opportunity, site=context.site, weights=weights)
    else:
        page = db.get(Page, payload.page_id)
        if page is None or page.site_id != context.id:
            raise api_error(404, "page_not_found", "Page not found.")
        outcome = generate_for_page(db, page=page, site=context.site, weights=weights, force_new=payload.force_new)

    if outcome.recommendation is None:
        raise api_error(409, "generation_failed", outcome.note or "Could not generate a recommendation.")
    record_audit(
        db, workspace_id=context.workspace_id, action="recommendation.generated",
        actor=context.workspace.principal.user, target_type="optimisation_recommendation",
        target_id=outcome.recommendation.id,
        summary=f"Generated {outcome.candidates_generated} candidate(s), {outcome.candidates_passed} passed validation",
    )
    db.commit()
    return _recommendation_out(db, outcome.recommendation)


@router.post("/sites/{site_id}/optimisation/bulk", status_code=202)
def bulk_generate(payload: BulkGenerateRequest, context: SiteEditorDep, db: SessionDep) -> dict[str, object]:
    try:
        job = enqueue(
            db, kind=JOB_METADATA_GENERATION, workspace_id=context.workspace_id, site_id=context.id,
            payload=payload.model_dump(), created_by_id=context.workspace.principal.user.id,
            idempotency_key=f"metadata_generation:{context.id}",
        )
    except DuplicateJobError as exc:
        raise api_error(409, "generation_already_running", "A bulk generation job for this site is already queued or running.", hint=f"Existing job: {exc.existing.id}") from exc
    record_audit(
        db, workspace_id=context.workspace_id, action="metadata.bulk_generation_queued",
        actor=context.workspace.principal.user, target_type="site", target_id=context.id,
        summary="Queued bulk metadata candidate generation", metadata={"filter": payload.model_dump()},
    )
    db.commit()
    return {"job_id": job.id, "status": job.status}


# -------------------------------------------------------------- recommendations
@router.get("/sites/{site_id}/optimisation/recommendations", response_model=Paginated[OptimisationRecommendationOut])
def list_recommendations(
    context: SiteDep, db: SessionDep, paging: PaginationDep,
    status_filter: str | None = Query(default=None, alias="status", max_length=200),
    page_id: str | None = None,
) -> Paginated[OptimisationRecommendationOut]:
    sort_field = validated_sort(paging, RECOMMENDATION_SORTS, "updated_at")
    filters = [OptimisationRecommendation.site_id == context.id, OptimisationRecommendation.workspace_id == context.workspace_id]
    if status_filter:
        statuses = [s.strip() for s in status_filter.split(",") if s.strip()]
        filters.append(OptimisationRecommendation.status.in_(statuses))
    if page_id:
        filters.append(OptimisationRecommendation.page_id == page_id)

    total = db.execute(select(func.count(OptimisationRecommendation.id)).where(*filters)).scalar_one()
    column = RECOMMENDATION_SORTS[sort_field]
    ordered = column.desc().nullslast() if paging.order == "desc" else column.asc().nullsfirst()
    rows = list(
        db.execute(
            select(OptimisationRecommendation).where(*filters).order_by(ordered, OptimisationRecommendation.id.asc())
            .limit(paging.limit).offset(paging.offset)
        ).scalars()
    )
    return Paginated[OptimisationRecommendationOut](
        items=[_recommendation_out(db, row) for row in rows],
        meta=PageMeta(total=int(total), limit=paging.limit, offset=paging.offset, has_more=paging.offset + len(rows) < int(total), sort=sort_field, order=paging.order),
    )


@router.get("/sites/{site_id}/optimisation/recommendations/{recommendation_id}", response_model=OptimisationRecommendationDetailOut)
def get_recommendation(recommendation_id: str, context: SiteDep, db: SessionDep) -> OptimisationRecommendationDetailOut:
    row = db.execute(
        select(OptimisationRecommendation).where(
            OptimisationRecommendation.id == recommendation_id, OptimisationRecommendation.site_id == context.id
        )
    ).scalar_one_or_none()
    if row is None:
        raise api_error(404, "recommendation_not_found", "Recommendation not found.")

    selected = db.get(MetadataCandidate, row.selected_candidate_id) if row.selected_candidate_id else None
    alternatives = (
        list(db.execute(select(MetadataCandidate).where(MetadataCandidate.id.in_(row.alternative_candidate_ids))).scalars())
        if row.alternative_candidate_ids
        else []
    )
    approvals = list(
        db.execute(
            select(OptimisationApproval).where(OptimisationApproval.recommendation_id == row.id)
            .order_by(OptimisationApproval.created_at.asc())
        ).scalars()
    )
    page = db.get(Page, row.page_id)
    profile_out = None
    if page is not None:
        profile_row = get_or_build_profile(db, page=page, site=context.site)
        db.commit()
        profile_out = PageProfileOut.model_validate(profile_row)

    return OptimisationRecommendationDetailOut(
        recommendation=_recommendation_out(db, row),
        selected_candidate=_candidate_out(db, selected) if selected else None,
        alternative_candidates=[_candidate_out(db, c) for c in alternatives],
        approvals=[OptimisationApprovalOut.model_validate(a) for a in approvals],
        profile=profile_out,
    )


@router.patch("/sites/{site_id}/optimisation/recommendations/{recommendation_id}", response_model=OptimisationRecommendationOut)
def update_recommendation(
    recommendation_id: str, payload: UpdateRecommendationRequest, context: SiteEditorDep, db: SessionDep
) -> OptimisationRecommendationOut:
    row = db.execute(
        select(OptimisationRecommendation).where(
            OptimisationRecommendation.id == recommendation_id, OptimisationRecommendation.site_id == context.id
        )
    ).scalar_one_or_none()
    if row is None:
        raise api_error(404, "recommendation_not_found", "Recommendation not found.")
    if payload.selected_candidate_id and payload.selected_candidate_id != row.selected_candidate_id:
        candidate = db.get(MetadataCandidate, payload.selected_candidate_id)
        if candidate is None or candidate.page_id != row.page_id:
            raise api_error(422, "invalid_candidate", "That candidate does not belong to this recommendation's page.", field="selected_candidate_id")
        if candidate.hard_failures:
            raise api_error(422, "candidate_failed_validation", "That candidate failed hard validation and cannot be selected.", field="selected_candidate_id")
        previous = row.selected_candidate_id
        if previous and previous not in row.alternative_candidate_ids:
            row.alternative_candidate_ids = [*row.alternative_candidate_ids, previous]
        row.selected_candidate_id = candidate.id
        row.alternative_candidate_ids = [c for c in row.alternative_candidate_ids if c != candidate.id]
        row.quality_score = candidate.score
    if payload.scheduled_for:
        row.scheduled_for = payload.scheduled_for
    try:
        apply_transition(db, row, payload.status, actor=context.workspace.principal.user, note=payload.note)
    except TransitionError as exc:
        raise api_error(409, "invalid_transition", str(exc), field="status") from exc
    db.commit()
    return _recommendation_out(db, row)


@router.post("/sites/{site_id}/optimisation/recommendations/bulk")
def bulk_update_recommendations(payload: BulkUpdateRecommendationRequest, context: SiteEditorDep, db: SessionDep) -> dict[str, object]:
    rows = list(
        db.execute(
            select(OptimisationRecommendation).where(
                OptimisationRecommendation.site_id == context.id, OptimisationRecommendation.id.in_(payload.ids[:500])
            )
        ).scalars()
    )
    found = {r.id for r in rows}
    updated: list[str] = []
    skipped: list[dict[str, str]] = []
    for row in rows:
        try:
            apply_transition(db, row, payload.status, actor=context.workspace.principal.user, note=payload.note)
            updated.append(row.id)
        except TransitionError as exc:
            skipped.append({"id": row.id, "reason": str(exc)})
    for missing in [i for i in payload.ids if i not in found]:
        skipped.append({"id": missing, "reason": "not found in this site"})
    db.commit()
    return {"updated": updated, "updated_count": len(updated), "skipped": skipped}


# --------------------------------------------------------------------- misc
@router.get("/sites/{site_id}/optimisation/summary", response_model=OptimisationSummaryOut)
def optimisation_summary(context: SiteDep, db: SessionDep) -> OptimisationSummaryOut:
    rows = db.execute(
        select(OptimisationRecommendation.status, func.count(OptimisationRecommendation.id))
        .where(OptimisationRecommendation.site_id == context.id)
        .group_by(OptimisationRecommendation.status)
    ).all()
    by_status = {status: int(count) for status, count in rows}
    avg_score = db.execute(
        select(func.avg(OptimisationRecommendation.quality_score)).where(
            OptimisationRecommendation.site_id == context.id, OptimisationRecommendation.quality_score.isnot(None)
        )
    ).scalar_one_or_none()
    needs_review = by_status.get(RECOMMENDATION_UNDER_REVIEW, 0)
    return OptimisationSummaryOut(
        by_status=by_status, needs_review=needs_review,
        average_quality_score=round(float(avg_score), 2) if avg_score is not None else None,
    )


@router.get("/sites/{site_id}/optimisation/scoring-settings", response_model=MetadataScoringSettingsOut)
def get_metadata_scoring_settings(context: SiteDep) -> MetadataScoringSettingsOut:
    weights = MetadataWeights.from_settings(
        (getattr(context.site.business_profile, "scoring_settings", None) or {}).get("metadata_scoring")
        if context.site.business_profile
        else None
    )
    return MetadataScoringSettingsOut(
        rule_version=weights.version, weights=weights.as_mapping(), documentation="docs/METADATA_ENGINE.md",
        notes=[
            "Weights must sum to 1.0. Hard validation failures are enforced outside the score and "
            "are never overridden by it.",
            "A component with no data is dropped and the remaining weights renormalised.",
        ],
    )


@router.put("/sites/{site_id}/optimisation/scoring-settings", response_model=MetadataScoringSettingsOut)
def update_metadata_scoring_settings(
    payload: UpdateMetadataScoringSettingsRequest, context: SiteEditorDep, db: SessionDep
) -> MetadataScoringSettingsOut:
    profile = context.site.business_profile
    if profile is None:
        raise api_error(409, "business_profile_required", "Create the business profile before changing scoring settings.")
    if payload.weights is not None:
        try:
            candidate = MetadataWeights.from_settings({"weights": payload.weights})
        except (ValueError, TypeError) as exc:
            raise api_error(422, "invalid_weights", str(exc), field="weights") from exc
        settings_blob = dict(profile.scoring_settings or {})
        settings_blob["metadata_scoring"] = {"weights": candidate.as_mapping()}
        previous = dict(profile.scoring_settings or {})
        profile.scoring_settings = settings_blob
        record_audit(
            db, workspace_id=context.workspace_id, action="metadata_scoring_settings.updated",
            actor=context.workspace.principal.user, target_type="business_profile", target_id=profile.id,
            summary="Updated metadata scoring weights", previous_value=previous, new_value=settings_blob,
        )
        db.commit()
    return get_metadata_scoring_settings(context)

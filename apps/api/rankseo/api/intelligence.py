"""Keyword clusters, opportunities and opportunity runs."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Query, status
from sqlalchemy import func, or_, select

from ..audit import record_audit
from ..db import utcnow
from ..deps import (
    PaginationDep,
    SessionDep,
    SiteDep,
    SiteEditorDep,
    api_error,
    validated_sort,
)
from ..intelligence.opportunities import DEFAULTS, thresholds_for
from ..intelligence.scoring import ScoreWeights
from ..jobs import DuplicateJobError, enqueue
from ..metrics import GRAIN_PAGE_QUERY_DAILY, safe_ctr, weighted_position
from ..models import (
    OPP_ACCEPTED,
    OPP_DISMISSED,
    OPP_STATES,
    ClusterMember,
    ExcludedQueryLog,
    Opportunity,
    OpportunityEvidence,
    OpportunityRun,
    Page,
    QueryCluster,
    SearchPageQueryDaily,
)
from ..schemas import (
    BulkUpdateOpportunityRequest,
    ClusterDetailOut,
    ClusterMemberOut,
    ClusterOut,
    DataProvenance,
    ExcludedQueryOut,
    OpportunityDetailOut,
    OpportunityEvidenceOut,
    OpportunityOut,
    OpportunityRunOut,
    PageMeta,
    PageOut,
    Paginated,
    UpdateOpportunityRequest,
)
from ..tasks import JOB_OPPORTUNITY_RUN

log = logging.getLogger(__name__)
router = APIRouter(tags=["intelligence"])

CLUSTER_SORTS = {
    "impressions": QueryCluster.impressions,
    "clicks": QueryCluster.clicks,
    "ctr": QueryCluster.ctr,
    "avg_position": QueryCluster.avg_position,
    "label": QueryCluster.label,
    "query_count": QueryCluster.query_count,
}

OPPORTUNITY_SORTS = {
    "score": Opportunity.score,
    "impressions": Opportunity.impressions,
    "clicks": Opportunity.clicks,
    "ctr": Opportunity.ctr,
    "avg_position": Opportunity.avg_position,
    "incremental_clicks_estimate": Opportunity.incremental_clicks_estimate,
    "updated_at": Opportunity.updated_at,
    "title": Opportunity.title,
}

# Allowed status transitions, enforced server-side.
TRANSITIONS: dict[str, set[str]] = {
    "new": {"reviewing", "accepted", "dismissed", "deferred"},
    "reviewing": {"accepted", "dismissed", "deferred", "new"},
    "deferred": {"reviewing", "accepted", "dismissed", "new"},
    "accepted": {"reviewing", "dismissed", "deferred"},
    "dismissed": {"reviewing", "new"},
}


def _provenance(context: SiteDep, source: str, rows: int | None = None) -> DataProvenance:
    return DataProvenance(
        source=source,
        is_demo_data=context.workspace.is_demo or source == "fixture",
        grain=GRAIN_PAGE_QUERY_DAILY,
        rows=rows,
        caveats=[
            "Impressions are this site's observed Search Console impressions, not total Google "
            "search volume.",
            "Scores are deterministic from stored evidence under the stated rule version; they are "
            "not predictions of ranking outcomes.",
        ],
    )


# ------------------------------------------------------------------ clusters
@router.get("/sites/{site_id}/clusters", response_model=Paginated[ClusterOut])
def list_clusters(
    context: SiteDep,
    db: SessionDep,
    paging: PaginationDep,
    search: str | None = Query(default=None, max_length=200),
    intent: str | None = Query(default=None, max_length=20),
    branded: bool | None = None,
    include_excluded: bool = False,
    geo: str | None = Query(default=None, max_length=80),
) -> Paginated[ClusterOut]:
    sort_field = validated_sort(paging, CLUSTER_SORTS, "impressions")
    filters = [QueryCluster.site_id == context.id, QueryCluster.workspace_id == context.workspace_id]
    if not include_excluded:
        filters.append(QueryCluster.is_excluded.is_(False))
    if intent:
        filters.append(QueryCluster.intent == intent)
    if branded is not None:
        filters.append(QueryCluster.is_branded.is_(branded))
    if search:
        filters.append(func.lower(QueryCluster.label).like(f"%{search.strip().lower()}%"))

    total = db.execute(select(func.count(QueryCluster.id)).where(*filters)).scalar_one()
    rows = list(
        db.execute(paging.apply(select(QueryCluster).where(*filters), CLUSTER_SORTS, sort_field)).scalars()
    )
    if geo:
        needle = geo.strip().lower()
        rows = [row for row in rows if any(needle in term for term in (row.geo_terms or []))]
    return Paginated[ClusterOut](
        items=[ClusterOut.model_validate(row) for row in rows],
        meta=PageMeta(
            total=int(total),
            limit=paging.limit,
            offset=paging.offset,
            has_more=paging.offset + len(rows) < int(total),
            sort=sort_field,
            order=paging.order,
        ),
    )


@router.get("/sites/{site_id}/clusters/{cluster_id}", response_model=ClusterDetailOut)
def get_cluster(cluster_id: str, context: SiteDep, db: SessionDep) -> ClusterDetailOut:
    cluster = db.execute(
        select(QueryCluster).where(
            QueryCluster.id == cluster_id,
            QueryCluster.site_id == context.id,
            QueryCluster.workspace_id == context.workspace_id,
        )
    ).scalar_one_or_none()
    if cluster is None:
        raise api_error(404, "cluster_not_found", "Cluster not found.")
    members = list(
        db.execute(
            select(ClusterMember)
            .where(
                ClusterMember.cluster_id == cluster.id,
                ClusterMember.workspace_id == context.workspace_id,
            )
            .order_by(ClusterMember.impressions.desc())
            .limit(500)
        ).scalars()
    )
    hashes = [member.query_hash for member in members]
    pages: list[dict[str, object]] = []
    if hashes and cluster.window_start and cluster.window_end:
        rows = db.execute(
            select(
                SearchPageQueryDaily.page_url,
                func.sum(SearchPageQueryDaily.clicks),
                func.sum(SearchPageQueryDaily.impressions),
                func.sum(SearchPageQueryDaily.sum_top_position),
            )
            .where(
                SearchPageQueryDaily.site_id == context.id,
                SearchPageQueryDaily.workspace_id == context.workspace_id,
                SearchPageQueryDaily.query_hash.in_(hashes[:500]),
                SearchPageQueryDaily.date >= cluster.window_start,
                SearchPageQueryDaily.date <= cluster.window_end,
            )
            .group_by(SearchPageQueryDaily.page_url)
            .order_by(func.sum(SearchPageQueryDaily.impressions).desc())
            .limit(25)
        ).all()
        pages = [
            {
                "page_url": url,
                "clicks": int(clicks or 0),
                "impressions": int(impressions or 0),
                "ctr": safe_ctr(clicks, impressions),
                "avg_position": weighted_position(sum_pos, impressions),
            }
            for url, clicks, impressions, sum_pos in rows
        ]
    return ClusterDetailOut(
        cluster=ClusterOut.model_validate(cluster),
        members=[ClusterMemberOut.model_validate(m) for m in members],
        pages=pages,
        provenance=_provenance(context, cluster.data_source, len(members)),
    )


@router.get("/sites/{site_id}/excluded-queries", response_model=Paginated[ExcludedQueryOut])
def list_excluded_queries(
    context: SiteDep, db: SessionDep, paging: PaginationDep
) -> Paginated[ExcludedQueryOut]:
    """Queries blocked by verified business exclusions, with the matched term."""
    filters = [
        ExcludedQueryLog.site_id == context.id,
        ExcludedQueryLog.workspace_id == context.workspace_id,
    ]
    total = db.execute(select(func.count(ExcludedQueryLog.id)).where(*filters)).scalar_one()
    rows = list(
        db.execute(
            select(ExcludedQueryLog)
            .where(*filters)
            .order_by(ExcludedQueryLog.impressions.desc())
            .limit(paging.limit)
            .offset(paging.offset)
        ).scalars()
    )
    return Paginated[ExcludedQueryOut](
        items=[ExcludedQueryOut.model_validate(row) for row in rows],
        meta=PageMeta(
            total=int(total),
            limit=paging.limit,
            offset=paging.offset,
            has_more=paging.offset + len(rows) < int(total),
            sort="impressions",
            order="desc",
        ),
    )


# ------------------------------------------------------------- opportunities
@router.get("/sites/{site_id}/opportunities", response_model=Paginated[OpportunityOut])
def list_opportunities(
    context: SiteDep,
    db: SessionDep,
    paging: PaginationDep,
    search: str | None = Query(default=None, max_length=200),
    status_filter: str | None = Query(default=None, alias="status", max_length=20),
    type_filter: str | None = Query(default=None, alias="type", max_length=40),
    kind: str | None = Query(default=None, pattern="^(opportunity|diagnosis)$"),
    min_score: float | None = Query(default=None, ge=0, le=100),
    requires_review: bool | None = None,
    page_id: str | None = None,
    cluster_id: str | None = None,
) -> Paginated[OpportunityOut]:
    sort_field = validated_sort(paging, OPPORTUNITY_SORTS, "score")
    filters = [Opportunity.site_id == context.id, Opportunity.workspace_id == context.workspace_id]
    if status_filter:
        statuses = [s.strip() for s in status_filter.split(",") if s.strip()]
        unknown = [s for s in statuses if s not in OPP_STATES]
        if unknown:
            raise api_error(
                422, "invalid_status", f"Unknown status: {', '.join(unknown)}.", field="status"
            )
        filters.append(Opportunity.status.in_(statuses))
    if type_filter:
        filters.append(Opportunity.type.in_([t.strip() for t in type_filter.split(",") if t.strip()]))
    if kind:
        filters.append(Opportunity.kind == kind)
    if min_score is not None:
        filters.append(Opportunity.score >= min_score)
    if requires_review is not None:
        filters.append(Opportunity.requires_review.is_(requires_review))
    if page_id:
        filters.append(Opportunity.page_id == page_id)
    if cluster_id:
        filters.append(Opportunity.cluster_id == cluster_id)
    if search:
        needle = f"%{search.strip().lower()}%"
        filters.append(
            or_(
                func.lower(Opportunity.title).like(needle),
                func.lower(func.coalesce(Opportunity.cluster_label, "")).like(needle),
                func.lower(func.coalesce(Opportunity.page_url, "")).like(needle),
            )
        )

    total = db.execute(select(func.count(Opportunity.id)).where(*filters)).scalar_one()
    column = OPPORTUNITY_SORTS[sort_field]
    ordered = column.desc().nullslast() if paging.order == "desc" else column.asc().nullsfirst()
    rows = list(
        db.execute(
            select(Opportunity)
            .where(*filters)
            .order_by(ordered, Opportunity.id.asc())
            .limit(paging.limit)
            .offset(paging.offset)
        ).scalars()
    )
    return Paginated[OpportunityOut](
        items=[OpportunityOut.model_validate(row) for row in rows],
        meta=PageMeta(
            total=int(total),
            limit=paging.limit,
            offset=paging.offset,
            has_more=paging.offset + len(rows) < int(total),
            sort=sort_field,
            order=paging.order,
        ),
    )


@router.get("/sites/{site_id}/opportunities/{opportunity_id}", response_model=OpportunityDetailOut)
def get_opportunity(opportunity_id: str, context: SiteDep, db: SessionDep) -> OpportunityDetailOut:
    opportunity = db.execute(
        select(Opportunity).where(
            Opportunity.id == opportunity_id,
            Opportunity.site_id == context.id,
            Opportunity.workspace_id == context.workspace_id,
        )
    ).scalar_one_or_none()
    if opportunity is None:
        raise api_error(404, "opportunity_not_found", "Opportunity not found.")
    evidence = list(
        db.execute(
            select(OpportunityEvidence)
            .where(
                OpportunityEvidence.opportunity_id == opportunity.id,
                OpportunityEvidence.workspace_id == context.workspace_id,
            )
            .order_by(OpportunityEvidence.created_at.desc())
            .limit(50)
        ).scalars()
    )
    page = db.get(Page, opportunity.page_id) if opportunity.page_id else None
    cluster = db.get(QueryCluster, opportunity.cluster_id) if opportunity.cluster_id else None
    return OpportunityDetailOut(
        opportunity=OpportunityOut.model_validate(opportunity),
        evidence=[OpportunityEvidenceOut.model_validate(row) for row in evidence],
        score_components=opportunity.score_components or {},
        coverage=opportunity.coverage or {},
        page=PageOut.model_validate(page) if page else None,
        cluster=ClusterOut.model_validate(cluster) if cluster else None,
        provenance=_provenance(context, opportunity.data_source, len(evidence)),
    )


def _apply_transition(
    db: SessionDep, context, opportunity: Opportunity, new_status: str, note: str | None, owner_user_id: str | None
) -> None:
    previous = opportunity.status
    if new_status != previous:
        allowed = TRANSITIONS.get(previous, set())
        if new_status not in allowed:
            raise api_error(
                409,
                "invalid_transition",
                f"Cannot move an opportunity from '{previous}' to '{new_status}'. "
                f"Allowed: {', '.join(sorted(allowed)) or 'none'}.",
                field="status",
            )
    opportunity.status = new_status
    opportunity.status_note = (note or "").strip()[:2000] or opportunity.status_note
    opportunity.status_changed_at = utcnow()
    opportunity.status_changed_by_id = context.workspace.principal.user.id
    if owner_user_id is not None:
        opportunity.owner_user_id = owner_user_id or None
    if new_status == OPP_DISMISSED:
        opportunity.dismissed_score = opportunity.score
    record_audit(
        db,
        workspace_id=context.workspace_id,
        action=f"opportunity.{new_status}",
        actor=context.workspace.principal.user,
        target_type="opportunity",
        target_id=opportunity.id,
        summary=f"{opportunity.title} -> {new_status}",
        previous_value={"status": previous},
        new_value={"status": new_status, "note": (note or "")[:500]},
    )


@router.patch("/sites/{site_id}/opportunities/{opportunity_id}", response_model=OpportunityOut)
def update_opportunity(
    opportunity_id: str,
    payload: UpdateOpportunityRequest,
    context: SiteEditorDep,
    db: SessionDep,
) -> OpportunityOut:
    opportunity = db.execute(
        select(Opportunity).where(
            Opportunity.id == opportunity_id,
            Opportunity.site_id == context.id,
            Opportunity.workspace_id == context.workspace_id,
        )
    ).scalar_one_or_none()
    if opportunity is None:
        raise api_error(404, "opportunity_not_found", "Opportunity not found.")
    if payload.status == OPP_ACCEPTED:
        # Accepting records intent for a later batch; nothing is published here.
        context.workspace.require("editor")
    _apply_transition(db, context, opportunity, payload.status, payload.note, payload.owner_user_id)
    db.commit()
    return OpportunityOut.model_validate(opportunity)


@router.post("/sites/{site_id}/opportunities/bulk", response_model=dict)
def bulk_update_opportunities(
    payload: BulkUpdateOpportunityRequest, context: SiteEditorDep, db: SessionDep
) -> dict[str, object]:
    rows = list(
        db.execute(
            select(Opportunity).where(
                Opportunity.site_id == context.id,
                Opportunity.workspace_id == context.workspace_id,
                Opportunity.id.in_(payload.ids[:500]),
            )
        ).scalars()
    )
    found = {row.id for row in rows}
    updated: list[str] = []
    skipped: list[dict[str, str]] = []
    for row in rows:
        allowed = TRANSITIONS.get(row.status, set())
        if payload.status != row.status and payload.status not in allowed:
            skipped.append({"id": row.id, "reason": f"cannot move from {row.status}"})
            continue
        _apply_transition(db, context, row, payload.status, payload.note, None)
        updated.append(row.id)
    for missing in [i for i in payload.ids if i not in found]:
        skipped.append({"id": missing, "reason": "not found in this site"})
    db.commit()
    return {"updated": updated, "updated_count": len(updated), "skipped": skipped}


# ----------------------------------------------------------------- runs
@router.get("/sites/{site_id}/opportunity-runs", response_model=list[OpportunityRunOut])
def list_runs(context: SiteDep, db: SessionDep, limit: int = Query(default=20, ge=1, le=100)) -> list[OpportunityRunOut]:
    rows = db.execute(
        select(OpportunityRun)
        .where(
            OpportunityRun.site_id == context.id, OpportunityRun.workspace_id == context.workspace_id
        )
        .order_by(OpportunityRun.started_at.desc())
        .limit(limit)
    ).scalars()
    return [OpportunityRunOut.model_validate(row) for row in rows]


@router.post("/sites/{site_id}/opportunity-runs", status_code=status.HTTP_202_ACCEPTED)
def start_run(
    context: SiteEditorDep, db: SessionDep, window_days: int = Query(default=28, ge=7, le=180)
) -> dict[str, object]:
    try:
        job = enqueue(
            db,
            kind=JOB_OPPORTUNITY_RUN,
            workspace_id=context.workspace_id,
            site_id=context.id,
            payload={"trigger": "manual", "window_days": window_days},
            idempotency_key=f"opportunity_run:{context.id}",
            created_by_id=context.workspace.principal.user.id,
        )
    except DuplicateJobError as exc:
        raise api_error(
            409,
            "run_already_queued",
            "An opportunity run for this site is already queued or running.",
            hint=f"Existing job: {exc.existing.id}",
        ) from exc
    record_audit(
        db,
        workspace_id=context.workspace_id,
        action="opportunities.run_queued",
        actor=context.workspace.principal.user,
        target_type="site",
        target_id=context.id,
        summary=f"Queued opportunity detection over a {window_days}-day window",
    )
    db.commit()
    return {"job_id": job.id, "status": job.status}


@router.get("/sites/{site_id}/scoring-settings")
def get_scoring_settings(context: SiteDep, db: SessionDep) -> dict[str, object]:
    profile = context.site.business_profile
    weights = ScoreWeights.from_settings(getattr(profile, "scoring_settings", None) or {})
    return {
        "rule_version": weights.version,
        "weights": weights.as_mapping(),
        "thresholds": thresholds_for(context.site),
        "threshold_defaults": DEFAULTS,
        "documentation": "docs/scoring.md",
        "notes": [
            "Weights must sum to 1.0. Hard business exclusions are applied outside the score.",
            "A component with no data is dropped and the remaining weights are renormalised; "
            "missing signals are never scored as zero.",
        ],
    }


@router.put("/sites/{site_id}/scoring-settings")
def update_scoring_settings(
    payload: dict, context: SiteEditorDep, db: SessionDep
) -> dict[str, object]:
    profile = context.site.business_profile
    if profile is None:
        raise api_error(
            409, "business_profile_required", "Create the business profile before changing scoring settings."
        )
    weights_payload = payload.get("weights")
    thresholds_payload = payload.get("thresholds")
    settings_blob = dict(profile.scoring_settings or {})
    if weights_payload is not None:
        if not isinstance(weights_payload, dict):
            raise api_error(422, "invalid_weights", "weights must be an object.", field="weights")
        try:
            candidate = ScoreWeights.from_settings({"weights": weights_payload})
        except (ValueError, TypeError) as exc:
            raise api_error(422, "invalid_weights", str(exc), field="weights") from exc
        settings_blob["weights"] = candidate.as_mapping()
    if thresholds_payload is not None:
        if not isinstance(thresholds_payload, dict):
            raise api_error(422, "invalid_thresholds", "thresholds must be an object.", field="thresholds")
        unknown = [key for key in thresholds_payload if key not in DEFAULTS]
        if unknown:
            raise api_error(
                422,
                "unknown_threshold",
                f"Unknown threshold(s): {', '.join(unknown)}.",
                field="thresholds",
            )
        settings_blob["thresholds"] = {
            key: value for key, value in thresholds_payload.items() if isinstance(value, (int, float))
        }
    previous = dict(profile.scoring_settings or {})
    profile.scoring_settings = settings_blob
    record_audit(
        db,
        workspace_id=context.workspace_id,
        action="scoring_settings.updated",
        actor=context.workspace.principal.user,
        target_type="business_profile",
        target_id=profile.id,
        summary="Updated scoring weights or thresholds",
        previous_value=previous,
        new_value=settings_blob,
    )
    db.commit()
    return get_scoring_settings(context, db)


@router.get("/sites/{site_id}/opportunity-summary")
def opportunity_summary(context: SiteDep, db: SessionDep) -> dict[str, object]:
    rows = db.execute(
        select(Opportunity.status, Opportunity.kind, func.count(Opportunity.id))
        .where(Opportunity.site_id == context.id, Opportunity.workspace_id == context.workspace_id)
        .group_by(Opportunity.status, Opportunity.kind)
    ).all()
    by_status: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    for status_value, kind_value, count in rows:
        by_status[status_value] = by_status.get(status_value, 0) + int(count)
        by_kind[kind_value] = by_kind.get(kind_value, 0) + int(count)
    type_rows = db.execute(
        select(Opportunity.type, func.count(Opportunity.id))
        .where(Opportunity.site_id == context.id, Opportunity.workspace_id == context.workspace_id)
        .group_by(Opportunity.type)
        .order_by(func.count(Opportunity.id).desc())
    ).all()
    estimate = db.execute(
        select(func.coalesce(func.sum(Opportunity.incremental_clicks_estimate), 0.0)).where(
            Opportunity.site_id == context.id,
            Opportunity.workspace_id == context.workspace_id,
            Opportunity.status.in_(("new", "reviewing", "accepted")),
            Opportunity.kind == "opportunity",
        )
    ).scalar_one()
    latest_run = db.execute(
        select(OpportunityRun)
        .where(OpportunityRun.site_id == context.id, OpportunityRun.workspace_id == context.workspace_id)
        .order_by(OpportunityRun.started_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    excluded = db.execute(
        select(func.count(ExcludedQueryLog.id)).where(
            ExcludedQueryLog.site_id == context.id,
            ExcludedQueryLog.workspace_id == context.workspace_id,
        )
    ).scalar_one()
    return {
        "by_status": by_status,
        "by_kind": by_kind,
        "by_type": {row[0]: int(row[1]) for row in type_rows},
        "excluded_queries": int(excluded or 0),
        "incremental_clicks_estimate_total": round(float(estimate or 0.0), 1),
        "incremental_clicks_caveat": (
            "A conservative headroom estimate (impressions x max(0, baseline CTR - actual CTR)), "
            "not a forecast or a guarantee."
        ),
        "latest_run": OpportunityRunOut.model_validate(latest_run).model_dump() if latest_run else None,
    }

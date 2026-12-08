"""Overview dashboard payload.

Every number here states its grain, source and period, and every comparison uses
two complete equal-length windows. A metric with no usable denominator is
``None``, which the UI renders as "no data" rather than zero.
"""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import Integer, cast, func, select
from sqlalchemy.orm import Session

from ..gsc.client import final_data_through
from ..metrics import (
    GRAIN_PAGE_DAILY,
    GRAIN_PAGE_QUERY_DAILY,
    GRAIN_SITE_DAILY,
    MetricTotals,
    build_comparison_windows,
    pct_change,
    pp_change,
    safe_ctr,
    weighted_position,
)
from ..models import (
    DATA_SOURCE_FIXTURE,
    DATA_SOURCE_GSC_API,
    DATA_SOURCE_GSC_CSV,
    CrawlRun,
    ExcludedQueryLog,
    Opportunity,
    Page,
    SearchPageDaily,
    SearchPageQueryDaily,
    SearchSiteDaily,
)
from ..schemas import (
    DataProvenance,
    MetricBlock,
    MetricComparison,
    OverviewCard,
    OverviewOut,
    SiteOut,
    TimeseriesPoint,
)

GRAIN_MODELS = {
    GRAIN_SITE_DAILY: SearchSiteDaily,
    GRAIN_PAGE_DAILY: SearchPageDaily,
    GRAIN_PAGE_QUERY_DAILY: SearchPageQueryDaily,
}


def _pick_source_and_grain(db: Session, site_id: str, workspace_id: str) -> tuple[str, str]:
    """Prefer the coarsest grain with data, and the source holding the most of it."""
    best: tuple[int, str, str] | None = None
    for grain, model in GRAIN_MODELS.items():
        rows = db.execute(
            select(model.source, func.coalesce(func.sum(model.impressions), 0))
            .where(model.site_id == site_id, model.workspace_id == workspace_id)
            .group_by(model.source)
        ).all()
        for source, impressions in rows:
            score = int(impressions or 0)
            rank = {GRAIN_SITE_DAILY: 3, GRAIN_PAGE_DAILY: 2, GRAIN_PAGE_QUERY_DAILY: 1}[grain]
            candidate = (score * 10 + rank, source, grain)
            if best is None or candidate[0] > best[0]:
                best = candidate
    if best is None:
        return DATA_SOURCE_FIXTURE, GRAIN_SITE_DAILY
    return best[1], best[2]


def _totals(
    db: Session, site_id: str, workspace_id: str, source: str, grain: str, start: date, end: date
) -> MetricTotals:
    model = GRAIN_MODELS[grain]
    row = db.execute(
        select(
            func.coalesce(func.sum(model.clicks), 0),
            func.coalesce(func.sum(model.impressions), 0),
            func.coalesce(func.sum(model.sum_top_position), 0.0),
            func.count(func.distinct(model.date)),
            func.count(model.id),
        ).where(
            model.site_id == site_id,
            model.workspace_id == workspace_id,
            model.source == source,
            model.date >= start,
            model.date <= end,
        )
    ).first()
    totals = MetricTotals(grain=grain)
    if row:
        totals.clicks = int(row[0] or 0)
        totals.impressions = int(row[1] or 0)
        totals.sum_top_position = float(row[2] or 0.0)
        totals.row_count = int(row[4] or 0)
        # Only the count of distinct dates matters for "days covered".
        totals.dates = {start + timedelta(days=offset) for offset in range(int(row[3] or 0))}
    return totals


def _block(totals: MetricTotals) -> MetricBlock:
    return MetricBlock(
        clicks=totals.clicks,
        impressions=totals.impressions,
        ctr=totals.ctr,
        avg_position=totals.avg_position,
        days_covered=totals.days_covered,
    )


def overview_payload(db: Session, context, *, window_days: int = 28) -> OverviewOut:
    site = context.site
    source, grain = _pick_source_and_grain(db, site.id, site.workspace_id)
    model = GRAIN_MODELS[grain]
    latest = db.execute(
        select(func.max(model.date)).where(
            model.site_id == site.id, model.workspace_id == site.workspace_id, model.source == source
        )
    ).scalar_one_or_none()
    final_through = min(final_data_through(), latest) if latest else final_data_through()
    windows = build_comparison_windows(final_through=final_through, days=window_days)

    current = _totals(
        db, site.id, site.workspace_id, source, grain, windows.current_start, windows.current_end
    )
    prior = _totals(
        db, site.id, site.workspace_id, source, grain, windows.prior_start, windows.prior_end
    )
    has_data = current.impressions > 0 or current.clicks > 0

    comparison = MetricComparison(
        current=_block(current),
        prior=_block(prior) if prior.row_count else None,
        clicks_change=pct_change(current.clicks, prior.clicks),
        impressions_change=pct_change(current.impressions, prior.impressions),
        ctr_change_pp=pp_change(current.ctr, prior.ctr),
        position_change=(
            current.avg_position - prior.avg_position
            if current.avg_position is not None and prior.avg_position is not None
            else None
        ),
    )

    timeseries = [
        TimeseriesPoint(
            date=row[0],
            clicks=int(row[1] or 0),
            impressions=int(row[2] or 0),
            ctr=safe_ctr(row[1], row[2]),
            avg_position=weighted_position(row[3], row[2]),
            is_final=bool(row[4]),
        )
        for row in db.execute(
            select(
                model.date,
                func.sum(model.clicks),
                func.sum(model.impressions),
                func.sum(model.sum_top_position),
                # PostgreSQL has no min(boolean) aggregate (confirmed by
                # actually running this query against real Postgres -
                # works fine on SQLite, where booleans are just
                # integers). Casting first works on both dialects;
                # rankseo/api/search.py already carries the same fix for
                # an equivalent query, which is how this one was found.
                func.min(cast(model.is_final, Integer)),
            )
            .where(
                model.site_id == site.id,
                model.workspace_id == site.workspace_id,
                model.source == source,
                model.date >= windows.prior_start,
                model.date <= windows.current_end,
            )
            .group_by(model.date)
            .order_by(model.date.asc())
        ).all()
    ]

    top_pages = _top_pages(db, site, source, windows)
    top_queries = _top_queries(db, site, source, windows)

    cards: list[OverviewCard] = [
        OverviewCard(
            key="clicks",
            label="Organic clicks",
            value=current.clicks if has_data else None,
            change=comparison.clicks_change,
            change_unit="relative",
            note=f"{windows.days} complete days vs the previous {windows.days}",
        ),
        OverviewCard(
            key="impressions",
            label="Impressions",
            value=current.impressions if has_data else None,
            change=comparison.impressions_change,
            change_unit="relative",
            note="Observed site impressions, not total Google search volume",
        ),
        OverviewCard(
            key="ctr",
            label="CTR",
            value=current.ctr,
            unit="ratio",
            change=comparison.ctr_change_pp,
            change_unit="percentage_points",
            note="sum(clicks) / sum(impressions)",
        ),
        OverviewCard(
            key="avg_position",
            label="Average position",
            value=current.avg_position,
            change=comparison.position_change,
            change_unit="absolute",
            note="Impression-weighted within one grain; lower is better",
        ),
    ]

    opportunity_rows = db.execute(
        select(Opportunity.status, Opportunity.kind, func.count(Opportunity.id))
        .where(Opportunity.site_id == site.id, Opportunity.workspace_id == site.workspace_id)
        .group_by(Opportunity.status, Opportunity.kind)
    ).all()
    by_status: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    for status_value, kind_value, count in opportunity_rows:
        by_status[status_value] = by_status.get(status_value, 0) + int(count)
        by_kind[kind_value] = by_kind.get(kind_value, 0) + int(count)
    top_opportunities = [
        {
            "id": row.id,
            "title": row.title,
            "type": row.type,
            "score": row.score_display,
            "confidence": row.confidence,
            "page_url": row.page_url,
            "cluster_label": row.cluster_label,
            "impressions": row.impressions,
            "ctr": row.ctr,
        }
        for row in db.execute(
            select(Opportunity)
            .where(
                Opportunity.site_id == site.id,
                Opportunity.workspace_id == site.workspace_id,
                Opportunity.kind == "opportunity",
                Opportunity.status.in_(("new", "reviewing")),
                Opportunity.score.isnot(None),
            )
            .order_by(Opportunity.score.desc())
            .limit(5)
        ).scalars()
    ]
    excluded = db.execute(
        select(func.count(ExcludedQueryLog.id)).where(
            ExcludedQueryLog.site_id == site.id, ExcludedQueryLog.workspace_id == site.workspace_id
        )
    ).scalar_one()

    pages_active = db.execute(
        select(func.count(Page.id)).where(
            Page.site_id == site.id, Page.workspace_id == site.workspace_id, Page.is_active.is_(True)
        )
    ).scalar_one()
    last_crawl = db.execute(
        select(CrawlRun)
        .where(CrawlRun.site_id == site.id, CrawlRun.workspace_id == site.workspace_id)
        .order_by(CrawlRun.started_at.desc())
        .limit(1)
    ).scalar_one_or_none()

    site_out = SiteOut.model_validate(site)
    site_out.page_count = int(pages_active or 0)
    site_out.last_crawl_at = last_crawl.finished_at if last_crawl else None
    site_out.has_search_data = has_data

    caveats = [
        "Impressions are this site's observed Search Console impressions, not total Google search volume.",
        f"Days after {windows.final_through.isoformat()} are excluded because Search Console still "
        "backfills them; they are not zero.",
    ]
    if grain == GRAIN_PAGE_QUERY_DAILY:
        caveats.append(
            "Totals are derived from the page+query grain, which omits queries Google anonymises, "
            "so they can read lower than site totals."
        )
    if source == DATA_SOURCE_FIXTURE:
        caveats.append("Synthetic demonstration data, clearly separated from live analytics.")
    elif source == DATA_SOURCE_GSC_CSV:
        caveats.append("Imported from a CSV export; coverage is limited to what the export contained.")

    return OverviewOut(
        site=site_out,
        cards=cards,
        timeseries=timeseries,
        top_pages=top_pages,
        top_queries=top_queries,
        opportunity_summary={
            "by_status": by_status,
            "by_kind": by_kind,
            "top": top_opportunities,
            "excluded_queries": int(excluded or 0),
        },
        crawl_summary={
            "pages_active": int(pages_active or 0),
            "last_crawl_status": last_crawl.status if last_crawl else None,
            "last_crawl_finished_at": (
                last_crawl.finished_at.isoformat() if last_crawl and last_crawl.finished_at else None
            ),
            "pages_fetched": last_crawl.pages_fetched if last_crawl else 0,
            "issues": (last_crawl.issues_summary or {}).get("issues", {}) if last_crawl else {},
        },
        provenance=DataProvenance(
            source=source,
            is_demo_data=context.workspace.is_demo or source == DATA_SOURCE_FIXTURE,
            grain=grain,
            period_start=windows.current_start,
            period_end=windows.current_end,
            final_through=windows.final_through,
            rows=current.row_count,
            caveats=caveats,
        ),
        windows=windows.as_dict(),
    )


def _top_pages(db: Session, site, source: str, windows) -> list[dict[str, object]]:
    model = SearchPageDaily
    has_page_grain = db.execute(
        select(model.id)
        .where(model.site_id == site.id, model.workspace_id == site.workspace_id, model.source == source)
        .limit(1)
    ).first()
    if not has_page_grain:
        model = SearchPageQueryDaily
    rows = db.execute(
        select(
            model.page_url,
            func.sum(model.clicks),
            func.sum(model.impressions),
            func.sum(model.sum_top_position),
        )
        .where(
            model.site_id == site.id,
            model.workspace_id == site.workspace_id,
            model.source == source,
            model.date >= windows.current_start,
            model.date <= windows.current_end,
        )
        .group_by(model.page_url)
        .order_by(func.sum(model.clicks).desc(), func.sum(model.impressions).desc())
        .limit(10)
    ).all()
    return [
        {
            "page_url": url,
            "clicks": int(clicks or 0),
            "impressions": int(impressions or 0),
            "ctr": safe_ctr(clicks, impressions),
            "avg_position": weighted_position(sum_pos, impressions),
        }
        for url, clicks, impressions, sum_pos in rows
    ]


def _top_queries(db: Session, site, source: str, windows) -> list[dict[str, object]]:
    rows = db.execute(
        select(
            SearchPageQueryDaily.query,
            func.sum(SearchPageQueryDaily.clicks),
            func.sum(SearchPageQueryDaily.impressions),
            func.sum(SearchPageQueryDaily.sum_top_position),
        )
        .where(
            SearchPageQueryDaily.site_id == site.id,
            SearchPageQueryDaily.workspace_id == site.workspace_id,
            SearchPageQueryDaily.source == source,
            SearchPageQueryDaily.date >= windows.current_start,
            SearchPageQueryDaily.date <= windows.current_end,
        )
        .group_by(SearchPageQueryDaily.query)
        .order_by(func.sum(SearchPageQueryDaily.impressions).desc())
        .limit(10)
    ).all()
    return [
        {
            "query": query,
            "clicks": int(clicks or 0),
            "impressions": int(impressions or 0),
            "ctr": safe_ctr(clicks, impressions),
            "avg_position": weighted_position(sum_pos, impressions),
        }
        for query, clicks, impressions, sum_pos in rows
    ]


ALL_SOURCES = (DATA_SOURCE_GSC_API, DATA_SOURCE_GSC_CSV, DATA_SOURCE_FIXTURE)

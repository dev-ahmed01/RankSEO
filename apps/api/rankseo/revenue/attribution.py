"""Phase 10.3: page-level commercial performance.

Deliberately an OBSERVED AGGREGATION, not a causal attribution model.
CLAUDE.md is explicit: never assume an individual Search Console keyword
caused an individual conversion. What this module actually computes is
honest and bounded: for a given page and date window, join its organic
sessions/conversions (GA4, if connected) with its observed Search
Console impressions/clicks (already real data, Phase 2) on page + date -
a correlation in the same time window, reported with its own coverage,
never claimed as proof of causation from any single query.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import ConversionEvent, Ga4PageDaily, Page, SearchPageDaily, Site


@dataclass(slots=True)
class PageCommercialPerformance:
    page_id: str
    page_url: str
    organic_sessions: int
    organic_conversions: int
    qualified_conversions: int
    conversion_rate: float | None
    revenue: float | None
    revenue_per_organic_session: float | None
    search_clicks: int
    search_impressions: int
    data_coverage_days: int


def page_commercial_performance(
    session: Session, *, site: Site, window_start: date, window_end: date, limit: int = 200,
) -> list[PageCommercialPerformance]:
    """One row per page with both GA4 and Search Console data in the
    window. A page with only Search Console data (no GA4 connected, or
    zero GA4 sessions) is not included here - that's the correct,
    honest behaviour: there is nothing commercial to report for it yet,
    not a zero to report."""
    ga4_rows = session.execute(
        select(
            Ga4PageDaily.page_id,
            func.sum(Ga4PageDaily.organic_sessions),
            func.sum(Ga4PageDaily.conversions),
            func.sum(Ga4PageDaily.revenue),
            func.count(func.distinct(Ga4PageDaily.date)),
        )
        .where(Ga4PageDaily.site_id == site.id, Ga4PageDaily.date >= window_start, Ga4PageDaily.date <= window_end, Ga4PageDaily.page_id.isnot(None))
        .group_by(Ga4PageDaily.page_id)
        .order_by(func.sum(Ga4PageDaily.organic_sessions).desc())
        .limit(limit)
    ).all()
    if not ga4_rows:
        return []

    page_ids = [row[0] for row in ga4_rows]
    pages = {p.id: p for p in session.execute(select(Page).where(Page.id.in_(page_ids))).scalars()}

    search_totals: dict[str, tuple[int, int]] = {}
    for page_id, clicks, impressions in session.execute(
        select(SearchPageDaily.page_id, func.sum(SearchPageDaily.clicks), func.sum(SearchPageDaily.impressions))
        .where(SearchPageDaily.site_id == site.id, SearchPageDaily.date >= window_start, SearchPageDaily.date <= window_end, SearchPageDaily.page_id.in_(page_ids))
        .group_by(SearchPageDaily.page_id)
    ).all():
        search_totals[page_id] = (int(clicks or 0), int(impressions or 0))

    # ConversionEvent.occurred_at is a datetime column; window_start/end
    # are plain dates - must convert explicitly (a bare date compared
    # against a UTC-aware datetime column is the exact bug class this
    # codebase has hit twice before, see docs/HANDOFF.md).
    window_start_dt = datetime.combine(window_start, time.min, tzinfo=timezone.utc)
    window_end_dt = datetime.combine(window_end, time.max, tzinfo=timezone.utc)
    qualified_counts: dict[str, int] = {}
    for page_id, count in session.execute(
        select(ConversionEvent.page_id, func.count(ConversionEvent.id))
        .where(
            ConversionEvent.site_id == site.id, ConversionEvent.is_qualified.is_(True),
            ConversionEvent.occurred_at >= window_start_dt, ConversionEvent.occurred_at <= window_end_dt,
            ConversionEvent.page_id.in_(page_ids),
        )
        .group_by(ConversionEvent.page_id)
    ).all():
        qualified_counts[page_id] = int(count or 0)

    results = []
    for page_id, sessions, conversions, revenue, days in ga4_rows:
        page = pages.get(page_id)
        if page is None:
            continue
        sessions = int(sessions or 0)
        conversions = int(conversions or 0)
        clicks, impressions = search_totals.get(page_id, (0, 0))
        results.append(PageCommercialPerformance(
            page_id=page_id, page_url=page.url,
            organic_sessions=sessions, organic_conversions=conversions,
            qualified_conversions=qualified_counts.get(page_id, 0),
            conversion_rate=round(conversions / sessions, 4) if sessions > 0 else None,
            revenue=round(revenue, 2) if revenue is not None else None,
            revenue_per_organic_session=round(revenue / sessions, 4) if (revenue is not None and sessions > 0) else None,
            search_clicks=clicks, search_impressions=impressions, data_coverage_days=int(days or 0),
        ))
    return results

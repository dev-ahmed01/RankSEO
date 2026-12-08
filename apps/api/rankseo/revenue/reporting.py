"""Phase 10.6: SEO ROI reporting - a CSV combining data this codebase
already computes, never a new metric invented for the report alone.
"""

from __future__ import annotations

import csv
import io
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (
    EXPERIMENT_STATUS_CONCLUDED,
    OPP_ACCEPTED,
    RECOMMENDATION_PUBLISHED,
    TECH_ISSUE_RESOLVED,
    ConversionEvent,
    Experiment,
    Ga4SiteDaily,
    Opportunity,
    OptimisationRecommendation,
    SearchSiteDaily,
    SeoCostEntry,
    Site,
    TechnicalIssue,
)


def build_roi_report_csv(session: Session, *, site: Site, period_start: date, period_end: date) -> str:
    search = session.execute(
        select(func.sum(SearchSiteDaily.clicks), func.sum(SearchSiteDaily.impressions))
        .where(SearchSiteDaily.site_id == site.id, SearchSiteDaily.date >= period_start, SearchSiteDaily.date <= period_end)
    ).first()
    ga4 = session.execute(
        select(func.sum(Ga4SiteDaily.organic_sessions), func.sum(Ga4SiteDaily.conversions), func.sum(Ga4SiteDaily.revenue))
        .where(Ga4SiteDaily.site_id == site.id, Ga4SiteDaily.date >= period_start, Ga4SiteDaily.date <= period_end)
    ).first()
    opportunities_accepted = session.execute(
        select(func.count(Opportunity.id)).where(Opportunity.site_id == site.id, Opportunity.status == OPP_ACCEPTED)
    ).scalar_one()
    metadata_published = session.execute(
        select(func.count(OptimisationRecommendation.id)).where(
            OptimisationRecommendation.site_id == site.id, OptimisationRecommendation.status == RECOMMENDATION_PUBLISHED,
        )
    ).scalar_one()
    technical_resolved = session.execute(
        select(func.count(TechnicalIssue.id)).where(TechnicalIssue.site_id == site.id, TechnicalIssue.status == TECH_ISSUE_RESOLVED)
    ).scalar_one()
    experiments_improved = session.execute(
        select(func.count(Experiment.id)).where(Experiment.site_id == site.id, Experiment.status == EXPERIMENT_STATUS_CONCLUDED)
    ).scalar_one()
    qualified_conversions = session.execute(
        select(func.count(ConversionEvent.id)).where(ConversionEvent.site_id == site.id, ConversionEvent.is_qualified.is_(True))
    ).scalar_one()
    costs = session.execute(
        select(func.sum(SeoCostEntry.amount)).where(
            SeoCostEntry.site_id == site.id, SeoCostEntry.period_start >= period_start, SeoCostEntry.period_end <= period_end,
        )
    ).scalar_one()

    total_revenue = float(ga4[2]) if ga4 and ga4[2] is not None else None
    total_cost = float(costs) if costs is not None else None
    roi_label = "observed" if (total_revenue is not None and total_cost) else "unavailable"
    roi_value = round((total_revenue - total_cost) / total_cost, 4) if (total_revenue is not None and total_cost) else None

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["metric", "value", "label"])
    writer.writerow(["period_start", period_start.isoformat(), ""])
    writer.writerow(["period_end", period_end.isoformat(), ""])
    writer.writerow(["search_clicks", int(search[0] or 0) if search else 0, "observed"])
    writer.writerow(["search_impressions", int(search[1] or 0) if search else 0, "observed"])
    writer.writerow(["organic_sessions", int(ga4[0] or 0) if ga4 else 0, "observed (GA4)" if ga4 else "not connected"])
    writer.writerow(["organic_conversions", int(ga4[1] or 0) if ga4 else 0, "observed (GA4)" if ga4 else "not connected"])
    writer.writerow(["qualified_conversions", int(qualified_conversions or 0), "observed"])
    writer.writerow(["revenue", total_revenue if total_revenue is not None else "not available", "observed (GA4)" if total_revenue is not None else "no revenue data"])
    writer.writerow(["opportunities_accepted", int(opportunities_accepted or 0), "observed"])
    writer.writerow(["metadata_versions_published", int(metadata_published or 0), "observed"])
    writer.writerow(["technical_issues_resolved", int(technical_resolved or 0), "observed"])
    writer.writerow(["experiments_concluded", int(experiments_improved or 0), "observed"])
    writer.writerow(["seo_cost_entered", total_cost if total_cost is not None else "not entered", "user-entered" if total_cost is not None else ""])
    writer.writerow(["roi", roi_value if roi_value is not None else "unavailable", roi_label])
    return buf.getvalue()

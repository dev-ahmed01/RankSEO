"""GA4 daily ingestion - idempotent per-date, mirrors
rankseo.gsc.ingest's exact pattern (upsert by unique key, re-running the
same date range never creates duplicates).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import Ga4PageDaily, Ga4SiteDaily, Page, Site
from ..security import stable_hash
from .client import Ga4ReportPage


@dataclass(slots=True)
class IngestReport:
    grain: str
    source: str
    rows_received: int = 0
    rows_accepted: int = 0
    rows_replaced: int = 0
    rows_rejected: int = 0
    rejections: dict[str, int] = field(default_factory=dict)
    dates: list[str] = field(default_factory=list)

    def reject(self, reason: str) -> None:
        self.rows_rejected += 1
        self.rejections[reason] = self.rejections.get(reason, 0) + 1


def ingest_site_daily(
    session: Session, *, site: Site, page: Ga4ReportPage, source: str, import_id: str | None,
) -> IngestReport:
    report = IngestReport(grain="ga4_site_daily", source=source)
    for row in page.rows:
        report.rows_received += 1
        if not row.dimensions:
            report.reject("missing_date_dimension")
            continue
        try:
            day = date(int(row.dimensions[0][:4]), int(row.dimensions[0][4:6]), int(row.dimensions[0][6:8]))
        except (ValueError, IndexError):
            report.reject("unparseable_date")
            continue
        existing = session.execute(
            select(Ga4SiteDaily).where(Ga4SiteDaily.site_id == site.id, Ga4SiteDaily.date == day, Ga4SiteDaily.source == source)
        ).scalar_one_or_none()
        if existing is None:
            existing = Ga4SiteDaily(workspace_id=site.workspace_id, site_id=site.id, date=day, source=source)
            session.add(existing)
        else:
            report.rows_replaced += 1
        existing.organic_sessions = row.sessions
        existing.organic_engaged_sessions = row.engaged_sessions
        existing.key_events = row.key_events
        existing.conversions = row.conversions
        existing.revenue = row.revenue
        existing.import_id = import_id
        existing.is_final = True
        existing.updated_at = utcnow()
        report.rows_accepted += 1
        report.dates.append(day.isoformat())
    session.flush()
    return report


def ingest_page_daily(
    session: Session, *, site: Site, page: Ga4ReportPage, source: str, import_id: str | None,
) -> IngestReport:
    report = IngestReport(grain="ga4_page_daily", source=source)
    page_index = {p.url_path: p.id for p in session.execute(select(Page).where(Page.site_id == site.id)).scalars()}
    for row in page.rows:
        report.rows_received += 1
        if len(row.dimensions) < 2:
            report.reject("missing_dimension")
            continue
        try:
            day = date(int(row.dimensions[0][:4]), int(row.dimensions[0][4:6]), int(row.dimensions[0][6:8]))
        except (ValueError, IndexError):
            report.reject("unparseable_date")
            continue
        landing = (row.dimensions[1] or "/").split("?")[0]
        page_hash = stable_hash(landing)[:40]
        existing = session.execute(
            select(Ga4PageDaily).where(
                Ga4PageDaily.site_id == site.id, Ga4PageDaily.date == day,
                Ga4PageDaily.page_path_hash == page_hash, Ga4PageDaily.source == source,
            )
        ).scalar_one_or_none()
        if existing is None:
            existing = Ga4PageDaily(
                workspace_id=site.workspace_id, site_id=site.id, date=day,
                page_path=landing[:1024], page_path_hash=page_hash, source=source,
            )
            session.add(existing)
        else:
            report.rows_replaced += 1
        existing.page_id = page_index.get(landing)
        existing.organic_sessions = row.sessions
        existing.organic_engaged_sessions = row.engaged_sessions
        existing.key_events = row.key_events
        existing.conversions = row.conversions
        existing.revenue = row.revenue
        existing.import_id = import_id
        existing.is_final = True
        existing.updated_at = utcnow()
        report.rows_accepted += 1
        report.dates.append(day.isoformat())
    session.flush()
    return report

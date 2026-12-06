"""Idempotent ingestion of Search Analytics data into the three daily grains.

Idempotency: every grain has a natural unique key ending in ``source``, and
ingestion is an upsert keyed on it. Re-running the same date replaces the values
for that date rather than adding to them, so a repeated sync or a duplicate CSV
import can never double count.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..crawl.urls import try_normalise
from ..db import utcnow
from ..intelligence.normalise import normalise_query
from ..models import (
    Page,
    SearchPageDaily,
    SearchPageQueryDaily,
    SearchSiteDaily,
    Site,
    SyncWatermark,
)
from ..security import stable_hash

log = logging.getLogger(__name__)

PERSIST_CHUNK = 2000


@dataclass(slots=True)
class DailyRow:
    """One normalised observation, ready to upsert."""

    date: date
    clicks: int
    impressions: int
    sum_top_position: float
    page_url: str | None = None
    query: str | None = None
    device: str = "all"
    country: str = "all"


@dataclass(slots=True)
class IngestReport:
    grain: str
    source: str
    dates: list[str] = field(default_factory=list)
    rows_received: int = 0
    rows_accepted: int = 0
    rows_rejected: int = 0
    rows_replaced: int = 0
    rejections: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def reject(self, reason: str) -> None:
        self.rows_rejected += 1
        self.rejections[reason] = self.rejections.get(reason, 0) + 1

    def as_dict(self) -> dict[str, object]:
        return {
            "grain": self.grain,
            "source": self.source,
            "dates": self.dates,
            "rows_received": self.rows_received,
            "rows_accepted": self.rows_accepted,
            "rows_rejected": self.rows_rejected,
            "rows_replaced": self.rows_replaced,
            "rejections": self.rejections,
            "notes": self.notes,
        }


def _page_index(session: Session, site: Site) -> dict[str, str]:
    rows = session.execute(
        select(Page.url, Page.id).where(Page.site_id == site.id, Page.workspace_id == site.workspace_id)
    ).all()
    return {url: page_id for url, page_id in rows}


def _normalise_page_url(raw: str | None) -> str | None:
    if not raw:
        return None
    return try_normalise(raw)


# --------------------------------------------------------------- site_daily
def ingest_site_daily(
    session: Session,
    *,
    site: Site,
    rows: Iterable[DailyRow],
    source: str,
    import_id: str | None,
    final_through: date | None = None,
) -> IngestReport:
    report = IngestReport(grain="site_daily", source=source)
    by_date: dict[date, DailyRow] = {}
    for row in rows:
        report.rows_received += 1
        if row.impressions < 0 or row.clicks < 0:
            report.reject("negative_metric")
            continue
        if row.clicks > row.impressions:
            report.reject("clicks_exceed_impressions")
            continue
        existing = by_date.get(row.date)
        if existing is None:
            by_date[row.date] = DailyRow(
                date=row.date,
                clicks=row.clicks,
                impressions=row.impressions,
                sum_top_position=row.sum_top_position,
            )
        else:
            existing.clicks += row.clicks
            existing.impressions += row.impressions
            existing.sum_top_position += row.sum_top_position

    for day, row in sorted(by_date.items()):
        record = session.execute(
            select(SearchSiteDaily).where(
                SearchSiteDaily.site_id == site.id,
                SearchSiteDaily.date == day,
                SearchSiteDaily.source == source,
            )
        ).scalar_one_or_none()
        if record is None:
            record = SearchSiteDaily(
                workspace_id=site.workspace_id, site_id=site.id, date=day, source=source
            )
            session.add(record)
        else:
            report.rows_replaced += 1
        record.clicks = row.clicks
        record.impressions = row.impressions
        record.sum_top_position = row.sum_top_position
        record.import_id = import_id
        record.is_final = bool(final_through and day <= final_through)
        record.updated_at = utcnow()
        report.rows_accepted += 1
        report.dates.append(day.isoformat())
    session.flush()
    return report


# --------------------------------------------------------------- page_daily
def ingest_page_daily(
    session: Session,
    *,
    site: Site,
    rows: Iterable[DailyRow],
    source: str,
    import_id: str | None,
    final_through: date | None = None,
    replace_dates: bool = True,
) -> IngestReport:
    report = IngestReport(grain="page_daily", source=source)
    page_index = _page_index(session, site)
    buffer: dict[tuple[date, str], DailyRow] = {}
    seen_dates: set[date] = set()

    for row in rows:
        report.rows_received += 1
        url = _normalise_page_url(row.page_url)
        if not url:
            report.reject("invalid_page_url")
            continue
        if row.impressions < 0 or row.clicks < 0 or row.clicks > row.impressions:
            report.reject("implausible_metrics")
            continue
        key = (row.date, url)
        existing = buffer.get(key)
        if existing is None:
            buffer[key] = DailyRow(
                date=row.date,
                clicks=row.clicks,
                impressions=row.impressions,
                sum_top_position=row.sum_top_position,
                page_url=url,
            )
        else:
            existing.clicks += row.clicks
            existing.impressions += row.impressions
            existing.sum_top_position += row.sum_top_position
        seen_dates.add(row.date)

    if replace_dates and seen_dates:
        _replace_dates(session, SearchPageDaily, site=site, source=source, dates=seen_dates, report=report)

    for (day, url), row in buffer.items():
        session.add(
            SearchPageDaily(
                workspace_id=site.workspace_id,
                site_id=site.id,
                date=day,
                page_url=url[:2048],
                page_url_hash=stable_hash(url),
                page_id=page_index.get(url),
                clicks=row.clicks,
                impressions=row.impressions,
                sum_top_position=row.sum_top_position,
                source=source,
                import_id=import_id,
                is_final=bool(final_through and day <= final_through),
            )
        )
        report.rows_accepted += 1
        if report.rows_accepted % PERSIST_CHUNK == 0:
            session.flush()
    report.dates = sorted(d.isoformat() for d in seen_dates)
    session.flush()
    return report


# --------------------------------------------------------- page_query_daily
def ingest_page_query_daily(
    session: Session,
    *,
    site: Site,
    rows: Iterable[DailyRow],
    source: str,
    import_id: str | None,
    final_through: date | None = None,
    replace_dates: bool = True,
    brand_terms: Sequence[str] | None = None,
) -> IngestReport:
    report = IngestReport(grain="page_query_daily", source=source)
    page_index = _page_index(session, site)
    buffer: dict[tuple[date, str, str, str, str], DailyRow] = {}
    seen_dates: set[date] = set()

    for row in rows:
        report.rows_received += 1
        url = _normalise_page_url(row.page_url)
        if not url:
            report.reject("invalid_page_url")
            continue
        if not row.query or not row.query.strip():
            report.reject("missing_query")
            continue
        if row.impressions < 0 or row.clicks < 0 or row.clicks > row.impressions:
            report.reject("implausible_metrics")
            continue
        query = row.query.strip()[:600]
        normalised = normalise_query(query)
        if not normalised:
            report.reject("query_normalised_to_empty")
            continue
        device = (row.device or "all").lower()[:16]
        country = (row.country or "all").lower()[:8]
        key = (row.date, stable_hash(url), stable_hash(normalised), device, country)
        existing = buffer.get(key)
        if existing is None:
            buffer[key] = DailyRow(
                date=row.date,
                clicks=row.clicks,
                impressions=row.impressions,
                sum_top_position=row.sum_top_position,
                page_url=url,
                query=query,
                device=device,
                country=country,
            )
        else:
            existing.clicks += row.clicks
            existing.impressions += row.impressions
            existing.sum_top_position += row.sum_top_position
        seen_dates.add(row.date)

    if replace_dates and seen_dates:
        _replace_dates(
            session, SearchPageQueryDaily, site=site, source=source, dates=seen_dates, report=report
        )

    for row in buffer.values():
        url = row.page_url or ""
        normalised = normalise_query(row.query or "")
        session.add(
            SearchPageQueryDaily(
                workspace_id=site.workspace_id,
                site_id=site.id,
                date=row.date,
                page_url=url[:2048],
                page_url_hash=stable_hash(url),
                page_id=page_index.get(url),
                query=(row.query or "")[:600],
                query_normalised=normalised[:600],
                query_hash=stable_hash(normalised),
                device=row.device,
                country=row.country,
                clicks=row.clicks,
                impressions=row.impressions,
                sum_top_position=row.sum_top_position,
                source=source,
                import_id=import_id,
                is_final=bool(final_through and row.date <= final_through),
            )
        )
        report.rows_accepted += 1
        if report.rows_accepted % PERSIST_CHUNK == 0:
            session.flush()
    report.dates = sorted(d.isoformat() for d in seen_dates)
    report.notes.append(
        "Query-level rows omit anonymised queries, so query totals can be lower than page totals. "
        "This is a Search Console coverage limitation, not missing ingestion."
    )
    session.flush()
    return report


def _replace_dates(
    session: Session, model: type, *, site: Site, source: str, dates: set[date], report: IngestReport
) -> None:
    """Delete the dates being re-ingested so the upsert is exact, not additive."""
    chunk = sorted(dates)
    for offset in range(0, len(chunk), 400):
        window = chunk[offset : offset + 400]
        result = session.execute(
            delete(model).where(
                model.site_id == site.id,
                model.workspace_id == site.workspace_id,
                model.source == source,
                model.date.in_(window),
            )
        )
        report.rows_replaced += int(result.rowcount or 0)
    session.flush()


# ------------------------------------------------------------------ watermark
def update_watermark(
    session: Session,
    *,
    site: Site,
    source: str,
    ingested_dates: Iterable[date],
    final_through: date | None,
    error: str | None = None,
) -> SyncWatermark:
    watermark = session.execute(
        select(SyncWatermark).where(
            SyncWatermark.site_id == site.id,
            SyncWatermark.workspace_id == site.workspace_id,
            SyncWatermark.source == source,
        )
    ).scalar_one_or_none()
    if watermark is None:
        watermark = SyncWatermark(workspace_id=site.workspace_id, site_id=site.id, source=source)
        session.add(watermark)
    dates = sorted(set(ingested_dates))
    if dates:
        watermark.earliest_date = min(watermark.earliest_date or dates[0], dates[0])
        watermark.latest_date = max(watermark.latest_date or dates[-1], dates[-1])
    if final_through is not None:
        watermark.final_through_date = final_through
    watermark.last_run_at = utcnow()
    watermark.last_error = error
    session.flush()
    return watermark


def pending_dates(
    session: Session,
    *,
    site: Site,
    source: str,
    start: date,
    end: date,
    reconcile_days: int,
) -> list[date]:
    """Dates that still need fetching, plus a reconciliation tail for backfill."""
    existing = {
        row[0]
        for row in session.execute(
            select(SearchSiteDaily.date).where(
                SearchSiteDaily.site_id == site.id,
                SearchSiteDaily.workspace_id == site.workspace_id,
                SearchSiteDaily.source == source,
                SearchSiteDaily.is_final.is_(True),
                SearchSiteDaily.date >= start,
                SearchSiteDaily.date <= end,
            )
        ).all()
    }
    reconcile_from = end - timedelta(days=max(0, reconcile_days - 1))
    out: list[date] = []
    cursor = start
    while cursor <= end:
        if cursor not in existing or cursor >= reconcile_from:
            out.append(cursor)
        cursor += timedelta(days=1)
    return out


def link_pages_to_search_rows(session: Session, site: Site) -> int:
    """Attach page ids to search rows whose URL has since been crawled."""
    index = _page_index(session, site)
    if not index:
        return 0
    updated = 0
    for model in (SearchPageDaily, SearchPageQueryDaily):
        rows = session.execute(
            select(model).where(
                model.site_id == site.id, model.workspace_id == site.workspace_id, model.page_id.is_(None)
            ).limit(200_000)
        ).scalars()
        for row in rows:
            page_id = index.get(row.page_url)
            if page_id:
                row.page_id = page_id
                updated += 1
    session.flush()
    return updated


def coverage_for(session: Session, site: Site, source: str) -> dict[str, object]:
    watermark = session.execute(
        select(SyncWatermark).where(
            SyncWatermark.site_id == site.id,
            SyncWatermark.workspace_id == site.workspace_id,
            SyncWatermark.source == source,
        )
    ).scalar_one_or_none()
    if watermark is None:
        return {"source": source, "has_data": False}
    return {
        "source": source,
        "has_data": watermark.latest_date is not None,
        "earliest_date": watermark.earliest_date.isoformat() if watermark.earliest_date else None,
        "latest_date": watermark.latest_date.isoformat() if watermark.latest_date else None,
        "final_through_date": (
            watermark.final_through_date.isoformat() if watermark.final_through_date else None
        ),
        "last_run_at": watermark.last_run_at.isoformat() if watermark.last_run_at else None,
        "last_error": watermark.last_error,
    }


def default_backfill_range(end: date, days: int) -> tuple[date, date]:
    """Inclusive ``(start, end)`` range for an initial backfill of ``days`` days."""
    return end - timedelta(days=max(1, days) - 1), end

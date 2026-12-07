"""CSV import for Search Console exports and RankSEO's own daily schema.

Three shapes are recognised, and they are *not* interchangeable:

``daily``             RankSEO's documented schema with a real ``date`` column.
                      Produces genuine daily observations.
``gsc_dates_export``  Search Console's ``Dates.csv`` (date, clicks, impressions,
                      CTR, position). Daily, but site-level only.
``aggregate_period``  Search Console's ``Queries.csv`` / ``Pages.csv``. These are
                      totals for the whole exported period with **no per-day
                      breakdown**. They are stored in ``search_aggregate_period``
                      and never expanded into fabricated daily rows.

CTR and position columns in an export are *derived*; we re-derive CTR from
clicks/impressions and keep position only as the summable
``position * impressions``.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterator

from ..crawl.urls import try_normalise
from ..metrics import GRAIN_AGGREGATE_PERIOD, GRAIN_PAGE_DAILY, GRAIN_PAGE_QUERY_DAILY, GRAIN_SITE_DAILY
from .ingest import DailyRow

MAX_PREVIEW_ROWS = 20
MAX_REJECTION_SAMPLES = 50

SHAPE_DAILY = "daily"
SHAPE_GSC_DATES = "gsc_dates_export"
SHAPE_AGGREGATE = "aggregate_period"

DATE_HEADERS = {"date", "day", "dates"}
PAGE_HEADERS = {"page", "url", "top pages", "landing page", "address", "page url"}
QUERY_HEADERS = {"query", "queries", "top queries", "search query", "keyword", "search term"}
CLICKS_HEADERS = {"clicks", "url clicks", "click"}
IMPRESSIONS_HEADERS = {"impressions", "impression"}
CTR_HEADERS = {"ctr", "click through rate", "click-through rate", "site ctr", "url ctr"}
POSITION_HEADERS = {"position", "average position", "avg position", "avg. position", "position (avg)"}
DEVICE_HEADERS = {"device", "device category"}
COUNTRY_HEADERS = {"country", "countries", "country/region"}

_NUMBER = re.compile(r"-?[\d.,]+")

DOWNLOADABLE_SCHEMA = (
    "date,page,query,device,country,clicks,impressions,position\n"
    "2026-01-15,https://example.com/student-accommodation-manchester,"
    "student accommodation manchester,mobile,gbr,4,180,8.4\n"
)

SCHEMA_DOCUMENTATION: dict[str, Any] = {
    "required_columns": ["clicks", "impressions"],
    "daily_requires": ["date"],
    "optional_columns": ["page", "query", "device", "country", "position", "ctr"],
    "notes": [
        "A 'date' column produces daily records. Without one, the file is stored as an "
        "aggregate-period export and you must supply the period start and end dates.",
        "CTR is ignored on import and always recomputed as clicks / impressions.",
        "'position' is stored as position x impressions so it can be impression-weighted later.",
        "Page URLs must sit inside the selected property's authorised URL prefix.",
        "Dates follow Search Console's America/Los_Angeles reporting day.",
    ],
}


class CsvImportError(ValueError):
    pass


@dataclass(slots=True)
class AggregateRow:
    dimension: str
    dimension_value: str
    clicks: int
    impressions: int
    ctr: float | None
    position: float | None


@dataclass(slots=True)
class ParsedCsv:
    shape: str
    grain: str
    dimensions: list[str] = field(default_factory=list)
    daily_rows: list[DailyRow] = field(default_factory=list)
    aggregate_rows: list[AggregateRow] = field(default_factory=list)
    rows_received: int = 0
    rows_accepted: int = 0
    rows_rejected: int = 0
    rejections: dict[str, int] = field(default_factory=dict)
    rejection_samples: list[dict[str, Any]] = field(default_factory=list)
    preview: list[dict[str, Any]] = field(default_factory=list)
    detected_columns: dict[str, str] = field(default_factory=dict)
    period_start: date | None = None
    period_end: date | None = None
    notes: list[str] = field(default_factory=list)

    def reject(self, line: int, reason: str, raw: dict[str, Any] | None = None) -> None:
        self.rows_rejected += 1
        self.rejections[reason] = self.rejections.get(reason, 0) + 1
        if len(self.rejection_samples) < MAX_REJECTION_SAMPLES:
            self.rejection_samples.append({"line": line, "reason": reason, "row": _trim(raw or {})})

    def as_report(self) -> dict[str, Any]:
        return {
            "shape": self.shape,
            "grain": self.grain,
            "dimensions": self.dimensions,
            "rows_received": self.rows_received,
            "rows_accepted": self.rows_accepted,
            "rows_rejected": self.rows_rejected,
            "rejections": self.rejections,
            "rejection_samples": self.rejection_samples,
            "preview": self.preview,
            "detected_columns": self.detected_columns,
            "period_start": self.period_start.isoformat() if self.period_start else None,
            "period_end": self.period_end.isoformat() if self.period_end else None,
            "notes": self.notes,
        }


def _trim(row: dict[str, Any]) -> dict[str, Any]:
    return {str(k)[:60]: str(v)[:160] for k, v in list(row.items())[:12]}


def _normalise_header(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip().lstrip("﻿").casefold())


def _match_header(headers: list[str], candidates: set[str]) -> str | None:
    for header in headers:
        if _normalise_header(header) in candidates:
            return header
    return None


def _parse_int(raw: Any) -> int | None:
    if raw is None:
        return None
    text = str(raw).strip().replace(",", "").replace(" ", "")
    if not text:
        return None
    match = _NUMBER.search(text)
    if not match:
        return None
    try:
        return int(round(float(match.group().replace(",", ""))))
    except ValueError:
        return None


def _parse_float(raw: Any) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip().replace(",", "").replace(" ", "")
    if not text:
        return None
    percent = text.endswith("%")
    match = _NUMBER.search(text)
    if not match:
        return None
    try:
        value = float(match.group())
    except ValueError:
        return None
    return value / 100.0 if percent else value


DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d", "%d-%m-%Y", "%b %d, %Y", "%d %b %Y")


def _parse_date(raw: Any) -> date | None:
    if raw is None:
        return None
    if isinstance(raw, date):
        return raw
    text = str(raw).strip()
    if not text:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def sniff_and_parse(
    payload: bytes,
    *,
    url_prefix: str,
    max_rows: int,
    period_start: date | None = None,
    period_end: date | None = None,
    min_date: date | None = None,
    max_date: date | None = None,
) -> ParsedCsv:
    """Validate and parse a CSV upload. Nothing is written to the database here."""
    if not payload:
        raise CsvImportError("The uploaded file is empty.")
    text = payload.decode("utf-8-sig", errors="replace")
    if "\x00" in text:
        raise CsvImportError("The uploaded file is not text; export it as CSV.")
    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    headers = [h for h in (reader.fieldnames or []) if h is not None]
    if not headers:
        raise CsvImportError("No header row was found in the CSV.")

    column_map = {
        "date": _match_header(headers, DATE_HEADERS),
        "page": _match_header(headers, PAGE_HEADERS),
        "query": _match_header(headers, QUERY_HEADERS),
        "clicks": _match_header(headers, CLICKS_HEADERS),
        "impressions": _match_header(headers, IMPRESSIONS_HEADERS),
        "ctr": _match_header(headers, CTR_HEADERS),
        "position": _match_header(headers, POSITION_HEADERS),
        "device": _match_header(headers, DEVICE_HEADERS),
        "country": _match_header(headers, COUNTRY_HEADERS),
    }
    detected = {k: v for k, v in column_map.items() if v}
    if not column_map["clicks"] or not column_map["impressions"]:
        raise CsvImportError(
            "The CSV must contain 'Clicks' and 'Impressions' columns. "
            f"Found: {', '.join(headers[:12])}"
        )

    has_date = bool(column_map["date"])
    has_page = bool(column_map["page"])
    has_query = bool(column_map["query"])

    if has_date:
        if has_page and has_query:
            shape, grain, dimensions = SHAPE_DAILY, GRAIN_PAGE_QUERY_DAILY, ["date", "page", "query"]
        elif has_page:
            shape, grain, dimensions = SHAPE_DAILY, GRAIN_PAGE_DAILY, ["date", "page"]
        elif has_query:
            raise CsvImportError(
                "A date+query export without a page column cannot be stored: query rows must be "
                "attributed to a page. Export date, page and query together, or import the "
                "query export as an aggregate-period file."
            )
        else:
            shape, grain, dimensions = SHAPE_GSC_DATES, GRAIN_SITE_DAILY, ["date"]
    else:
        if not (has_page or has_query):
            raise CsvImportError(
                "Without a date column the CSV must contain a page or query column to be stored "
                "as an aggregate-period export."
            )
        if period_start is None or period_end is None:
            raise CsvImportError(
                "This file has no date column, so it is an aggregate-period export. "
                "Supply the period start and end dates shown in Search Console when you exported it."
            )
        if period_start > period_end:
            raise CsvImportError("The period start date must not be after the period end date.")
        shape, grain = SHAPE_AGGREGATE, GRAIN_AGGREGATE_PERIOD
        dimensions = ["query"] if has_query else ["page"]

    parsed = ParsedCsv(shape=shape, grain=grain, dimensions=dimensions, detected_columns=detected)
    if shape == SHAPE_AGGREGATE:
        parsed.period_start = period_start
        parsed.period_end = period_end
        parsed.notes.append(
            "Stored as an aggregate-period export covering "
            f"{period_start.isoformat()}..{period_end.isoformat()}. These are period totals; "
            "RankSEO will not invent daily observations from them."
        )
    parsed.notes.append("CTR from the file is ignored; it is recomputed as clicks / impressions.")

    for line_number, raw in enumerate(_bounded(reader, max_rows), start=2):
        parsed.rows_received += 1
        clicks = _parse_int(raw.get(column_map["clicks"]))
        impressions = _parse_int(raw.get(column_map["impressions"]))
        if clicks is None or impressions is None:
            parsed.reject(line_number, "non_numeric_metrics", raw)
            continue
        if clicks < 0 or impressions < 0:
            parsed.reject(line_number, "negative_metrics", raw)
            continue
        if clicks > impressions:
            parsed.reject(line_number, "clicks_exceed_impressions", raw)
            continue
        position = _parse_float(raw.get(column_map["position"])) if column_map["position"] else None
        if position is not None and (position <= 0 or position > 2000):
            position = None

        page_url: str | None = None
        if has_page:
            candidate = (raw.get(column_map["page"]) or "").strip()
            if not candidate:
                parsed.reject(line_number, "missing_page_url", raw)
                continue
            page_url = try_normalise(candidate)
            if not page_url:
                parsed.reject(line_number, "invalid_page_url", raw)
                continue
            from ..crawl.urls import is_in_scope

            if not is_in_scope(page_url, url_prefix):
                parsed.reject(line_number, "page_outside_property_scope", raw)
                continue

        query_value: str | None = None
        if has_query:
            query_value = (raw.get(column_map["query"]) or "").strip()
            if not query_value:
                parsed.reject(line_number, "missing_query", raw)
                continue

        if shape in (SHAPE_DAILY, SHAPE_GSC_DATES):
            row_date = _parse_date(raw.get(column_map["date"]))
            if row_date is None:
                parsed.reject(line_number, "unparseable_date", raw)
                continue
            if min_date and row_date < min_date:
                parsed.reject(line_number, "date_before_allowed_range", raw)
                continue
            if max_date and row_date > max_date:
                parsed.reject(line_number, "date_in_the_future", raw)
                continue
            parsed.daily_rows.append(
                DailyRow(
                    date=row_date,
                    clicks=clicks,
                    impressions=impressions,
                    sum_top_position=(position or 0.0) * impressions,
                    page_url=page_url,
                    query=query_value,
                    device=((raw.get(column_map["device"]) or "all").strip().lower() or "all")
                    if column_map["device"]
                    else "all",
                    country=((raw.get(column_map["country"]) or "all").strip().lower() or "all")
                    if column_map["country"]
                    else "all",
                )
            )
        else:
            dimension = "query" if has_query else "page"
            value = query_value if has_query else (page_url or "")
            parsed.aggregate_rows.append(
                AggregateRow(
                    dimension=dimension,
                    dimension_value=value,
                    clicks=clicks,
                    impressions=impressions,
                    ctr=(clicks / impressions) if impressions > 0 else None,
                    position=position,
                )
            )
        parsed.rows_accepted += 1
        if len(parsed.preview) < MAX_PREVIEW_ROWS:
            parsed.preview.append(
                {
                    "line": line_number,
                    "date": raw.get(column_map["date"]) if has_date else None,
                    "page": page_url,
                    "query": query_value,
                    "clicks": clicks,
                    "impressions": impressions,
                    "ctr": (clicks / impressions) if impressions > 0 else None,
                    "position": position,
                }
            )

    if parsed.rows_accepted == 0:
        raise CsvImportError(
            "No rows could be imported. "
            + (
                f"Rejection reasons: {', '.join(f'{k} ({v})' for k, v in parsed.rejections.items())}"
                if parsed.rejections
                else "The file contained no data rows."
            )
        )
    if parsed.daily_rows:
        dates = {row.date for row in parsed.daily_rows}
        parsed.period_start = min(dates)
        parsed.period_end = max(dates)
    return parsed


def _bounded(reader: Iterator[dict[str, Any]], max_rows: int) -> Iterator[dict[str, Any]]:
    for index, row in enumerate(reader):
        if index >= max_rows:
            raise CsvImportError(
                f"The file exceeds the {max_rows:,} row import limit. Split it into smaller files."
            )
        yield row

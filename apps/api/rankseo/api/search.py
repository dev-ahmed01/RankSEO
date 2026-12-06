"""Search performance analytics, CSV import and export."""

from __future__ import annotations

import logging
import tempfile
from datetime import date
from pathlib import Path

from fastapi import APIRouter, File, Form, Query, UploadFile, status
from sqlalchemy import func, select

from ..audit import record_audit
from ..config import get_settings
from ..deps import PaginationDep, SessionDep, SiteDep, SiteEditorDep, api_error
from ..gsc.client import final_data_through, gsc_today
from ..gsc.csv_import import DOWNLOADABLE_SCHEMA, SCHEMA_DOCUMENTATION, CsvImportError, sniff_and_parse
from ..gsc.ingest import coverage_for
from ..jobs import DuplicateJobError, enqueue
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
    SearchAggregatePeriod,
    SearchImport,
    SearchPageDaily,
    SearchPageQueryDaily,
    SearchSiteDaily,
)
from ..schemas import (
    DataProvenance,
    ImportPreviewOut,
    MetricBlock,
    MetricComparison,
    PageMeta,
    SearchAnalyticsOut,
    SearchImportOut,
    TimeseriesPoint,
)
from ..tasks import JOB_CSV_IMPORT

log = logging.getLogger(__name__)
router = APIRouter(tags=["search"])

STAGING_DIR = Path(tempfile.gettempdir()) / "rankseo-imports"
CAVEAT_IMPRESSIONS = (
    "Impressions are this site's observed Search Console impressions. They are not total Google "
    "search volume for these queries."
)
CAVEAT_QUERY_COVERAGE = (
    "Google omits anonymised queries from query-level reports, so query totals can be lower than "
    "page or site totals. This is a Search Console limitation."
)
CAVEAT_RECENT = (
    "The most recent days are excluded because Search Console still backfills them; they are not zero."
)


def _source_for(db: SessionDep, context: SiteDep, requested: str | None) -> str:
    if requested:
        if requested not in (DATA_SOURCE_GSC_API, DATA_SOURCE_GSC_CSV, DATA_SOURCE_FIXTURE):
            raise api_error(422, "invalid_source", "source must be gsc_api, gsc_csv or fixture.", field="source")
        return requested
    row = db.execute(
        select(SearchSiteDaily.source, func.sum(SearchSiteDaily.impressions))
        .where(
            SearchSiteDaily.site_id == context.id, SearchSiteDaily.workspace_id == context.workspace_id
        )
        .group_by(SearchSiteDaily.source)
        .order_by(func.sum(SearchSiteDaily.impressions).desc())
        .limit(1)
    ).first()
    if row:
        return row[0]
    row = db.execute(
        select(SearchPageQueryDaily.source)
        .where(
            SearchPageQueryDaily.site_id == context.id,
            SearchPageQueryDaily.workspace_id == context.workspace_id,
        )
        .limit(1)
    ).first()
    return row[0] if row else (DATA_SOURCE_FIXTURE if context.workspace.is_demo else DATA_SOURCE_GSC_API)


def _latest_date(db: SessionDep, context: SiteDep, source: str) -> date | None:
    value = db.execute(
        select(func.max(SearchPageQueryDaily.date)).where(
            SearchPageQueryDaily.site_id == context.id,
            SearchPageQueryDaily.workspace_id == context.workspace_id,
            SearchPageQueryDaily.source == source,
        )
    ).scalar_one_or_none()
    if value:
        return value
    return db.execute(
        select(func.max(SearchSiteDaily.date)).where(
            SearchSiteDaily.site_id == context.id,
            SearchSiteDaily.workspace_id == context.workspace_id,
            SearchSiteDaily.source == source,
        )
    ).scalar_one_or_none()


def _totals(db: SessionDep, context: SiteDep, source: str, start: date, end: date, grain: str) -> MetricTotals:
    """Aggregate one grain only. Grains are never summed together."""
    model = {
        GRAIN_SITE_DAILY: SearchSiteDaily,
        GRAIN_PAGE_DAILY: SearchPageDaily,
        GRAIN_PAGE_QUERY_DAILY: SearchPageQueryDaily,
    }[grain]
    row = db.execute(
        select(
            func.coalesce(func.sum(model.clicks), 0),
            func.coalesce(func.sum(model.impressions), 0),
            func.coalesce(func.sum(model.sum_top_position), 0.0),
            func.count(func.distinct(model.date)),
            func.count(model.id),
        ).where(
            model.site_id == context.id,
            model.workspace_id == context.workspace_id,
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
        totals.dates = set(range(int(row[3] or 0)))  # count only; identities not needed here
    return totals


def _block(totals: MetricTotals) -> MetricBlock:
    return MetricBlock(
        clicks=totals.clicks,
        impressions=totals.impressions,
        ctr=totals.ctr,
        avg_position=totals.avg_position,
        days_covered=len(totals.dates),
    )


def _best_grain(db: SessionDep, context: SiteDep, source: str) -> str:
    for grain, model in (
        (GRAIN_SITE_DAILY, SearchSiteDaily),
        (GRAIN_PAGE_DAILY, SearchPageDaily),
        (GRAIN_PAGE_QUERY_DAILY, SearchPageQueryDaily),
    ):
        exists = db.execute(
            select(model.id)
            .where(
                model.site_id == context.id,
                model.workspace_id == context.workspace_id,
                model.source == source,
            )
            .limit(1)
        ).first()
        if exists:
            return grain
    return GRAIN_SITE_DAILY


@router.get("/sites/{site_id}/search/analytics", response_model=SearchAnalyticsOut)
def search_analytics(
    context: SiteDep,
    db: SessionDep,
    paging: PaginationDep,
    dimension: str = Query(default="date", pattern="^(date|page|query|device|country)$"),
    window_days: int = Query(default=28, ge=1, le=180),
    end_date: date | None = None,
    compare: bool = True,
    source: str | None = None,
    search: str | None = Query(default=None, max_length=200),
) -> SearchAnalyticsOut:
    """Search performance for one grain, with an equal-length prior-window comparison."""
    resolved_source = _source_for(db, context, source)
    latest = _latest_date(db, context, resolved_source)
    final_through = min(final_data_through(), latest) if latest else final_data_through()
    windows = build_comparison_windows(
        final_through=final_through, days=window_days, reference_end=end_date
    )

    totals_grain = _best_grain(db, context, resolved_source)
    current = _totals(
        db, context, resolved_source, windows.current_start, windows.current_end, totals_grain
    )
    prior = (
        _totals(db, context, resolved_source, windows.prior_start, windows.prior_end, totals_grain)
        if compare
        else None
    )
    comparison = MetricComparison(
        current=_block(current),
        prior=_block(prior) if prior else None,
        clicks_change=pct_change(current.clicks, prior.clicks) if prior else None,
        impressions_change=pct_change(current.impressions, prior.impressions) if prior else None,
        ctr_change_pp=pp_change(current.ctr, prior.ctr) if prior else None,
        position_change=(
            (current.avg_position - prior.avg_position)
            if prior and current.avg_position is not None and prior.avg_position is not None
            else None
        ),
    )

    timeseries = _timeseries(db, context, resolved_source, windows, totals_grain)
    rows, total, grain = _dimension_rows(
        db, context, resolved_source, windows, dimension, paging, search
    )

    caveats = [CAVEAT_IMPRESSIONS, CAVEAT_RECENT]
    if grain == GRAIN_PAGE_QUERY_DAILY or dimension == "query":
        caveats.append(CAVEAT_QUERY_COVERAGE)
    if resolved_source == DATA_SOURCE_FIXTURE:
        caveats.append("Synthetic demonstration data. Not a real website's Search Console data.")
    if resolved_source == DATA_SOURCE_GSC_CSV:
        caveats.append("Imported from a CSV export; coverage is whatever the export contained.")

    return SearchAnalyticsOut(
        totals=comparison,
        timeseries=timeseries,
        rows=rows,
        meta=PageMeta(
            total=total,
            limit=paging.limit,
            offset=paging.offset,
            has_more=paging.offset + len(rows) < total,
            sort="impressions",
            order="desc",
        ),
        provenance=DataProvenance(
            source=resolved_source,
            is_demo_data=context.workspace.is_demo or resolved_source == DATA_SOURCE_FIXTURE,
            grain=grain,
            period_start=windows.current_start,
            period_end=windows.current_end,
            final_through=windows.final_through,
            rows=total,
            caveats=caveats,
        ),
        windows=windows.as_dict(),
    )


def _timeseries(db: SessionDep, context: SiteDep, source: str, windows, grain: str) -> list[TimeseriesPoint]:
    model = {
        GRAIN_SITE_DAILY: SearchSiteDaily,
        GRAIN_PAGE_DAILY: SearchPageDaily,
        GRAIN_PAGE_QUERY_DAILY: SearchPageQueryDaily,
    }[grain]
    rows = db.execute(
        select(
            model.date,
            func.sum(model.clicks),
            func.sum(model.impressions),
            func.sum(model.sum_top_position),
            func.min(func.cast(model.is_final, __import__("sqlalchemy").Integer)),
        )
        .where(
            model.site_id == context.id,
            model.workspace_id == context.workspace_id,
            model.source == source,
            model.date >= windows.current_start,
            model.date <= windows.current_end,
        )
        .group_by(model.date)
        .order_by(model.date.asc())
    ).all()
    return [
        TimeseriesPoint(
            date=row[0],
            clicks=int(row[1] or 0),
            impressions=int(row[2] or 0),
            ctr=safe_ctr(row[1], row[2]),
            avg_position=weighted_position(row[3], row[2]),
            is_final=bool(row[4]),
        )
        for row in rows
    ]


def _dimension_rows(
    db: SessionDep, context: SiteDep, source: str, windows, dimension: str, paging, search: str | None
) -> tuple[list[dict[str, object]], int, str]:
    """Rows for one dimension, from the correct grain for that dimension."""
    if dimension == "date":
        points = _timeseries(db, context, source, windows, _best_grain(db, context, source))
        rows = [point.model_dump() for point in points]
        return rows[paging.offset : paging.offset + paging.limit], len(rows), _best_grain(db, context, source)

    if dimension == "page":
        model, column, grain = SearchPageDaily, SearchPageDaily.page_url, GRAIN_PAGE_DAILY
        # Fall back to the page+query grain when no page grain was ingested.
        has_page_grain = db.execute(
            select(model.id)
            .where(model.site_id == context.id, model.workspace_id == context.workspace_id, model.source == source)
            .limit(1)
        ).first()
        if not has_page_grain:
            model, column, grain = (
                SearchPageQueryDaily,
                SearchPageQueryDaily.page_url,
                GRAIN_PAGE_QUERY_DAILY,
            )
        label = "page"
    elif dimension == "query":
        model, column, grain, label = (
            SearchPageQueryDaily,
            SearchPageQueryDaily.query,
            GRAIN_PAGE_QUERY_DAILY,
            "query",
        )
    elif dimension == "device":
        model, column, grain, label = (
            SearchPageQueryDaily,
            SearchPageQueryDaily.device,
            GRAIN_PAGE_QUERY_DAILY,
            "device",
        )
    else:
        model, column, grain, label = (
            SearchPageQueryDaily,
            SearchPageQueryDaily.country,
            GRAIN_PAGE_QUERY_DAILY,
            "country",
        )

    filters = [
        model.site_id == context.id,
        model.workspace_id == context.workspace_id,
        model.source == source,
        model.date >= windows.current_start,
        model.date <= windows.current_end,
    ]
    if search:
        filters.append(func.lower(column).like(f"%{search.strip().lower()}%"))

    total = db.execute(
        select(func.count(func.distinct(column))).where(*filters)
    ).scalar_one()
    current_rows = db.execute(
        select(
            column,
            func.sum(model.clicks),
            func.sum(model.impressions),
            func.sum(model.sum_top_position),
        )
        .where(*filters)
        .group_by(column)
        .order_by(func.sum(model.impressions).desc(), column.asc())
        .limit(paging.limit)
        .offset(paging.offset)
    ).all()

    keys = [row[0] for row in current_rows]
    prior_map: dict[str, tuple[int, int, float]] = {}
    if keys:
        prior_filters = [
            model.site_id == context.id,
            model.workspace_id == context.workspace_id,
            model.source == source,
            model.date >= windows.prior_start,
            model.date <= windows.prior_end,
            column.in_(keys),
        ]
        for row in db.execute(
            select(
                column, func.sum(model.clicks), func.sum(model.impressions), func.sum(model.sum_top_position)
            )
            .where(*prior_filters)
            .group_by(column)
        ).all():
            prior_map[row[0]] = (int(row[1] or 0), int(row[2] or 0), float(row[3] or 0.0))

    rows: list[dict[str, object]] = []
    for key, clicks, impressions, sum_pos in current_rows:
        clicks = int(clicks or 0)
        impressions = int(impressions or 0)
        prior_clicks, prior_impressions, prior_pos = prior_map.get(key, (0, 0, 0.0))
        rows.append(
            {
                label: key,
                "clicks": clicks,
                "impressions": impressions,
                "ctr": safe_ctr(clicks, impressions),
                "avg_position": weighted_position(sum_pos, impressions),
                "prior_clicks": prior_clicks,
                "prior_impressions": prior_impressions,
                "prior_ctr": safe_ctr(prior_clicks, prior_impressions),
                "prior_avg_position": weighted_position(prior_pos, prior_impressions),
                "clicks_change": pct_change(clicks, prior_clicks),
                "impressions_change": pct_change(impressions, prior_impressions),
                "ctr_change_pp": pp_change(
                    safe_ctr(clicks, impressions), safe_ctr(prior_clicks, prior_impressions)
                ),
            }
        )
    return rows, int(total or 0), grain


# ------------------------------------------------------------------ imports
@router.get("/search/import-schema")
def import_schema() -> dict[str, object]:
    return {"schema_csv": DOWNLOADABLE_SCHEMA, **SCHEMA_DOCUMENTATION}


@router.get("/search/import-schema.csv")
def import_schema_file():
    from fastapi.responses import StreamingResponse

    return StreamingResponse(
        iter([DOWNLOADABLE_SCHEMA]),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="rankseo-search-import-template.csv"'},
    )


@router.post("/sites/{site_id}/search/import/preview", response_model=ImportPreviewOut)
async def preview_import(
    context: SiteEditorDep,
    db: SessionDep,
    file: UploadFile = File(...),
    period_start: date | None = Form(default=None),
    period_end: date | None = Form(default=None),
) -> ImportPreviewOut:
    settings = get_settings()
    payload = await _read_upload(file, settings.import_max_bytes)
    try:
        parsed = sniff_and_parse(
            payload,
            url_prefix=context.site.url_prefix,
            max_rows=settings.import_max_rows,
            period_start=period_start,
            period_end=period_end,
            max_date=gsc_today(),
        )
    except CsvImportError as exc:
        raise api_error(422, "invalid_csv", str(exc), field="file") from exc

    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    token = f"{context.workspace_id}-{context.id}-{abs(hash(payload[:4096])):x}"
    staged = STAGING_DIR / f"{token}.csv"
    staged.write_bytes(payload)
    report = parsed.as_report()
    return ImportPreviewOut(**report, staging_token=token)


@router.post(
    "/sites/{site_id}/search/import", status_code=status.HTTP_202_ACCEPTED, response_model=SearchImportOut
)
def apply_import(
    context: SiteEditorDep,
    db: SessionDep,
    staging_token: str = Form(...),
    filename: str = Form(default="upload.csv"),
    period_start: date | None = Form(default=None),
    period_end: date | None = Form(default=None),
    property_id: str | None = Form(default=None),
) -> SearchImportOut:
    """Apply a previously previewed file. Requires an explicit selected property."""
    context.require_verified()
    staged = STAGING_DIR / f"{staging_token}.csv"
    if not staged.is_file() or not staging_token.startswith(f"{context.workspace_id}-{context.id}-"):
        raise api_error(
            404,
            "staged_upload_missing",
            "That upload is no longer staged. Upload and preview the file again.",
            field="staging_token",
        )
    selected_property = (property_id or context.site.gsc_property_id or "").strip()
    if not selected_property:
        raise api_error(
            422,
            "property_required",
            "Select the Search Console property this export came from, so the data is attributed correctly.",
            field="property_id",
        )

    record = SearchImport(
        workspace_id=context.workspace_id,
        site_id=context.id,
        source=DATA_SOURCE_GSC_CSV,
        grain="page_query_daily",
        property_id=selected_property,
        status="queued",
        filename=filename[:300],
        file_bytes=staged.stat().st_size,
        period_start=period_start,
        period_end=period_end,
        created_by_id=context.workspace.principal.user.id,
        coverage_notes=(
            "Imported from a Search Console CSV export. Coverage is limited to what the export "
            "contained; aggregate-period exports are never expanded into daily rows."
        ),
    )
    db.add(record)
    db.flush()
    try:
        enqueue(
            db,
            kind=JOB_CSV_IMPORT,
            workspace_id=context.workspace_id,
            site_id=context.id,
            payload={
                "import_id": record.id,
                "staged_path": str(staged),
                "period_start": period_start.isoformat() if period_start else None,
                "period_end": period_end.isoformat() if period_end else None,
            },
            idempotency_key=f"import:{record.id}",
            created_by_id=context.workspace.principal.user.id,
        )
    except DuplicateJobError as exc:
        raise api_error(409, "import_already_running", "That import is already queued.") from exc
    record_audit(
        db,
        workspace_id=context.workspace_id,
        action="search.import_queued",
        actor=context.workspace.principal.user,
        target_type="search_import",
        target_id=record.id,
        summary=f"Queued CSV import {filename}",
        metadata={"property_id": selected_property, "bytes": record.file_bytes},
    )
    db.commit()
    return SearchImportOut.model_validate(record)


async def _read_upload(file: UploadFile, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1 << 20)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise api_error(
                413,
                "file_too_large",
                f"The upload exceeds the {max_bytes // 1_000_000} MB limit. Split the export into smaller files.",
                field="file",
            )
        chunks.append(chunk)
    if not chunks:
        raise api_error(422, "empty_file", "The uploaded file is empty.", field="file")
    return b"".join(chunks)


@router.get("/sites/{site_id}/search/imports", response_model=list[SearchImportOut])
def list_imports(context: SiteDep, db: SessionDep, limit: int = Query(default=25, ge=1, le=100)) -> list[SearchImportOut]:
    rows = db.execute(
        select(SearchImport)
        .where(SearchImport.site_id == context.id, SearchImport.workspace_id == context.workspace_id)
        .order_by(SearchImport.created_at.desc())
        .limit(limit)
    ).scalars()
    return [SearchImportOut.model_validate(row) for row in rows]


@router.get("/sites/{site_id}/search/coverage")
def search_coverage(context: SiteDep, db: SessionDep) -> dict[str, object]:
    sources = [DATA_SOURCE_GSC_API, DATA_SOURCE_GSC_CSV, DATA_SOURCE_FIXTURE]
    aggregate = db.execute(
        select(
            SearchAggregatePeriod.dimension,
            func.count(SearchAggregatePeriod.id),
            func.min(SearchAggregatePeriod.period_start),
            func.max(SearchAggregatePeriod.period_end),
        )
        .where(
            SearchAggregatePeriod.site_id == context.id,
            SearchAggregatePeriod.workspace_id == context.workspace_id,
        )
        .group_by(SearchAggregatePeriod.dimension)
    ).all()
    return {
        "daily": [coverage_for(db, context.site, source) for source in sources],
        "aggregate_period": [
            {
                "dimension": row[0],
                "rows": int(row[1] or 0),
                "period_start": row[2].isoformat() if row[2] else None,
                "period_end": row[3].isoformat() if row[3] else None,
                "note": "Period totals only. These are never expanded into daily observations.",
            }
            for row in aggregate
        ],
        "final_data_lag_days": get_settings().gsc_final_data_lag_days,
        "caveats": [CAVEAT_IMPRESSIONS, CAVEAT_QUERY_COVERAGE, CAVEAT_RECENT],
    }


@router.get("/sites/{site_id}/search/export")
def export_search(
    context: SiteDep,
    db: SessionDep,
    dimension: str = Query(default="query", pattern="^(date|page|query)$"),
    window_days: int = Query(default=28, ge=1, le=180),
    source: str | None = None,
    limit: int = Query(default=5000, ge=1, le=50000),
):
    import csv
    import io

    from fastapi.responses import StreamingResponse

    from ..deps import Pagination

    resolved_source = _source_for(db, context, source)
    latest = _latest_date(db, context, resolved_source)
    final_through = min(final_data_through(), latest) if latest else final_data_through()
    windows = build_comparison_windows(final_through=final_through, days=window_days)
    rows, _total, grain = _dimension_rows(
        db,
        context,
        resolved_source,
        windows,
        dimension,
        Pagination(limit=limit, offset=0, sort=None, order="desc"),
        None,
    )
    buffer = io.StringIO()
    if rows:
        writer = csv.DictWriter(buffer, fieldnames=list(rows[0].keys()), lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    else:
        buffer.write("no_data\n")
    buffer.seek(0)
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv",
        headers={
            "Content-Disposition": (
                f'attachment; filename="rankseo-{dimension}-{windows.current_start}-{windows.current_end}.csv"'
            ),
            "X-RankSEO-Grain": grain,
            "X-RankSEO-Source": resolved_source,
        },
    )


@router.delete("/sites/{site_id}/search/data", status_code=status.HTTP_204_NO_CONTENT)
def delete_search_data(context: SiteEditorDep, db: SessionDep, source: str = Query(...)) -> None:
    """Delete all stored search rows for one source (documented retention control)."""
    if source not in (DATA_SOURCE_GSC_API, DATA_SOURCE_GSC_CSV, DATA_SOURCE_FIXTURE):
        raise api_error(422, "invalid_source", "source must be gsc_api, gsc_csv or fixture.", field="source")
    context.workspace.require("owner")
    from sqlalchemy import delete as sql_delete

    deleted = 0
    for model in (SearchSiteDaily, SearchPageDaily, SearchPageQueryDaily, SearchAggregatePeriod):
        result = db.execute(
            sql_delete(model).where(
                model.site_id == context.id,
                model.workspace_id == context.workspace_id,
                model.source == source,
            )
        )
        deleted += int(result.rowcount or 0)
    record_audit(
        db,
        workspace_id=context.workspace_id,
        action="search.data_deleted",
        actor=context.workspace.principal.user,
        target_type="site",
        target_id=context.id,
        summary=f"Deleted {deleted} search rows from source {source}",
        metadata={"source": source, "rows": deleted},
    )
    db.commit()

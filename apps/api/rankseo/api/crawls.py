"""Crawl queue and page inventory."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Query, status
from sqlalchemy import func, or_, select

from ..audit import record_audit
from ..billing.usage import plan_limits
from ..config import get_settings
from ..db import utcnow
from ..deps import (
    PaginationDep,
    SessionDep,
    SiteDep,
    SiteEditorDep,
    api_error,
    validated_sort,
)
from ..gsc.client import final_data_through
from ..jobs import DuplicateJobError, JobRun, enqueue, request_cancel
from ..metrics import GRAIN_PAGE_QUERY_DAILY, build_comparison_windows, safe_ctr, weighted_position
from ..models import CrawlRun, Page, PageSnapshot, SearchPageDaily, SearchPageQueryDaily
from ..schemas import (
    CrawlRunOut,
    DataProvenance,
    PageDetailOut,
    PageMeta,
    PageOut,
    PageSnapshotOut,
    Paginated,
    StartCrawlRequest,
)
from ..tasks import JOB_SITE_CRAWL

router = APIRouter(tags=["crawl"])

PAGE_SORTS = {
    "url": Page.url,
    "status_code": Page.status_code,
    "title": Page.title,
    "word_count": Page.word_count,
    "last_crawled_at": Page.last_crawled_at,
    "depth": Page.depth,
    "inbound_internal_links": Page.inbound_internal_links,
    "response_time_ms": Page.response_time_ms,
}


def _crawl_out(db: SessionDep, run: CrawlRun) -> CrawlRunOut:
    out = CrawlRunOut.model_validate(run)
    if run.job_run_id:
        job = db.get(JobRun, run.job_run_id)
        if job is not None:
            out.job_progress = job.progress
            out.job_message = job.progress_message
            if job.status in ("failed",) and run.status == "running":
                out.status = "failed"
    return out


@router.get("/sites/{site_id}/crawls", response_model=list[CrawlRunOut])
def list_crawls(context: SiteDep, db: SessionDep, limit: int = Query(default=20, ge=1, le=100)) -> list[CrawlRunOut]:
    runs = db.execute(
        select(CrawlRun)
        .where(CrawlRun.site_id == context.id, CrawlRun.workspace_id == context.workspace_id)
        .order_by(CrawlRun.started_at.desc())
        .limit(limit)
    ).scalars()
    return [_crawl_out(db, run) for run in runs]


@router.post("/sites/{site_id}/crawls", status_code=status.HTTP_202_ACCEPTED, response_model=CrawlRunOut)
def start_crawl(payload: StartCrawlRequest, context: SiteEditorDep, db: SessionDep) -> CrawlRunOut:
    context.require_verified()
    settings = get_settings()
    site = context.site
    requested_pages = int(payload.max_pages or site.crawl_max_pages or settings.crawl_max_pages)
    plan_max_pages = plan_limits(db, site.workspace_id).get("max_pages_per_crawl")
    pages_cap = min(settings.crawl_max_pages_cap, plan_max_pages) if plan_max_pages is not None else settings.crawl_max_pages_cap
    run = CrawlRun(
        workspace_id=site.workspace_id,
        site_id=site.id,
        trigger="manual",
        max_pages=min(requested_pages, pages_cap),
        max_depth=int(payload.max_depth or settings.crawl_max_depth),
        requests_per_second=float(
            payload.requests_per_second or site.crawl_requests_per_second or settings.crawl_requests_per_second
        ),
        status="queued",
        data_source="live_crawl",
    )
    db.add(run)
    db.flush()
    try:
        job = enqueue(
            db,
            kind=JOB_SITE_CRAWL,
            workspace_id=site.workspace_id,
            site_id=site.id,
            payload={"crawl_run_id": run.id, "trigger": "manual"},
            idempotency_key=f"crawl:{site.id}",
            created_by_id=context.workspace.principal.user.id,
        )
    except DuplicateJobError as exc:
        db.rollback()
        raise api_error(
            409,
            "crawl_already_running",
            "A crawl for this site is already queued or running.",
            hint=f"Existing job: {exc.existing.id}",
        ) from exc
    run.job_run_id = job.id
    record_audit(
        db,
        workspace_id=site.workspace_id,
        action="crawl.started",
        actor=context.workspace.principal.user,
        target_type="crawl_run",
        target_id=run.id,
        summary=f"Queued crawl of {site.url_prefix} (max {run.max_pages} pages)",
        metadata={"max_pages": run.max_pages, "requests_per_second": run.requests_per_second},
    )
    db.commit()
    return _crawl_out(db, run)


@router.post("/sites/{site_id}/crawls/{crawl_id}/cancel", response_model=CrawlRunOut)
def cancel_crawl(crawl_id: str, context: SiteEditorDep, db: SessionDep) -> CrawlRunOut:
    run = db.execute(
        select(CrawlRun).where(
            CrawlRun.id == crawl_id,
            CrawlRun.site_id == context.id,
            CrawlRun.workspace_id == context.workspace_id,
        )
    ).scalar_one_or_none()
    if run is None:
        raise api_error(404, "crawl_not_found", "Crawl run not found.")
    if run.status in ("succeeded", "failed", "cancelled"):
        raise api_error(409, "crawl_already_finished", f"That crawl is already {run.status}.")
    job = db.get(JobRun, run.job_run_id) if run.job_run_id else None
    if job is not None:
        request_cancel(db, job)
    run.status = "cancelling" if job and job.status == "running" else "cancelled"
    if run.status == "cancelled":
        run.finished_at = utcnow()
    record_audit(
        db,
        workspace_id=context.workspace_id,
        action="crawl.cancelled",
        actor=context.workspace.principal.user,
        target_type="crawl_run",
        target_id=run.id,
        summary="Crawl cancellation requested",
    )
    db.commit()
    return _crawl_out(db, run)


# ---------------------------------------------------------------- inventory
@router.get("/sites/{site_id}/pages", response_model=Paginated[PageOut])
def list_pages(
    context: SiteDep,
    db: SessionDep,
    paging: PaginationDep,
    search: str | None = Query(default=None, max_length=300),
    status_code: int | None = Query(default=None, ge=100, le=599),
    issue: str | None = Query(default=None, max_length=60),
    indexable: bool | None = None,
    has_title: bool | None = None,
    has_description: bool | None = None,
    active_only: bool = True,
    with_metrics: bool = False,
) -> Paginated[PageOut]:
    sort_field = validated_sort(paging, PAGE_SORTS, "url")
    filters = [Page.site_id == context.id, Page.workspace_id == context.workspace_id]
    if active_only:
        filters.append(Page.is_active.is_(True))
    if status_code is not None:
        filters.append(Page.status_code == status_code)
    if indexable is not None:
        filters.append(Page.inferred_indexable.is_(indexable))
    if has_title is not None:
        filters.append(Page.title.isnot(None) if has_title else Page.title.is_(None))
    if has_description is not None:
        filters.append(
            Page.meta_description.isnot(None) if has_description else Page.meta_description.is_(None)
        )
    if search:
        needle = f"%{search.strip().lower()}%"
        filters.append(
            or_(
                func.lower(Page.url).like(needle),
                func.lower(func.coalesce(Page.title, "")).like(needle),
                func.lower(func.coalesce(Page.h1, "")).like(needle),
            )
        )

    total = db.execute(select(func.count(Page.id)).where(*filters)).scalar_one()
    stmt = paging.apply(select(Page).where(*filters), {**PAGE_SORTS, "url": Page.url}, sort_field)
    pages = list(db.execute(stmt).scalars())

    if issue:
        # JSON array filtering differs by dialect; filter the bounded page in Python.
        pages = [page for page in pages if issue in (page.issues or [])]

    items = [PageOut.model_validate(page) for page in pages]
    if with_metrics and items:
        _attach_metrics(db, context, items)
    return Paginated[PageOut](
        items=items,
        meta=PageMeta(
            total=int(total),
            limit=paging.limit,
            offset=paging.offset,
            has_more=paging.offset + len(items) < int(total),
            sort=sort_field,
            order=paging.order,
        ),
    )


def _attach_metrics(db: SessionDep, context: SiteDep, items: list[PageOut]) -> None:
    windows = build_comparison_windows(final_through=final_data_through(), days=28)
    urls = [item.url for item in items]
    rows = db.execute(
        select(
            SearchPageDaily.page_url,
            func.sum(SearchPageDaily.clicks),
            func.sum(SearchPageDaily.impressions),
            func.sum(SearchPageDaily.sum_top_position),
        )
        .where(
            SearchPageDaily.site_id == context.id,
            SearchPageDaily.workspace_id == context.workspace_id,
            SearchPageDaily.page_url.in_(urls),
            SearchPageDaily.date >= windows.current_start,
            SearchPageDaily.date <= windows.current_end,
        )
        .group_by(SearchPageDaily.page_url)
    ).all()
    by_url = {url: (int(clicks or 0), int(impr or 0), float(pos or 0.0)) for url, clicks, impr, pos in rows}
    for item in items:
        clicks, impressions, sum_pos = by_url.get(item.url, (0, 0, 0.0))
        item.clicks_28d = clicks
        item.impressions_28d = impressions
        item.ctr_28d = safe_ctr(clicks, impressions)
        item.avg_position_28d = weighted_position(sum_pos, impressions)


@router.get("/sites/{site_id}/pages/{page_id}", response_model=PageDetailOut)
def get_page(page_id: str, context: SiteDep, db: SessionDep) -> PageDetailOut:
    page = db.execute(
        select(Page).where(
            Page.id == page_id, Page.site_id == context.id, Page.workspace_id == context.workspace_id
        )
    ).scalar_one_or_none()
    if page is None:
        raise api_error(404, "page_not_found", "Page not found.")

    snapshots = list(
        db.execute(
            select(PageSnapshot)
            .where(PageSnapshot.page_id == page.id, PageSnapshot.workspace_id == context.workspace_id)
            .order_by(PageSnapshot.captured_at.desc())
            .limit(20)
        ).scalars()
    )
    windows = build_comparison_windows(final_through=final_data_through(), days=28)
    query_rows = db.execute(
        select(
            SearchPageQueryDaily.query,
            func.sum(SearchPageQueryDaily.clicks),
            func.sum(SearchPageQueryDaily.impressions),
            func.sum(SearchPageQueryDaily.sum_top_position),
        )
        .where(
            SearchPageQueryDaily.site_id == context.id,
            SearchPageQueryDaily.workspace_id == context.workspace_id,
            SearchPageQueryDaily.page_url == page.url,
            SearchPageQueryDaily.date >= windows.current_start,
            SearchPageQueryDaily.date <= windows.current_end,
        )
        .group_by(SearchPageQueryDaily.query)
        .order_by(func.sum(SearchPageQueryDaily.impressions).desc())
        .limit(25)
    ).all()
    top_queries = [
        {
            "query": query,
            "clicks": int(clicks or 0),
            "impressions": int(impressions or 0),
            "ctr": safe_ctr(clicks, impressions),
            "avg_position": weighted_position(sum_pos, impressions),
        }
        for query, clicks, impressions, sum_pos in query_rows
    ]
    out = PageOut.model_validate(page)
    _attach_metrics(db, context, [out])
    return PageDetailOut(
        page=out,
        snapshots=[PageSnapshotOut.model_validate(s) for s in snapshots],
        headings=page.headings or {},
        visible_text_excerpt=page.visible_text_excerpt,
        redirect_chain=page.redirect_chain or [],
        top_queries=top_queries,
        provenance=DataProvenance(
            source=page.data_source,
            is_demo_data=context.workspace.is_demo,
            grain=GRAIN_PAGE_QUERY_DAILY,
            period_start=windows.current_start,
            period_end=windows.current_end,
            final_through=windows.final_through,
            rows=len(top_queries),
            caveats=[
                "'Inferred indexable' is derived from this page's own signals; it is not Google's "
                "index status, which RankSEO reports separately as 'unknown' until an authoritative "
                "source confirms it.",
                "Query rows omit queries Google anonymises, so they can total less than page rows.",
            ],
        ),
    )


@router.get("/sites/{site_id}/pages-export")
def export_pages(context: SiteDep, db: SessionDep, limit: int = Query(default=5000, ge=1, le=50000)):
    """CSV export of the current page inventory."""
    import csv
    import io

    from fastapi.responses import StreamingResponse

    rows = db.execute(
        select(Page)
        .where(Page.site_id == context.id, Page.workspace_id == context.workspace_id)
        .order_by(Page.url.asc())
        .limit(limit)
    ).scalars()
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        [
            "url", "status_code", "title", "meta_description", "h1", "canonical_url",
            "word_count", "inferred_indexable", "indexability_reasons", "google_index_status",
            "crawl_eligible", "issues", "depth", "last_crawled_at", "data_source",
        ]
    )
    for page in rows:
        writer.writerow(
            [
                page.url, page.status_code or "", page.title or "", page.meta_description or "",
                page.h1 or "", page.canonical_url or "", page.word_count or "",
                "" if page.inferred_indexable is None else page.inferred_indexable,
                "|".join(page.indexability_reasons or []), page.google_index_status,
                page.crawl_eligible, "|".join(page.issues or []), page.depth,
                page.last_crawled_at.isoformat() if page.last_crawled_at else "", page.data_source,
            ]
        )
    buffer.seek(0)
    filename = f"rankseo-pages-{context.site.name[:40].replace(' ', '-')}.csv"
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/sites/{site_id}/crawl-summary")
def crawl_summary(context: SiteDep, db: SessionDep) -> dict[str, object]:
    latest = db.execute(
        select(CrawlRun)
        .where(CrawlRun.site_id == context.id, CrawlRun.workspace_id == context.workspace_id)
        .order_by(CrawlRun.started_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    base = [Page.site_id == context.id, Page.workspace_id == context.workspace_id, Page.is_active.is_(True)]
    pages_active = db.execute(select(func.count(Page.id)).where(*base)).scalar_one()
    pages_indexable = db.execute(
        select(func.count(Page.id)).where(*base, Page.inferred_indexable.is_(True))
    ).scalar_one()
    issue_rows = db.execute(select(Page.issues).where(*base).limit(50_000)).scalars()
    counts: dict[str, int] = {}
    for issues in issue_rows:
        for issue in issues or []:
            counts[issue] = counts.get(issue, 0) + 1
    return {
        "pages_active": int(pages_active or 0),
        "pages_inferred_indexable": int(pages_indexable or 0),
        "issue_counts": dict(sorted(counts.items(), key=lambda item: -item[1])[:30]),
        "last_crawl": _crawl_out(db, latest).model_dump() if latest else None,
        "stale": bool(
            latest and latest.finished_at and latest.finished_at < utcnow() - timedelta(days=7)
        ),
    }

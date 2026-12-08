"""Registered background job handlers.

Every outbound network call in RankSEO lives in one of these handlers. Nothing
here runs on a customer page request.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select

from .audit import record_audit
from .config import get_settings
from .crawl.crawler import run_crawl
from .db import utcnow
from .gsc import ingest as ingest_module
from .gsc.client import SearchConsoleClient, final_data_through, gsc_today
from .gsc.csv_import import SHAPE_AGGREGATE, CsvImportError, sniff_and_parse
from .gsc.ingest import (
    DailyRow,
    ingest_page_daily,
    ingest_page_query_daily,
    ingest_site_daily,
    link_pages_to_search_rows,
    pending_dates,
    update_watermark,
)
from .gsc.oauth import PROVIDER_GOOGLE, OAuthError, current_access_token
from .intelligence.opportunities import run_opportunity_detection
from .jobs import JobCancelled, JobContext, register
from .models import (
    DATA_SOURCE_GSC_API,
    DATA_SOURCE_GSC_CSV,
    JOB_CANCELLED,
    CrawlRun,
    IntegrationConnection,
    SearchAggregatePeriod,
    SearchImport,
    Site,
    User,
    VerificationChallenge,
)
from .optimisation.recommendations import BulkFilter, generate_for_page, resolve_bulk_targets
from .optimisation.scoring import MetadataWeights
from .security import stable_hash
from .services import verification as verify_service

log = logging.getLogger(__name__)

JOB_SITE_CRAWL = "site_crawl"
JOB_SITE_VERIFY = "site_verify"
JOB_GSC_SYNC = "gsc_sync"
JOB_CSV_IMPORT = "csv_import"
JOB_OPPORTUNITY_RUN = "opportunity_run"
JOB_METADATA_GENERATION = "metadata_generation"


def _job_actor(context: JobContext) -> dict[str, Any]:
    """Attribute a job's audit events to whoever queued it."""
    actor_id = context.job.created_by_id
    if not actor_id:
        return {"actor_email": f"system:{context.job.kind}"}
    user = context.session.get(User, actor_id)
    if user is None:
        return {"actor_user_id": actor_id}
    return {"actor_user_id": user.id, "actor_email": user.email}


def _require_site(context: JobContext) -> Site:
    site = context.session.execute(
        select(Site).where(Site.id == context.site_id, Site.workspace_id == context.workspace_id)
    ).scalar_one_or_none()
    if site is None:
        raise ValueError(f"site {context.site_id} not found in workspace {context.workspace_id}")
    return site


# ------------------------------------------------------------------- crawling
@register(JOB_SITE_CRAWL)
def site_crawl(context: JobContext) -> dict[str, Any]:
    site = _require_site(context)
    session = context.session
    if not site.is_verified:
        raise ValueError("Site must be verified before it can be crawled.")
    if not site.authorisation_confirmed:
        raise ValueError("Crawl authorisation has not been confirmed for this site.")

    settings = get_settings()
    crawl_run = session.get(CrawlRun, context.payload.get("crawl_run_id")) if context.payload.get(
        "crawl_run_id"
    ) else None
    if crawl_run is None:
        crawl_run = CrawlRun(
            workspace_id=site.workspace_id,
            site_id=site.id,
            job_run_id=context.job.id,
            trigger=context.payload.get("trigger", "manual"),
            max_pages=min(
                int(context.payload.get("max_pages") or site.crawl_max_pages or settings.crawl_max_pages),
                settings.crawl_max_pages_cap,
            ),
            max_depth=int(context.payload.get("max_depth") or settings.crawl_max_depth),
            requests_per_second=float(
                context.payload.get("requests_per_second")
                or site.crawl_requests_per_second
                or settings.crawl_requests_per_second
            ),
            data_source="live_crawl",
        )
        session.add(crawl_run)
        session.flush()
    crawl_run.status = "running"
    crawl_run.job_run_id = context.job.id
    session.commit()

    try:
        summary = run_crawl(
            session,
            site=site,
            crawl_run=crawl_run,
            cancel_check=context.is_cancelled,
            progress=context.set_progress,
        )
    except Exception as exc:
        crawl_run.status = "failed"
        crawl_run.error = f"{type(exc).__name__}: {exc}"[:4000]
        crawl_run.finished_at = utcnow()
        session.commit()
        raise

    crawl_run.pages_discovered = summary.discovered
    crawl_run.pages_fetched = summary.fetched
    crawl_run.pages_failed = summary.failed
    crawl_run.pages_blocked = summary.blocked
    crawl_run.issues_summary = {
        "issues": summary.issue_counts,
        "sitemaps_read": summary.sitemaps_read,
        "sitemap_urls": summary.sitemap_urls,
        "robots_present": summary.robots_present,
        "robots_blocked": summary.robots_blocked,
        "notes": summary.notes,
    }
    crawl_run.status = JOB_CANCELLED if summary.cancelled else "succeeded"
    crawl_run.finished_at = utcnow()
    linked = link_pages_to_search_rows(session, site)
    record_audit(
        session,
        workspace_id=site.workspace_id,
        **_job_actor(context),
        action="crawl.completed",
        target_type="crawl_run",
        target_id=crawl_run.id,
        summary=f"Crawled {summary.fetched} pages of {site.name}",
        metadata={
            "pages_fetched": summary.fetched,
            "pages_failed": summary.failed,
            "pages_blocked": summary.blocked,
            "cancelled": summary.cancelled,
        },
    )
    session.commit()
    if summary.cancelled:
        raise JobCancelled("crawl cancelled by user")
    return {
        "crawl_run_id": crawl_run.id,
        "pages_discovered": summary.discovered,
        "pages_fetched": summary.fetched,
        "pages_failed": summary.failed,
        "pages_blocked": summary.blocked,
        "search_rows_linked": linked,
        "notes": summary.notes,
    }


# --------------------------------------------------------------- verification
@register(JOB_SITE_VERIFY)
def site_verify(context: JobContext) -> dict[str, Any]:
    site = _require_site(context)
    session = context.session
    challenge = session.get(VerificationChallenge, context.payload["challenge_id"])
    if challenge is None or challenge.workspace_id != site.workspace_id:
        raise ValueError("verification challenge not found")

    if challenge.method == verify_service.METHOD_WELL_KNOWN:
        result = verify_service.check_well_known(site, challenge)
    elif challenge.method == verify_service.METHOD_DNS_TXT:
        result = verify_service.check_dns_txt(site, challenge)
    else:
        properties: list[str] = []
        connection = session.execute(
            select(IntegrationConnection).where(
                IntegrationConnection.workspace_id == site.workspace_id,
                IntegrationConnection.provider == PROVIDER_GOOGLE,
                IntegrationConnection.status == "connected",
            )
        ).scalar_one_or_none()
        if connection is not None:
            properties = list(connection.available_properties or [])
        result = verify_service.check_google_property(site, challenge, available_properties=properties)

    verify_service.apply_result(session, site, challenge, result)
    record_audit(
        session,
        workspace_id=site.workspace_id,
        **_job_actor(context),
        action="site.verification_checked",
        target_type="site",
        target_id=site.id,
        summary=f"Verification via {challenge.method}: {'passed' if result.verified else 'failed'}",
        metadata={"method": challenge.method, "detail": result.detail},
    )
    session.commit()
    return {"verified": result.verified, "method": result.method, "detail": result.detail}


# ----------------------------------------------------------------- gsc sync
@register(JOB_GSC_SYNC)
def gsc_sync(context: JobContext) -> dict[str, Any]:
    """Daily Search Analytics ingestion with idempotent per-date fetches."""
    site = _require_site(context)
    session = context.session
    settings = get_settings()
    if not site.gsc_property_id:
        raise ValueError("No Search Console property is selected for this site.")

    connection = session.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.workspace_id == site.workspace_id,
            IntegrationConnection.provider == PROVIDER_GOOGLE,
        )
    ).scalar_one_or_none()
    if connection is None or connection.status != "connected":
        raise ValueError("Google Search Console is not connected for this workspace.")

    try:
        token = current_access_token(session, connection)
    except OAuthError as exc:
        connection.last_error = str(exc)
        session.commit()
        raise

    final_through = final_data_through()
    backfill_days = int(context.payload.get("backfill_days") or settings.gsc_backfill_days)
    requested_start = context.payload.get("start_date")
    start = (
        date.fromisoformat(requested_start)
        if requested_start
        else final_through - timedelta(days=max(1, backfill_days) - 1)
    )
    end = final_through
    dates = pending_dates(
        session,
        site=site,
        source=DATA_SOURCE_GSC_API,
        start=start,
        end=end,
        reconcile_days=settings.gsc_reconcile_days,
    )
    if not dates:
        update_watermark(
            session, site=site, source=DATA_SOURCE_GSC_API, ingested_dates=[], final_through=final_through
        )
        session.commit()
        return {"dates_processed": 0, "note": "All dates already ingested and reconciled."}

    search_import = SearchImport(
        workspace_id=site.workspace_id,
        site_id=site.id,
        source=DATA_SOURCE_GSC_API,
        grain="page_query_daily",
        property_id=site.gsc_property_id,
        status="running",
        period_start=min(dates),
        period_end=max(dates),
        created_by_id=context.job.created_by_id,
        coverage_notes=(
            "Search Console omits anonymised queries from query-level reports, so query totals can be "
            "lower than page totals. Rows are what the API returned, not complete query coverage."
        ),
    )
    session.add(search_import)
    session.flush()
    session.commit()

    processed: list[date] = []
    totals = {"site_rows": 0, "page_rows": 0, "page_query_rows": 0, "requests": 0}
    errors: list[str] = []
    brand_terms = (
        list(site.business_profile.brand_terms or []) if site.business_profile else []
    )

    with SearchConsoleClient(token) as client:
        for index, day in enumerate(dates):
            context.raise_if_cancelled()
            context.set_progress(
                (index + 1) / len(dates) * 0.95, f"Syncing {day.isoformat()} ({index + 1}/{len(dates)})"
            )
            try:
                site_page = client.search_analytics(
                    site.gsc_property_id, start_date=day, end_date=day, dimensions=[]
                )
                page_page = client.search_analytics(
                    site.gsc_property_id, start_date=day, end_date=day, dimensions=["page"]
                )
                query_page = client.search_analytics(
                    site.gsc_property_id,
                    start_date=day,
                    end_date=day,
                    dimensions=["page", "query", "device"],
                )
            except Exception as exc:  # noqa: BLE001 - record and continue to next date
                errors.append(f"{day.isoformat()}: {type(exc).__name__}: {exc}")
                log.warning("gsc sync failed for %s: %s", day, exc)
                continue
            totals["requests"] += (
                site_page.requests_made + page_page.requests_made + query_page.requests_made
            )

            ingest_site_daily(
                session,
                site=site,
                rows=[
                    DailyRow(
                        date=day,
                        clicks=row.clicks,
                        impressions=row.impressions,
                        sum_top_position=row.sum_top_position,
                    )
                    for row in site_page.rows
                ],
                source=DATA_SOURCE_GSC_API,
                import_id=search_import.id,
                final_through=final_through,
            )
            page_report = ingest_page_daily(
                session,
                site=site,
                rows=[
                    DailyRow(
                        date=day,
                        clicks=row.clicks,
                        impressions=row.impressions,
                        sum_top_position=row.sum_top_position,
                        page_url=row.keys[0] if row.keys else None,
                    )
                    for row in page_page.rows
                ],
                source=DATA_SOURCE_GSC_API,
                import_id=search_import.id,
                final_through=final_through,
            )
            query_report = ingest_page_query_daily(
                session,
                site=site,
                rows=[
                    DailyRow(
                        date=day,
                        clicks=row.clicks,
                        impressions=row.impressions,
                        sum_top_position=row.sum_top_position,
                        page_url=row.keys[0] if len(row.keys) > 0 else None,
                        query=row.keys[1] if len(row.keys) > 1 else None,
                        device=(row.keys[2].lower() if len(row.keys) > 2 else "all"),
                    )
                    for row in query_page.rows
                ],
                source=DATA_SOURCE_GSC_API,
                import_id=search_import.id,
                final_through=final_through,
                brand_terms=brand_terms,
            )
            totals["site_rows"] += len(site_page.rows)
            totals["page_rows"] += page_report.rows_accepted
            totals["page_query_rows"] += query_report.rows_accepted
            processed.append(day)
            session.commit()

    update_watermark(
        session,
        site=site,
        source=DATA_SOURCE_GSC_API,
        ingested_dates=processed,
        final_through=final_through,
        error="; ".join(errors[:5]) if errors else None,
    )
    link_pages_to_search_rows(session, site)
    search_import.status = "succeeded" if not errors else "partial"
    search_import.rows_accepted = totals["page_query_rows"]
    search_import.rows_received = totals["page_query_rows"]
    search_import.finished_at = utcnow()
    search_import.rejection_report = {"errors": errors[:20]} if errors else {}
    connection.last_sync_at = utcnow()
    connection.last_error = "; ".join(errors[:3]) if errors else None
    record_audit(
        session,
        workspace_id=site.workspace_id,
        **_job_actor(context),
        action="search.synced",
        target_type="site",
        target_id=site.id,
        summary=f"Synced {len(processed)} day(s) of Search Console data",
        metadata={"dates": [d.isoformat() for d in processed][:60], **totals},
    )
    session.commit()
    return {
        "import_id": search_import.id,
        "dates_processed": len(processed),
        "dates_failed": len(errors),
        "errors": errors[:10],
        "final_through": final_through.isoformat(),
        **totals,
    }


# --------------------------------------------------------------- csv import
@register(JOB_CSV_IMPORT)
def csv_import(context: JobContext) -> dict[str, Any]:
    site = _require_site(context)
    session = context.session
    settings = get_settings()
    search_import = session.get(SearchImport, context.payload["import_id"])
    if search_import is None or search_import.workspace_id != site.workspace_id:
        raise ValueError("import record not found")
    path = Path(context.payload["staged_path"])
    if not path.is_file():
        raise ValueError("The staged upload is no longer available; upload the file again.")

    try:
        payload = path.read_bytes()
        parsed = sniff_and_parse(
            payload,
            url_prefix=site.url_prefix,
            max_rows=settings.import_max_rows,
            period_start=(
                date.fromisoformat(context.payload["period_start"])
                if context.payload.get("period_start")
                else None
            ),
            period_end=(
                date.fromisoformat(context.payload["period_end"])
                if context.payload.get("period_end")
                else None
            ),
            max_date=gsc_today(),
        )
    except CsvImportError as exc:
        search_import.status = "failed"
        search_import.finished_at = utcnow()
        search_import.rejection_report = {"error": str(exc)}
        session.commit()
        path.unlink(missing_ok=True)
        raise

    context.set_progress(0.4, f"Applying {parsed.rows_accepted:,} rows")
    final_through = final_data_through()
    reports: list[dict[str, Any]] = []

    if parsed.shape == SHAPE_AGGREGATE:
        replaced = 0
        for row in parsed.aggregate_rows:
            value_hash = stable_hash(row.dimension_value)
            existing = session.execute(
                select(SearchAggregatePeriod).where(
                    SearchAggregatePeriod.site_id == site.id,
                    SearchAggregatePeriod.workspace_id == site.workspace_id,
                    SearchAggregatePeriod.period_start == parsed.period_start,
                    SearchAggregatePeriod.period_end == parsed.period_end,
                    SearchAggregatePeriod.dimension == row.dimension,
                    SearchAggregatePeriod.dimension_value_hash == value_hash,
                    SearchAggregatePeriod.source == DATA_SOURCE_GSC_CSV,
                )
            ).scalar_one_or_none()
            if existing is None:
                existing = SearchAggregatePeriod(
                    workspace_id=site.workspace_id,
                    site_id=site.id,
                    period_start=parsed.period_start,
                    period_end=parsed.period_end,
                    dimension=row.dimension,
                    dimension_value=row.dimension_value[:2048],
                    dimension_value_hash=value_hash,
                    source=DATA_SOURCE_GSC_CSV,
                )
                session.add(existing)
            else:
                replaced += 1
            existing.clicks = row.clicks
            existing.impressions = row.impressions
            existing.ctr = row.ctr
            existing.position = row.position
            existing.import_id = search_import.id
        search_import.grain = "aggregate_period"
        search_import.is_aggregate_period = True
        reports.append({"grain": "aggregate_period", "rows": len(parsed.aggregate_rows), "replaced": replaced})
    else:
        has_page = any(row.page_url for row in parsed.daily_rows)
        has_query = any(row.query for row in parsed.daily_rows)
        if has_page and has_query:
            report = ingest_page_query_daily(
                session,
                site=site,
                rows=parsed.daily_rows,
                source=DATA_SOURCE_GSC_CSV,
                import_id=search_import.id,
                final_through=final_through,
            )
            search_import.grain = "page_query_daily"
            reports.append(report.as_dict())
            # Derive page-level rows from the page+query grain so page reports work,
            # labelled with the same source for provenance.
            by_page: dict[tuple[date, str], DailyRow] = {}
            for row in parsed.daily_rows:
                key = (row.date, row.page_url or "")
                target = by_page.get(key)
                if target is None:
                    by_page[key] = DailyRow(
                        date=row.date,
                        clicks=row.clicks,
                        impressions=row.impressions,
                        sum_top_position=row.sum_top_position,
                        page_url=row.page_url,
                    )
                else:
                    target.clicks += row.clicks
                    target.impressions += row.impressions
                    target.sum_top_position += row.sum_top_position
            page_report = ingest_page_daily(
                session,
                site=site,
                rows=list(by_page.values()),
                source=DATA_SOURCE_GSC_CSV,
                import_id=search_import.id,
                final_through=final_through,
            )
            page_report.notes.append(
                "Derived by summing the imported page+query rows; query-level coverage gaps therefore "
                "apply to these page totals too."
            )
            reports.append(page_report.as_dict())
        elif has_page:
            report = ingest_page_daily(
                session,
                site=site,
                rows=parsed.daily_rows,
                source=DATA_SOURCE_GSC_CSV,
                import_id=search_import.id,
                final_through=final_through,
            )
            search_import.grain = "page_daily"
            reports.append(report.as_dict())
        else:
            report = ingest_site_daily(
                session,
                site=site,
                rows=parsed.daily_rows,
                source=DATA_SOURCE_GSC_CSV,
                import_id=search_import.id,
                final_through=final_through,
            )
            search_import.grain = "site_daily"
            reports.append(report.as_dict())
        update_watermark(
            session,
            site=site,
            source=DATA_SOURCE_GSC_CSV,
            ingested_dates={row.date for row in parsed.daily_rows},
            final_through=final_through,
        )

    link_pages_to_search_rows(session, site)
    search_import.status = "succeeded"
    search_import.rows_received = parsed.rows_received
    search_import.rows_accepted = parsed.rows_accepted
    search_import.rows_rejected = parsed.rows_rejected
    search_import.period_start = parsed.period_start
    search_import.period_end = parsed.period_end
    search_import.rejection_report = {**parsed.as_report(), "ingest_reports": reports}
    search_import.finished_at = utcnow()
    record_audit(
        session,
        workspace_id=site.workspace_id,
        **_job_actor(context),
        action="search.imported",
        target_type="search_import",
        target_id=search_import.id,
        summary=(
            f"Imported {parsed.rows_accepted:,} rows ({parsed.shape}) "
            f"with {parsed.rows_rejected:,} rejected"
        ),
        metadata={"shape": parsed.shape, "grain": search_import.grain},
    )
    session.commit()
    path.unlink(missing_ok=True)
    return {
        "import_id": search_import.id,
        "shape": parsed.shape,
        "grain": search_import.grain,
        "rows_accepted": parsed.rows_accepted,
        "rows_rejected": parsed.rows_rejected,
        "reports": reports,
    }


# -------------------------------------------------------------- intelligence
@register(JOB_OPPORTUNITY_RUN)
def opportunity_run(context: JobContext) -> dict[str, Any]:
    site = _require_site(context)
    session = context.session
    outcome = run_opportunity_detection(
        session,
        site=site,
        trigger=context.payload.get("trigger", "manual"),
        job_run_id=context.job.id,
        window_days=context.payload.get("window_days"),
        cancel_check=context.is_cancelled,
        progress=context.set_progress,
    )
    record_audit(
        session,
        workspace_id=site.workspace_id,
        **_job_actor(context),
        action="opportunities.recomputed",
        target_type="opportunity_run",
        target_id=outcome.run.id,
        summary=(
            f"{outcome.created} new, {outcome.updated} updated, {outcome.closed} closed, "
            f"{outcome.excluded} clusters excluded"
        ),
        metadata={
            "clusters": outcome.clusters,
            "rule_version": outcome.run.rule_version,
            "window": outcome.run.coverage.get("current_start") if outcome.run.coverage else None,
        },
    )
    session.commit()
    return {
        "run_id": outcome.run.id,
        "clusters": outcome.clusters,
        "created": outcome.created,
        "updated": outcome.updated,
        "closed": outcome.closed,
        "excluded_clusters": outcome.excluded,
        "notes": outcome.notes,
    }


# --------------------------------------------------------- Phase 4: metadata
@register(JOB_METADATA_GENERATION)
def metadata_generation(context: JobContext) -> dict[str, Any]:
    """Bulk candidate generation. Bounded, paginated, cancellable, and never
    itself publishes anything — see ``optimisation/recommendations.py``.
    """
    site = _require_site(context)
    session = context.session
    payload = context.payload

    bulk_filter = BulkFilter(
        page_ids=payload.get("page_ids"),
        page_category=payload.get("page_category"),
        geo=payload.get("geo"),
        cluster_id=payload.get("cluster_id"),
        missing_metadata=bool(payload.get("missing_metadata")),
        duplicate_metadata=bool(payload.get("duplicate_metadata")),
        high_priority=bool(payload.get("high_priority")),
        min_score=payload.get("min_score"),
        declining_performance=bool(payload.get("declining_performance")),
        limit=int(payload.get("limit") or 200),
    )
    weights = MetadataWeights.from_settings(
        (getattr(site.business_profile, "scoring_settings", None) or {}).get("metadata_scoring")
        if site.business_profile
        else None
    )

    targets = resolve_bulk_targets(session, site=site, bulk_filter=bulk_filter)
    total = len(targets)
    created = 0
    skipped_existing = 0
    failed: list[dict[str, str]] = []

    for index, (page, opportunity) in enumerate(targets):
        context.raise_if_cancelled()
        try:
            outcome = generate_for_page(
                session, page=page, site=site, opportunity=opportunity, weights=weights,
                generation_job_id=context.job.id,
            )
            if outcome.created:
                created += 1
            else:
                skipped_existing += 1
            session.commit()
        except Exception as exc:  # noqa: BLE001 - one page's failure must not abort the batch
            session.rollback()
            failed.append({"page_id": page.id, "error": f"{type(exc).__name__}: {exc}"})
            log.warning("metadata generation failed for page %s: %s", page.id, exc)
        context.set_progress(
            (index + 1) / max(total, 1), f"Processed {index + 1} of {total} page(s)"
        )

    record_audit(
        session,
        workspace_id=site.workspace_id,
        **_job_actor(context),
        action="metadata.bulk_generation_completed",
        target_type="site",
        target_id=site.id,
        summary=f"Bulk generation: {created} new recommendation(s), {skipped_existing} already active, {len(failed)} failed",
        metadata={"total_targets": total, "filter": payload},
    )
    session.commit()
    return {
        "total_targets": total,
        "created": created,
        "skipped_existing_active": skipped_existing,
        "failed": failed,
    }


JOB_COMPETITOR_MONITOR = "competitor_monitor"


@register(JOB_COMPETITOR_MONITOR)
def competitor_monitor(context: JobContext) -> dict[str, Any]:
    """Phase 9.1/9.2: fetch a single competitor's registered, publicly
    accessible monitoring_scope URLs through the same SSRF-protected
    fetch path the site crawler uses, then run gap comparison.
    """
    from .competitive.monitor import monitor_competitor
    from .competitive.opportunities import detect_competitive_gaps
    from .models import CompetitorDomain

    site = _require_site(context)
    session = context.session
    competitor_id = context.payload.get("competitor_id")
    competitor = session.execute(
        select(CompetitorDomain).where(CompetitorDomain.id == competitor_id, CompetitorDomain.site_id == site.id)
    ).scalar_one_or_none()
    if competitor is None:
        raise ValueError(f"competitor {competitor_id} not found for site {site.id}")

    monitor_outcome = monitor_competitor(session, competitor=competitor)
    gap_outcome = detect_competitive_gaps(session, site=site, competitor=competitor)
    record_audit(
        session, workspace_id=site.workspace_id, **_job_actor(context), action="competitor.monitored",
        target_type="competitor_domain", target_id=competitor.id,
        summary=f"Fetched {monitor_outcome.fetched}, blocked {monitor_outcome.blocked}, {gap_outcome.created} new competitive opportunities",
    )
    session.commit()
    return {
        "fetched": monitor_outcome.fetched, "blocked": monitor_outcome.blocked, "changed": monitor_outcome.changed,
        "errors": monitor_outcome.errors, "opportunities_created": gap_outcome.created,
        "opportunities_skipped_excluded": gap_outcome.skipped_excluded,
    }


JOB_GEO_AEO_SYNC = "geo_aeo_sync"


@register(JOB_GEO_AEO_SYNC)
def geo_aeo_sync(context: JobContext) -> dict[str, Any]:
    """Phase 9.5-9.11: recomputes geographic entities, local SEO
    readiness, and the GEO/AEO readiness index for one site.
    """
    from .aeo.readiness import compute_geo_aeo_readiness
    from .geo.entities import sync_geographic_entities
    from .geo.local_seo import compute_local_seo_assessment

    site = _require_site(context)
    session = context.session
    geo_outcome = sync_geographic_entities(session, site=site)
    local_seo = compute_local_seo_assessment(session, site=site)
    readiness = compute_geo_aeo_readiness(session, site=site)
    record_audit(
        session, workspace_id=site.workspace_id, **_job_actor(context), action="geo_aeo.synced",
        target_type="site", target_id=site.id,
        summary=f"{geo_outcome.entities} geo entities ({geo_outcome.served} served, {geo_outcome.excluded} excluded); "
                f"local SEO {local_seo.overall_score}; GEO/AEO readiness {readiness.overall_score}",
    )
    session.commit()
    return {
        "geo_entities": geo_outcome.entities, "geo_served": geo_outcome.served, "geo_excluded": geo_outcome.excluded,
        "local_seo_overall_score": local_seo.overall_score, "geo_aeo_overall_score": readiness.overall_score,
    }


JOB_GA4_SYNC = "ga4_sync"


@register(JOB_GA4_SYNC)
def ga4_sync(context: JobContext) -> dict[str, Any]:
    """Phase 10.1: pulls organic-only site-daily and landing-page-daily
    GA4 data for a backfill window, idempotent per date (upsert, same
    pattern as Phase 2's GSC sync)."""
    from .ga4 import oauth as ga4_oauth
    from .ga4.client import Ga4Client
    from .ga4.ingest import ingest_page_daily, ingest_site_daily
    from .models import IntegrationConnection

    site = _require_site(context)
    session = context.session
    connection = session.execute(
        select(IntegrationConnection).where(IntegrationConnection.workspace_id == site.workspace_id, IntegrationConnection.provider == ga4_oauth.PROVIDER_GA4)
    ).scalar_one_or_none()
    if connection is None or connection.status != "connected" or not connection.available_properties:
        raise ValueError(f"GA4 is not connected for workspace {site.workspace_id}")
    property_id = connection.available_properties[0]

    settings_days = int(context.payload.get("days") or 90)
    end = date.today()
    start = end - timedelta(days=settings_days)
    access_token = ga4_oauth.current_access_token(session, connection)
    with Ga4Client(access_token) as client:
        site_page = client.site_daily(property_id, start_date=start, end_date=end)
        page_page = client.landing_page_daily(property_id, start_date=start, end_date=end)

    site_report = ingest_site_daily(session, site=site, page=site_page, source="ga4_api", import_id=None)
    page_report = ingest_page_daily(session, site=site, page=page_page, source="ga4_api", import_id=None)
    connection.last_sync_at = utcnow()
    record_audit(
        session, workspace_id=site.workspace_id, **_job_actor(context), action="ga4.synced",
        target_type="site", target_id=site.id,
        summary=f"GA4 sync: {site_report.rows_accepted} site-day rows, {page_report.rows_accepted} page-day rows",
    )
    session.commit()
    return {
        "site_rows_accepted": site_report.rows_accepted, "page_rows_accepted": page_report.rows_accepted,
        "property_id": property_id,
    }


JOB_EXPERIMENT_SWEEP = "experiment_sweep"
JOB_TECHNICAL_AUDIT = "technical_audit"


@register(JOB_TECHNICAL_AUDIT)
def technical_audit(context: JobContext) -> dict[str, Any]:
    """Phase 7: runs the technical rule registry over the site's current
    page inventory. Bounded by construction - it evaluates exactly the
    pages already in the ``pages`` table, never crawls anything itself.
    """
    from .technical.engine import run_technical_audit

    site = _require_site(context)
    session = context.session
    outcome = run_technical_audit(
        session, site=site, trigger=context.payload.get("trigger", "manual"), job_run_id=context.job.id,
        progress=context.set_progress,
    )
    record_audit(
        session,
        workspace_id=site.workspace_id,
        **_job_actor(context),
        action="technical_audit.completed",
        target_type="technical_audit_run",
        target_id=outcome.run.id,
        summary=(
            f"{outcome.issues_detected} open issue(s): {outcome.issues_new} new, "
            f"{outcome.issues_reopened} reopened, {outcome.issues_auto_resolved} auto-resolved"
        ),
    )
    session.commit()
    return {
        "run_id": outcome.run.id,
        "issues_detected": outcome.issues_detected,
        "issues_new": outcome.issues_new,
        "issues_reopened": outcome.issues_reopened,
        "issues_auto_resolved": outcome.issues_auto_resolved,
    }


JOB_CONTENT_INTELLIGENCE = "content_intelligence"


@register(JOB_CONTENT_INTELLIGENCE)
def content_intelligence(context: JobContext) -> dict[str, Any]:
    """Phase 8: content gaps, content decay, and internal linking
    recommendations, run as one job over the existing crawl/search
    inventory - no new network calls.
    """
    from .content.engine import run_content_intelligence

    site = _require_site(context)
    session = context.session
    outcome = run_content_intelligence(session, site=site, trigger=context.payload.get("trigger", "manual"))
    record_audit(
        session,
        workspace_id=site.workspace_id,
        **_job_actor(context),
        action="content_intelligence.completed",
        target_type="site",
        target_id=site.id,
        summary=(
            f"Gaps: {outcome.gaps.created} new; decay: {outcome.decay.created} new, {outcome.decay.closed} closed; "
            f"linking: {outcome.linking.created} new"
        ),
    )
    session.commit()
    return {
        "gaps_created": outcome.gaps.created,
        "gaps_updated": outcome.gaps.updated,
        "gaps_skipped_excluded": outcome.gaps.skipped_excluded,
        "decay_created": outcome.decay.created,
        "decay_closed": outcome.decay.closed,
        "linking_created": outcome.linking.created,
        # LinkGraphStats is a slots=True dataclass, which has no
        # instance __dict__ - confirmed by actually running this job:
        # it crashed here after already committing all of this run's
        # real work (gaps/decay/linking rows), so the job was reported
        # failed despite succeeding, which risks an unnecessary retry
        # of the expensive computation above. asdict() works on any
        # dataclass regardless of slots.
        "linking_graph_stats": asdict(outcome.linking.graph_stats),
    }


@register(JOB_EXPERIMENT_SWEEP)
def experiment_sweep(context: JobContext) -> dict[str, Any]:
    """Re-evaluates every not-yet-decided experiment for a site: those whose
    observation window just completed get a real decision; those still too
    sparse get their window extended and are picked up again next sweep.
    Meant to be triggered on a schedule (see docs/EXPERIMENTATION_ENGINE.md
    for the recommended cron cadence) or on demand from the Experiments UI.
    """
    from .experiments.engine import run_evaluation
    from .models import EXPERIMENT_STATUS_MEASURING, Experiment

    site = _require_site(context)
    session = context.session
    experiments = list(
        session.execute(select(Experiment).where(Experiment.site_id == site.id, Experiment.status == EXPERIMENT_STATUS_MEASURING)).scalars()
    )
    total = len(experiments)
    evaluated = 0
    decisions: dict[str, int] = {}
    failed: list[dict[str, str]] = []

    for index, experiment in enumerate(experiments):
        context.raise_if_cancelled()
        try:
            evaluation = run_evaluation(session, experiment=experiment)
            decisions[evaluation.decision] = decisions.get(evaluation.decision, 0) + 1
            evaluated += 1
            session.commit()
        except Exception as exc:  # noqa: BLE001 - one experiment's failure must not abort the sweep
            session.rollback()
            failed.append({"experiment_id": experiment.id, "error": f"{type(exc).__name__}: {exc}"})
            log.warning("experiment evaluation failed for %s: %s", experiment.id, exc)
        context.set_progress((index + 1) / max(total, 1), f"Evaluated {index + 1} of {total} experiment(s)")

    record_audit(
        session, workspace_id=site.workspace_id, **_job_actor(context), action="experiments.sweep_completed",
        target_type="site", target_id=site.id,
        summary=f"Experiment sweep: {evaluated} evaluated, {len(failed)} failed",
        metadata={"total": total, "decisions": decisions},
    )
    session.commit()
    return {"total": total, "evaluated": evaluated, "decisions": decisions, "failed": failed}


ALL_JOB_KINDS = (
    JOB_SITE_CRAWL,
    JOB_SITE_VERIFY,
    JOB_GSC_SYNC,
    JOB_CSV_IMPORT,
    JOB_OPPORTUNITY_RUN,
    JOB_METADATA_GENERATION,
    JOB_EXPERIMENT_SWEEP,
    JOB_TECHNICAL_AUDIT,
    JOB_CONTENT_INTELLIGENCE,
    JOB_COMPETITOR_MONITOR,
    JOB_GEO_AEO_SYNC,
    JOB_GA4_SYNC,
)

__all__ = [
    "ALL_JOB_KINDS",
    "JOB_COMPETITOR_MONITOR",
    "JOB_CONTENT_INTELLIGENCE",
    "JOB_CSV_IMPORT",
    "JOB_EXPERIMENT_SWEEP",
    "JOB_GA4_SYNC",
    "JOB_GEO_AEO_SYNC",
    "JOB_GSC_SYNC",
    "JOB_METADATA_GENERATION",
    "JOB_OPPORTUNITY_RUN",
    "JOB_SITE_CRAWL",
    "JOB_SITE_VERIFY",
    "JOB_TECHNICAL_AUDIT",
    "competitor_monitor",
    "content_intelligence",
    "csv_import",
    "experiment_sweep",
    "ga4_sync",
    "geo_aeo_sync",
    "gsc_sync",
    "ingest_module",
    "metadata_generation",
    "opportunity_run",
    "site_crawl",
    "site_verify",
    "technical_audit",
]

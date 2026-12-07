"""Crawl orchestration: discovery, budgets, rate limiting and persistence."""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import utcnow
from ..models import CrawlRun, Page, PageLink, PageSnapshot, Site
from .extract import PageExtract, extract_page
from .netguard import BlockedRequestError, FetchResult, ResponseTooLargeError, safe_fetch
from .robots import RobotsFile, RobotsGroup, parse_robots, robots_url_for
from .sitemap import MAX_SITEMAP_DEPTH, MAX_SITEMAPS_PER_CRAWL, default_sitemap_candidates, parse_sitemap
from .urls import is_in_scope, looks_like_page, normalise_url, origin_of, try_normalise

log = logging.getLogger(__name__)

PERSIST_BATCH = 50


class RateLimiter:
    """Token bucket shared by all crawl threads for one host."""

    def __init__(self, requests_per_second: float) -> None:
        self.interval = 1.0 / max(requests_per_second, 0.05)
        self._lock = threading.Lock()
        self._next_at = 0.0

    def acquire(self) -> None:
        with self._lock:
            now = time.monotonic()
            wait = self._next_at - now
            if wait > 0:
                time.sleep(wait)
                now = time.monotonic()
            self._next_at = max(now, self._next_at) + self.interval


@dataclass(slots=True)
class CrawlTarget:
    url: str
    depth: int
    discovered_via: str


@dataclass(slots=True)
class FetchOutcome:
    target: CrawlTarget
    result: FetchResult | None = None
    extract: PageExtract | None = None
    error: str | None = None
    block_reason: str | None = None


@dataclass(slots=True)
class CrawlSummary:
    discovered: int = 0
    fetched: int = 0
    failed: int = 0
    blocked: int = 0
    sitemap_urls: int = 0
    sitemaps_read: int = 0
    robots_present: bool = False
    robots_blocked: int = 0
    issue_counts: dict[str, int] = field(default_factory=dict)
    cancelled: bool = False
    notes: list[str] = field(default_factory=list)


class CrawlCancelled(Exception):
    pass


def _bounded(value: int | None, default: int, cap: int) -> int:
    chosen = default if value is None else value
    return max(1, min(int(chosen), cap))


def fetch_robots(origin: str, *, client: httpx.Client | None = None, user_agent: str) -> RobotsFile:
    url = robots_url_for(origin)
    try:
        result = safe_fetch(url, client=client, user_agent=user_agent, max_bytes=500_000, accept="text/plain,*/*")
    except (BlockedRequestError, ResponseTooLargeError, httpx.HTTPError) as exc:
        log.info("robots.txt unavailable for %s: %s", origin, exc)
        return RobotsFile(exists=False, parse_error=str(exc))
    if result.status_code == 404 or result.status_code == 410:
        return RobotsFile(exists=False, fetch_status=result.status_code)
    if result.status_code >= 500:
        # Google treats persistent 5xx as "disallow all"; so do we.
        return RobotsFile(exists=False, fetch_status=result.status_code, fail_closed=True)
    if result.status_code >= 400:
        return RobotsFile(exists=False, fetch_status=result.status_code)
    return parse_robots(result.text, status_code=result.status_code, raw_bytes=len(result.body))


def discover_sitemap_urls(
    site_prefix: str,
    robots: RobotsFile,
    *,
    client: httpx.Client | None = None,
    user_agent: str,
    limit: int,
) -> tuple[list[str], int, list[str]]:
    """Return ``(in_scope_urls, sitemaps_read, notes)``."""
    origin = origin_of(site_prefix)
    queue: deque[tuple[str, int]] = deque()
    seen_sitemaps: set[str] = set()
    for candidate in list(robots.sitemaps) + default_sitemap_candidates(origin):
        normalised = try_normalise(candidate)
        if normalised and normalised not in seen_sitemaps:
            seen_sitemaps.add(normalised)
            queue.append((normalised, 0))

    found: list[str] = []
    seen_urls: set[str] = set()
    notes: list[str] = []
    read = 0
    while queue and read < MAX_SITEMAPS_PER_CRAWL and len(found) < limit:
        sitemap_url, depth = queue.popleft()
        if depth > MAX_SITEMAP_DEPTH:
            notes.append(f"sitemap nesting beyond depth {MAX_SITEMAP_DEPTH} ignored")
            continue
        try:
            result = safe_fetch(
                sitemap_url, client=client, user_agent=user_agent,
                max_bytes=get_settings().crawl_max_response_bytes,
                accept="application/xml,text/xml,text/plain;q=0.9,*/*;q=0.5",
            )
        except (BlockedRequestError, ResponseTooLargeError, httpx.HTTPError) as exc:
            notes.append(f"sitemap {sitemap_url} unavailable: {type(exc).__name__}")
            continue
        if result.status_code != 200 or not result.body:
            continue
        read += 1
        parsed = parse_sitemap(result.body, url=sitemap_url, content_type=result.content_type)
        if parsed.error:
            notes.append(f"sitemap {sitemap_url}: {parsed.error}")
            continue
        for child in parsed.child_sitemaps:
            normalised = try_normalise(child)
            if normalised and normalised not in seen_sitemaps:
                seen_sitemaps.add(normalised)
                queue.append((normalised, depth + 1))
        for entry in parsed.entries:
            normalised = try_normalise(entry.url)
            if not normalised or normalised in seen_urls:
                continue
            if not is_in_scope(normalised, site_prefix):
                continue
            seen_urls.add(normalised)
            found.append(normalised)
            if len(found) >= limit:
                notes.append("sitemap URL budget reached")
                break
    return found, read, notes


def _fetch_one(
    target: CrawlTarget,
    *,
    site_prefix: str,
    limiter: RateLimiter,
    client: httpx.Client | None,
    user_agent: str,
    robots: RobotsFile,
    allow_http: bool,
) -> FetchOutcome:
    if not robots.can_fetch(user_agent, target.url):
        return FetchOutcome(target=target, block_reason="robots_disallow")
    limiter.acquire()
    try:
        result = safe_fetch(target.url, client=client, user_agent=user_agent, allow_http=allow_http)
    except BlockedRequestError as exc:
        return FetchOutcome(target=target, block_reason=exc.reason, error=str(exc))
    except ResponseTooLargeError as exc:
        return FetchOutcome(target=target, error=str(exc), block_reason="response_too_large")
    except httpx.HTTPError as exc:
        return FetchOutcome(target=target, error=f"{type(exc).__name__}: {exc}")
    except Exception as exc:  # noqa: BLE001 - never let one page kill the crawl
        return FetchOutcome(target=target, error=f"{type(exc).__name__}: {exc}")

    extract = None
    if result.is_html or (result.status_code == 200 and not result.content_type):
        extract = extract_page(
            result.text,
            final_url=result.final_url,
            url_prefix=site_prefix,
            status_code=result.status_code,
            headers=result.headers,
            truncated=result.truncated,
        )
    return FetchOutcome(target=target, result=result, extract=extract)


def run_crawl(
    session: Session,
    *,
    site: Site,
    crawl_run: CrawlRun,
    client: httpx.Client | None = None,
    cancel_check: Callable[[], bool] | None = None,
    progress: Callable[[float, str], None] | None = None,
) -> CrawlSummary:
    """Execute one crawl run against an authorised, verified site."""
    settings = get_settings()
    summary = CrawlSummary()
    user_agent = settings.crawl_user_agent
    site_prefix = site.url_prefix
    allow_http = site_prefix.startswith("http://")
    max_pages = _bounded(crawl_run.max_pages, settings.crawl_max_pages, settings.crawl_max_pages_cap)
    max_depth = _bounded(crawl_run.max_depth, settings.crawl_max_depth, 20)
    rps = min(max(crawl_run.requests_per_second or settings.crawl_requests_per_second, 0.1), 10.0)
    limiter = RateLimiter(rps)
    concurrency = max(1, min(settings.crawl_concurrency, 4))

    def cancelled() -> bool:
        return bool(cancel_check and cancel_check())

    def report(fraction: float, message: str) -> None:
        if progress:
            progress(max(0.0, min(1.0, fraction)), message)

    report(0.02, "Reading robots.txt")
    robots = fetch_robots(origin_of(site_prefix), client=client, user_agent=user_agent)
    summary.robots_present = robots.exists
    crawl_run.robots_respected = True
    if robots.fail_closed:
        summary.notes.append("robots.txt returned a server error; crawl aborted (fail closed)")
        summary.cancelled = False
        return summary
    delay = robots.crawl_delay(user_agent)
    if delay and delay > limiter.interval:
        limiter.interval = min(delay, 30.0)
        summary.notes.append(f"honouring robots.txt crawl-delay of {delay}s")

    report(0.06, "Discovering sitemaps")
    sitemap_urls, sitemaps_read, notes = discover_sitemap_urls(
        site_prefix, robots, client=client, user_agent=user_agent, limit=max_pages
    )
    summary.sitemap_urls = len(sitemap_urls)
    summary.sitemaps_read = sitemaps_read
    summary.notes.extend(notes)

    frontier: deque[CrawlTarget] = deque()
    enqueued: set[str] = set()

    def enqueue(url: str, depth: int, via: str) -> None:
        if len(enqueued) >= max_pages or depth > max_depth:
            return
        normalised = try_normalise(url)
        if not normalised or normalised in enqueued:
            return
        if not is_in_scope(normalised, site_prefix):
            return
        if not looks_like_page(normalised):
            return
        enqueued.add(normalised)
        frontier.append(CrawlTarget(url=normalised, depth=depth, discovered_via=via))

    enqueue(normalise_url(site_prefix), 0, "seed")
    for url in sitemap_urls:
        enqueue(url, 1, "sitemap")
    summary.discovered = len(enqueued)

    issue_counter: Counter[str] = Counter()
    pending: list[FetchOutcome] = []
    existing_pages = _load_page_index(session, site)
    processed = 0

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="rankseo-crawl") as pool:
        while frontier and processed < max_pages:
            if cancelled():
                summary.cancelled = True
                break
            batch = [frontier.popleft() for _ in range(min(concurrency, len(frontier), max_pages - processed))]
            futures = [
                pool.submit(
                    _fetch_one,
                    target,
                    site_prefix=site_prefix,
                    limiter=limiter,
                    client=client,
                    user_agent=user_agent,
                    robots=robots,
                    allow_http=allow_http,
                )
                for target in batch
            ]
            for future in futures:
                outcome = future.result()
                processed += 1
                if outcome.block_reason:
                    summary.blocked += 1
                    if outcome.block_reason == "robots_disallow":
                        summary.robots_blocked += 1
                elif outcome.error:
                    summary.failed += 1
                else:
                    summary.fetched += 1
                if outcome.extract:
                    issue_counter.update(outcome.extract.issues)
                    for link in outcome.extract.links:
                        if link.is_internal and not (link.rel and "nofollow" in link.rel):
                            enqueue(link.url, outcome.target.depth + 1, "internal_link")
                pending.append(outcome)
            summary.discovered = len(enqueued)
            if len(pending) >= PERSIST_BATCH:
                _persist(session, site, crawl_run, pending, existing_pages)
                pending.clear()
            report(
                0.1 + 0.85 * (processed / max(max_pages, 1)),
                f"Crawled {processed} of up to {max_pages} pages",
            )
            _update_counters(session, crawl_run, summary)

    if pending:
        _persist(session, site, crawl_run, pending, existing_pages)
    summary.issue_counts = dict(issue_counter.most_common(40))
    _recompute_inbound_links(session, site, crawl_run)
    _mark_missing_pages(session, site, crawl_run, enqueued)
    report(1.0, "Crawl complete")
    return summary


def _load_page_index(session: Session, site: Site) -> dict[str, str]:
    rows = session.execute(
        select(Page.url, Page.id).where(Page.site_id == site.id, Page.workspace_id == site.workspace_id)
    ).all()
    return {url: page_id for url, page_id in rows}


def _update_counters(session: Session, crawl_run: CrawlRun, summary: CrawlSummary) -> None:
    crawl_run.pages_discovered = summary.discovered
    crawl_run.pages_fetched = summary.fetched
    crawl_run.pages_failed = summary.failed
    crawl_run.pages_blocked = summary.blocked
    session.flush()


def _persist(
    session: Session,
    site: Site,
    crawl_run: CrawlRun,
    outcomes: list[FetchOutcome],
    page_index: dict[str, str],
) -> None:
    now = utcnow()
    for outcome in outcomes:
        url = outcome.target.url
        page_id = page_index.get(url)
        page = None
        if page_id:
            page = session.get(Page, page_id)
        if page is None:
            page = Page(
                workspace_id=site.workspace_id,
                site_id=site.id,
                url=url,
                url_path=_path_of(url),
                first_seen_at=now,
                discovered_via=outcome.target.discovered_via,
                depth=outcome.target.depth,
            )
            session.add(page)
            session.flush()
            page_index[url] = page.id

        page.last_crawled_at = now
        page.last_crawl_run_id = crawl_run.id
        page.is_active = True
        page.data_source = crawl_run.data_source
        page.depth = min(page.depth, outcome.target.depth) if page.depth else outcome.target.depth

        if outcome.block_reason:
            page.crawl_eligible = False
            page.crawl_block_reason = outcome.block_reason
            page.issues = sorted(set((page.issues or []) + [f"blocked_{outcome.block_reason}"]))
            page.inferred_indexable = None
            page.indexability_reasons = [f"not_crawled_{outcome.block_reason}"]
            _add_snapshot(session, site, crawl_run, page, None, None, now, error=outcome.error)
            continue

        page.crawl_eligible = True
        page.crawl_block_reason = None
        result = outcome.result
        if result is None:
            page.status_code = None
            page.issues = sorted(set((page.issues or []) + ["fetch_failed"]))
            page.indexability_reasons = ["fetch_failed"]
            page.inferred_indexable = None
            _add_snapshot(session, site, crawl_run, page, None, None, now, error=outcome.error)
            continue

        page.status_code = result.status_code
        page.response_time_ms = result.elapsed_ms
        page.final_url = result.final_url
        page.content_type = result.content_type or None
        page.redirect_chain = result.redirect_chain
        if result.redirect_chain:
            page.issues = sorted(set((page.issues or []) + ["redirected"]))

        if outcome.extract is not None:
            for key, value in outcome.extract.as_page_fields().items():
                setattr(page, key, value)
        else:
            page.inferred_indexable = None
            page.indexability_reasons = ["non_html_response"]
            page.issues = sorted(set(["non_html_response"]))

        # Google index status is never inferred from our own crawl.
        page.google_index_status = page.google_index_status or "unknown"
        _add_snapshot(session, site, crawl_run, page, result, outcome.extract, now)

        if outcome.extract is not None:
            _replace_links(session, site, crawl_run, page, outcome.extract, page_index)
    session.flush()


def _path_of(url: str) -> str:
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def _add_snapshot(
    session: Session,
    site: Site,
    crawl_run: CrawlRun,
    page: Page,
    result: FetchResult | None,
    extract: PageExtract | None,
    captured_at: datetime,
    *,
    error: str | None = None,
) -> None:
    existing = session.execute(
        select(PageSnapshot.id).where(
            PageSnapshot.page_id == page.id, PageSnapshot.crawl_run_id == crawl_run.id
        )
    ).scalar_one_or_none()
    if existing:
        return
    snapshot = PageSnapshot(
        workspace_id=site.workspace_id,
        site_id=site.id,
        page_id=page.id,
        crawl_run_id=crawl_run.id,
        captured_at=captured_at,
        status_code=result.status_code if result else None,
        response_time_ms=result.elapsed_ms if result else None,
        final_url=result.final_url if result else None,
        redirect_chain=result.redirect_chain if result else [],
        data_source=crawl_run.data_source,
    )
    if extract is not None:
        snapshot.title = extract.title
        snapshot.meta_description = extract.meta_description
        snapshot.h1 = extract.h1
        snapshot.canonical_url = extract.canonical_url
        snapshot.robots_meta = extract.robots_meta
        snapshot.x_robots_tag = extract.x_robots_tag
        snapshot.word_count = extract.word_count
        snapshot.content_fingerprint = extract.content_fingerprint
        snapshot.headings = extract.headings
        snapshot.hreflang = extract.hreflang
        snapshot.json_ld_types = extract.json_ld_types
        snapshot.json_ld_valid = extract.json_ld_valid
        snapshot.issues = extract.issues
        snapshot.inferred_indexable = extract.inferred_indexable
        snapshot.indexability_reasons = extract.indexability_reasons
        snapshot.visible_text_excerpt = extract.visible_text_excerpt
        snapshot.html_byte_size = extract.html_byte_size
        snapshot.images_missing_alt_count = extract.images_missing_alt_count
        snapshot.mixed_content_count = extract.mixed_content_count
    elif error:
        snapshot.issues = ["fetch_failed"]
        snapshot.indexability_reasons = [error[:200]]
    session.add(snapshot)


def _replace_links(
    session: Session,
    site: Site,
    crawl_run: CrawlRun,
    page: Page,
    extract: PageExtract,
    page_index: dict[str, str],
) -> None:
    seen: set[str] = set()
    for link in extract.links:
        if link.url in seen:
            continue
        seen.add(link.url)
        session.add(
            PageLink(
                workspace_id=site.workspace_id,
                site_id=site.id,
                crawl_run_id=crawl_run.id,
                from_page_id=page.id,
                to_url=link.url[:2048],
                to_page_id=page_index.get(link.url),
                anchor_text=link.anchor_text,
                rel=link.rel,
                is_internal=link.is_internal,
            )
        )


def _recompute_inbound_links(session: Session, site: Site, crawl_run: CrawlRun) -> None:
    from sqlalchemy import func

    counts = session.execute(
        select(PageLink.to_url, func.count(PageLink.id))
        .where(
            PageLink.site_id == site.id,
            PageLink.workspace_id == site.workspace_id,
            PageLink.crawl_run_id == crawl_run.id,
            PageLink.is_internal.is_(True),
        )
        .group_by(PageLink.to_url)
    ).all()
    if not counts:
        return
    by_url = dict(counts)
    pages = session.execute(
        select(Page).where(Page.site_id == site.id, Page.workspace_id == site.workspace_id)
    ).scalars()
    for page in pages:
        page.inbound_internal_links = int(by_url.get(page.url, 0))
    session.flush()


def _mark_missing_pages(session: Session, site: Site, crawl_run: CrawlRun, seen_urls: set[str]) -> None:
    """Pages previously known but not seen in this run stay in the inventory, flagged inactive."""
    if not seen_urls:
        return
    session.execute(
        update(Page)
        .where(
            Page.site_id == site.id,
            Page.workspace_id == site.workspace_id,
            Page.url.not_in(list(seen_urls)[:900]) if len(seen_urls) <= 900 else Page.id.is_(None),
            Page.last_crawl_run_id != crawl_run.id,
        )
        .values(is_active=False)
    )
    session.flush()


def crawl_duration_seconds(crawl_run: CrawlRun) -> float | None:
    if not crawl_run.finished_at:
        return None
    start = crawl_run.started_at or crawl_run.finished_at
    return (crawl_run.finished_at - start).total_seconds()


__all__ = [
    "CrawlCancelled",
    "CrawlSummary",
    "CrawlTarget",
    "RateLimiter",
    "RobotsGroup",
    "crawl_duration_seconds",
    "discover_sitemap_urls",
    "fetch_robots",
    "run_crawl",
    "timezone",
]

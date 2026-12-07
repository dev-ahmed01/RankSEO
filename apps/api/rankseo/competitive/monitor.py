"""Phase 9.1/9.2: bounded, SSRF-protected competitor monitoring.

Reuses the exact same fetch path the site crawler uses
(``crawl.netguard.safe_fetch``, ``crawl.crawler.fetch_robots``,
``crawl.extract.extract_page``) for every competitor request - CLAUDE.md
is explicit that "local integration fixtures must not weaken production
controls" and "apply the existing SSRF protections to all competitor
crawling", so this module does not implement its own fetch logic at all.

Only explicitly registered, publicly-accessible URLs are ever fetched
(``CompetitorDomain.monitoring_scope``, capped at ``MAX_MONITORED_URLS``).
Nothing here bypasses authentication, a CAPTCHA, or an access control -
``safe_fetch`` has no such capability to begin with.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..crawl.crawler import fetch_robots
from ..crawl.extract import extract_page
from ..crawl.netguard import BlockedRequestError, ResponseTooLargeError, safe_fetch
from ..crawl.urls import resolve_link
from ..db import utcnow
from ..models import CompetitorDomain, CompetitorPageSnapshot

MAX_MONITORED_URLS = 20


@dataclass(slots=True)
class MonitorOutcome:
    fetched: int
    blocked: int
    changed: int
    errors: list[str]


def monitor_competitor(session: Session, *, competitor: CompetitorDomain, client: httpx.Client | None = None) -> MonitorOutcome:
    """``client`` is only injected by tests (a ``MockTransport``, the same
    pattern ``crawl.crawler.run_crawl`` uses) - the SSRF checks inside
    ``safe_fetch`` run identically either way."""
    settings = get_settings()
    urls = list(competitor.monitoring_scope or [])[:MAX_MONITORED_URLS]
    if not urls:
        return MonitorOutcome(fetched=0, blocked=0, changed=0, errors=["no monitoring_scope configured"])

    origin = f"https://{competitor.domain}"
    user_agent = settings.crawl_user_agent
    owns_client = client is None
    http = client or httpx.Client(follow_redirects=False, trust_env=False)
    try:
        robots = fetch_robots(origin, client=http, user_agent=user_agent)
        fetched = blocked = changed = 0
        errors: list[str] = []
        for raw_url in urls:
            url = resolve_link(origin, raw_url)
            if not url:
                errors.append(f"{raw_url}: invalid URL")
                continue
            if not robots.can_fetch(user_agent, url):
                blocked += 1
                _record_snapshot(session, competitor, url, status_code=None, extract=None, error="robots_disallow")
                continue
            try:
                result = safe_fetch(url, client=http, user_agent=user_agent, allow_http=False)
            except (BlockedRequestError, ResponseTooLargeError) as exc:
                blocked += 1
                errors.append(f"{url}: {exc}")
                continue
            except httpx.HTTPError as exc:
                errors.append(f"{url}: {type(exc).__name__}: {exc}")
                continue
            extract = (
                extract_page(result.text, final_url=result.final_url, url_prefix=origin, status_code=result.status_code, headers=result.headers)
                if result.is_html else None
            )
            snapshot, is_change = _record_snapshot(session, competitor, url, status_code=result.status_code, extract=extract, error=None)
            fetched += 1
            if is_change:
                changed += 1
    finally:
        if owns_client:
            http.close()

    competitor.last_monitored_at = utcnow()
    session.flush()
    return MonitorOutcome(fetched=fetched, blocked=blocked, changed=changed, errors=errors)


def _record_snapshot(session, competitor: CompetitorDomain, url: str, *, status_code, extract, error):
    fingerprint = extract.content_fingerprint if extract else None
    previous = session.execute(
        select(CompetitorPageSnapshot)
        .where(CompetitorPageSnapshot.competitor_id == competitor.id, CompetitorPageSnapshot.url == url)
        .order_by(CompetitorPageSnapshot.fetched_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    is_change = previous is None or (fingerprint is not None and previous.content_fingerprint != fingerprint)
    snapshot = CompetitorPageSnapshot(
        workspace_id=competitor.workspace_id,
        site_id=competitor.site_id,
        competitor_id=competitor.id,
        url=url,
        status_code=status_code,
        title=extract.title if extract else None,
        meta_description=extract.meta_description if extract else None,
        headings=extract.headings if extract else {},
        json_ld_types=extract.json_ld_types if extract else [],
        word_count=extract.word_count if extract else None,
        content_fingerprint=fingerprint,
        changed_from_previous=is_change,
        error=error,
    )
    session.add(snapshot)
    session.flush()
    return snapshot, is_change

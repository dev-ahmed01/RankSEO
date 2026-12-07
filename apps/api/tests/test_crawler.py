"""End-to-end crawl against an in-memory fixture website.

The fixture is served through an ``httpx.MockTransport``, but every request
still goes through ``safe_fetch``, so robots handling, scope enforcement,
budgets and the SSRF controls are all exercised as in production.
"""

from __future__ import annotations

import socket

import httpx
import pytest
from sqlalchemy import func, select

from rankseo.crawl.crawler import discover_sitemap_urls, fetch_robots, run_crawl
from rankseo.models import CrawlRun, Page, PageLink, PageSnapshot, Site, Workspace

ORIGIN = "https://fixture.rankseo.test"
PREFIX = f"{ORIGIN}/"

ROBOTS = """User-agent: *
Disallow: /private/
Allow: /

Sitemap: https://fixture.rankseo.test/sitemap.xml
"""

SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://fixture.rankseo.test/</loc></url>
  <url><loc>https://fixture.rankseo.test/manchester</loc></url>
  <url><loc>https://fixture.rankseo.test/leeds</loc></url>
  <url><loc>https://elsewhere.test/off-site</loc></url>
</urlset>"""


def _page(title: str | None, description: str | None, body: str, links: list[str], extra_head: str = "") -> str:
    head = f"<title>{title}</title>" if title else ""
    if description:
        head += f'<meta name="description" content="{description}">'
    anchors = "".join(f'<a href="{href}">{href}</a>' for href in links)
    return (
        "<!doctype html><html lang='en-GB'><head><meta charset='utf-8'>"
        f"{head}{extra_head}</head><body><main><h1>{title or 'Untitled'}</h1>"
        f"<p>{body}</p></main><nav-links>{anchors}</nav-links></body></html>"
    ).replace("<nav-links>", "<div>").replace("</nav-links>", "</div>")


PAGES: dict[str, tuple[int, str, dict[str, str]]] = {
    "/": (
        200,
        _page(
            "Fixture Home | Student Accommodation",
            "Purpose-built student accommodation in Manchester and Leeds with all bills included.",
            "Welcome to the fixture site. " * 40,
            ["/manchester", "/leeds", "/private/secret", "/assets/logo.png", "https://elsewhere.test/x", "/gone"],
        ),
        {},
    ),
    "/manchester": (
        200,
        _page(
            "Student Accommodation Manchester | Fixture",
            "En suite rooms and studios in Manchester with bills included and 24/7 support available.",
            "Manchester student accommodation details. " * 40,
            ["/", "/leeds", "/manchester/studios"],
            '<link rel="canonical" href="https://fixture.rankseo.test/manchester">',
        ),
        {},
    ),
    "/leeds": (
        200,
        _page(
            "Leeds",
            None,
            "Short.",
            ["/"],
        ),
        {},
    ),
    "/manchester/studios": (
        200,
        _page(
            "Student Studios Manchester | Fixture",
            "Self-contained student studios in Manchester with private kitchens and bathrooms included.",
            "Studios in Manchester. " * 40,
            ["/manchester"],
            '<meta name="robots" content="noindex">',
        ),
        {},
    ),
    "/noindex-header": (
        200,
        _page("Header noindex", "A page blocked by the X-Robots-Tag header only.", "Body. " * 40, ["/"]),
        {"x-robots-tag": "noindex"},
    ),
    "/private/secret": (200, _page("Secret", "Secret page.", "Secret. " * 40, []), {}),
    "/gone": (404, "<html><head><title>Not found</title></head><body>Gone</body></html>", {}),
    "/redirect-me": (301, "", {"location": "https://fixture.rankseo.test/manchester"}),
}


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    """Resolve the fixture host to a public address so the SSRF guard passes."""

    def fake_getaddrinfo(host, port, *args, **kwargs):
        if host in ("fixture.rankseo.test", "elsewhere.test"):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        raise socket.gaierror(f"unexpected host {host}")

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)


@pytest.fixture()
def transport_log() -> list[str]:
    return []


@pytest.fixture()
def client(transport_log):
    def handler(request: httpx.Request) -> httpx.Response:
        host = request.headers.get("host", "")
        path = request.url.path
        transport_log.append(f"{host}{path}")
        if host.startswith("elsewhere.test"):
            return httpx.Response(200, text="<html><title>Off site</title></html>")
        if path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS, headers={"content-type": "text/plain"})
        if path == "/sitemap.xml":
            return httpx.Response(200, text=SITEMAP, headers={"content-type": "application/xml"})
        if path in ("/sitemap_index.xml", "/sitemap-index.xml"):
            return httpx.Response(404, text="not found")
        if path.startswith("/assets/"):
            return httpx.Response(200, content=b"\x89PNG", headers={"content-type": "image/png"})
        entry = PAGES.get(path)
        if entry is None:
            return httpx.Response(404, text="<html><title>404</title></html>")
        status, body, headers = entry
        merged = {"content-type": "text/html; charset=utf-8", **headers}
        return httpx.Response(status, text=body, headers=merged)

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False) as http:
        yield http


@pytest.fixture()
def site(session) -> Site:
    workspace = Workspace(name="Crawl fixture", slug="crawl-fixture", kind="demo")
    session.add(workspace)
    session.flush()
    site = Site(
        workspace_id=workspace.id,
        name="Fixture site",
        origin=ORIGIN,
        url_prefix=PREFIX,
        property_key=PREFIX,
        is_fixture_origin=True,
        is_verified=True,
        authorisation_confirmed=True,
    )
    session.add(site)
    session.commit()
    return site


@pytest.fixture()
def crawl_run(session, site) -> CrawlRun:
    run = CrawlRun(
        workspace_id=site.workspace_id,
        site_id=site.id,
        status="running",
        trigger="test",
        max_pages=50,
        max_depth=4,
        requests_per_second=10.0,
    )
    session.add(run)
    session.commit()
    return run


# --------------------------------------------------------------- discovery
def test_robots_is_fetched_and_parsed(client):
    robots = fetch_robots(ORIGIN, client=client, user_agent="RankSEOBot/0.1")
    assert robots.exists is True
    assert robots.sitemaps == ["https://fixture.rankseo.test/sitemap.xml"]
    assert robots.can_fetch("RankSEOBot/0.1", f"{ORIGIN}/private/secret") is False


def test_sitemap_discovery_filters_out_of_scope_urls(client):
    urls, read, _notes = discover_sitemap_urls(
        PREFIX,
        fetch_robots(ORIGIN, client=client, user_agent="RankSEOBot/0.1"),
        client=client,
        user_agent="RankSEOBot/0.1",
        limit=100,
    )
    assert read >= 1
    assert "https://elsewhere.test/off-site" not in urls
    assert f"{ORIGIN}/manchester" in urls


# ------------------------------------------------------------------- crawl
def test_full_crawl_persists_pages_snapshots_and_links(session, site, crawl_run, client):
    summary = run_crawl(session, site=site, crawl_run=crawl_run, client=client)
    session.commit()

    assert summary.fetched >= 4
    assert summary.robots_present is True

    pages = {
        page.url: page
        for page in session.execute(select(Page).where(Page.site_id == site.id)).scalars()
    }
    assert f"{ORIGIN}/" in pages
    assert f"{ORIGIN}/manchester" in pages
    assert f"{ORIGIN}/leeds" in pages

    home = pages[f"{ORIGIN}/"]
    assert home.status_code == 200
    assert home.title == "Fixture Home | Student Accommodation"
    assert home.meta_description.startswith("Purpose-built")
    assert home.word_count > 150
    assert home.content_fingerprint

    snapshots = session.execute(
        select(func.count(PageSnapshot.id)).where(PageSnapshot.crawl_run_id == crawl_run.id)
    ).scalar_one()
    assert snapshots == len(pages), "one immutable snapshot per page per run"

    links = session.execute(
        select(func.count(PageLink.id)).where(PageLink.crawl_run_id == crawl_run.id)
    ).scalar_one()
    assert links > 0
    external = session.execute(
        select(PageLink).where(
            PageLink.crawl_run_id == crawl_run.id, PageLink.is_internal.is_(False)
        )
    ).scalars().first()
    assert external is not None and "elsewhere.test" in external.to_url


def test_robots_disallowed_paths_are_never_requested(session, site, crawl_run, client, transport_log):
    run_crawl(session, site=site, crawl_run=crawl_run, client=client)
    session.commit()
    assert not any("/private/" in entry for entry in transport_log), transport_log
    blocked = session.execute(
        select(Page).where(Page.site_id == site.id, Page.url == f"{ORIGIN}/private/secret")
    ).scalar_one_or_none()
    if blocked is not None:
        assert blocked.crawl_eligible is False
        assert blocked.crawl_block_reason == "robots_disallow"


def test_out_of_scope_urls_are_never_fetched_as_pages(session, site, crawl_run, client, transport_log):
    run_crawl(session, site=site, crawl_run=crawl_run, client=client)
    session.commit()
    off_site = [e for e in transport_log if e.startswith("elsewhere.test")]
    assert off_site == [], "an external link must not be crawled"
    assert (
        session.execute(
            select(Page).where(Page.site_id == site.id, Page.url.like("%elsewhere.test%"))
        ).scalars().first()
        is None
    )


def test_non_html_assets_are_skipped(session, site, crawl_run, client, transport_log):
    run_crawl(session, site=site, crawl_run=crawl_run, client=client)
    session.commit()
    assert not any("/assets/" in entry for entry in transport_log)


def test_page_budget_is_respected(session, site, client):
    run = CrawlRun(
        workspace_id=site.workspace_id,
        site_id=site.id,
        status="running",
        trigger="test",
        max_pages=2,
        max_depth=4,
        requests_per_second=10.0,
    )
    session.add(run)
    session.commit()
    run_crawl(session, site=site, crawl_run=run, client=client)
    session.commit()
    count = session.execute(
        select(func.count(Page.id)).where(Page.site_id == site.id)
    ).scalar_one()
    assert count <= 2


def test_cancellation_stops_the_crawl(session, site, crawl_run, client):
    summary = run_crawl(session, site=site, crawl_run=crawl_run, client=client, cancel_check=lambda: True)
    session.commit()
    assert summary.cancelled is True
    assert summary.fetched <= 2


def test_progress_callback_reports_completion(session, site, crawl_run, client):
    seen: list[tuple[float, str]] = []
    run_crawl(
        session, site=site, crawl_run=crawl_run, client=client, progress=lambda f, m: seen.append((f, m))
    )
    assert seen
    assert seen[-1][0] == 1.0


def test_crawl_issues_are_detected(session, site, crawl_run, client):
    summary = run_crawl(session, site=site, crawl_run=crawl_run, client=client)
    session.commit()
    leeds = session.execute(
        select(Page).where(Page.site_id == site.id, Page.url == f"{ORIGIN}/leeds")
    ).scalar_one()
    assert "title_too_short" in leeds.issues
    assert "meta_description_missing" in leeds.issues
    assert "thin_content" in leeds.issues
    assert "title_too_short" in summary.issue_counts


def test_noindex_page_is_not_inferred_indexable(session, site, crawl_run, client):
    run_crawl(session, site=site, crawl_run=crawl_run, client=client)
    session.commit()
    studios = session.execute(
        select(Page).where(Page.site_id == site.id, Page.url == f"{ORIGIN}/manchester/studios")
    ).scalar_one()
    assert studios.inferred_indexable is False
    assert "robots_noindex_directive" in studios.indexability_reasons


def test_google_index_status_stays_unknown_after_a_successful_crawl(session, site, crawl_run, client):
    """A 200 response must never be recorded as 'indexed by Google'."""
    run_crawl(session, site=site, crawl_run=crawl_run, client=client)
    session.commit()
    statuses = {
        page.google_index_status
        for page in session.execute(select(Page).where(Page.site_id == site.id)).scalars()
    }
    assert statuses == {"unknown"}


def test_404_page_is_recorded_without_being_indexable(session, site, crawl_run, client):
    run_crawl(session, site=site, crawl_run=crawl_run, client=client)
    session.commit()
    gone = session.execute(
        select(Page).where(Page.site_id == site.id, Page.url == f"{ORIGIN}/gone")
    ).scalar_one_or_none()
    assert gone is not None
    assert gone.status_code == 404
    assert gone.inferred_indexable is False


def test_inbound_link_counts_are_computed(session, site, crawl_run, client):
    run_crawl(session, site=site, crawl_run=crawl_run, client=client)
    session.commit()
    manchester = session.execute(
        select(Page).where(Page.site_id == site.id, Page.url == f"{ORIGIN}/manchester")
    ).scalar_one()
    assert manchester.inbound_internal_links >= 1


def test_second_crawl_adds_a_snapshot_without_duplicating_the_page(session, site, crawl_run, client):
    run_crawl(session, site=site, crawl_run=crawl_run, client=client)
    session.commit()
    first_pages = session.execute(
        select(func.count(Page.id)).where(Page.site_id == site.id)
    ).scalar_one()

    second = CrawlRun(
        workspace_id=site.workspace_id,
        site_id=site.id,
        status="running",
        trigger="test",
        max_pages=50,
        max_depth=4,
        requests_per_second=10.0,
    )
    session.add(second)
    session.commit()
    run_crawl(session, site=site, crawl_run=second, client=client)
    session.commit()

    second_pages = session.execute(
        select(func.count(Page.id)).where(Page.site_id == site.id)
    ).scalar_one()
    assert second_pages == first_pages, "the inventory must be upserted, not duplicated"

    home = session.execute(
        select(Page).where(Page.site_id == site.id, Page.url == f"{ORIGIN}/")
    ).scalar_one()
    snapshot_count = session.execute(
        select(func.count(PageSnapshot.id)).where(PageSnapshot.page_id == home.id)
    ).scalar_one()
    assert snapshot_count == 2, "history is preserved across crawls"


def test_robots_server_error_aborts_the_crawl(session, site, crawl_run, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(503, text="unavailable")
        return httpx.Response(200, text="<html><title>Should not be fetched</title></html>")

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False) as http:
        summary = run_crawl(session, site=site, crawl_run=crawl_run, client=http)
    session.commit()
    assert summary.fetched == 0
    assert any("fail closed" in note for note in summary.notes)
    assert session.execute(select(func.count(Page.id)).where(Page.site_id == site.id)).scalar_one() == 0


def test_crawl_uses_the_identifiable_user_agent(session, site, crawl_run):
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("user-agent", ""))
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text="<html><title>Only page here</title></html>")

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False) as http:
        run_crawl(session, site=site, crawl_run=crawl_run, client=http)
    assert seen
    assert all("RankSEOBot" in agent for agent in seen)

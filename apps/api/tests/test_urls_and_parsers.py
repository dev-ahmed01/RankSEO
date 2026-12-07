"""URL normalisation, robots.txt, sitemap parsing and HTML extraction."""

from __future__ import annotations

import pytest

from rankseo.crawl.extract import extract_page
from rankseo.crawl.robots import parse_robots
from rankseo.crawl.sitemap import parse_sitemap
from rankseo.crawl.urls import (
    UrlError,
    build_url_prefix,
    is_in_scope,
    looks_like_page,
    normalise_url,
    resolve_link,
)

PREFIX = "https://example.test/"


# ------------------------------------------------------------------ URL rules
@pytest.mark.parametrize(
    "raw,expected",
    [
        ("HTTPS://Example.TEST/Path", "https://example.test/Path"),
        ("https://example.test", "https://example.test/"),
        ("https://example.test:443/a", "https://example.test/a"),
        ("http://example.test:80/a", "http://example.test/a"),
        ("https://example.test/a#section", "https://example.test/a"),
        ("https://example.test/a//b///c", "https://example.test/a/b/c"),
        ("https://example.test/a?utm_source=x&page=2", "https://example.test/a?page=2"),
        ("https://example.test/a?b=2&a=1", "https://example.test/a?a=1&b=2"),
        ("https://example.test/a?gclid=123", "https://example.test/a"),
    ],
)
def test_normalisation_is_conservative(raw, expected):
    assert normalise_url(raw) == expected


def test_significant_query_parameters_are_preserved():
    """Two URLs differing by a real parameter must stay distinct."""
    assert normalise_url("https://example.test/list?page=2") != normalise_url(
        "https://example.test/list?page=3"
    )
    assert normalise_url("https://example.test/p?id=7") == "https://example.test/p?id=7"


@pytest.mark.parametrize(
    "raw", ["", "javascript:alert(1)", "mailto:a@b.c", "https://user:pw@example.test/", "ftp://x/y"]
)
def test_unusable_urls_raise(raw):
    with pytest.raises(UrlError):
        normalise_url(raw)


@pytest.mark.parametrize(
    "href,expected",
    [
        ("/about", "https://example.test/about"),
        ("about", "https://example.test/dir/about"),
        ("../up", "https://example.test/up"),
        ("//example.test/proto", "https://example.test/proto"),
        ("#anchor", None),
        ("mailto:x@y.z", None),
        ("javascript:void(0)", None),
        ("tel:+441234", None),
        ("data:text/html,<b>x</b>", None),
    ],
)
def test_link_resolution(href, expected):
    assert resolve_link("https://example.test/dir/page", href) == expected


def test_scope_rules():
    assert is_in_scope("https://example.test/a", PREFIX)
    assert not is_in_scope("https://other.test/a", PREFIX)
    assert not is_in_scope("http://example.test/a", PREFIX), "scheme must match"
    deep = "https://example.test/uk/"
    assert is_in_scope("https://example.test/uk/leeds", deep)
    assert not is_in_scope("https://example.test/us/texas", deep)


def test_build_url_prefix_normalises_to_a_directory():
    assert build_url_prefix("https://example.test/uk/leeds") == "https://example.test/uk/"
    assert build_url_prefix("https://example.test") == "https://example.test/"


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://example.test/page", True),
        ("https://example.test/page.html", True),
        ("https://example.test/a.pdf", False),
        ("https://example.test/style.css", False),
        ("https://example.test/img.PNG", False),
        ("https://example.test/dir.with.dots/page", True),
    ],
)
def test_asset_filtering(url, expected):
    assert looks_like_page(url) is expected


# ----------------------------------------------------------------- robots.txt
ROBOTS = """
# comment
User-agent: *
Disallow: /admin/
Disallow: /*.json$
Allow: /admin/public/
Crawl-delay: 3

User-agent: RankSEOBot
Disallow: /private/
Allow: /

Sitemap: https://example.test/sitemap.xml
"""


def test_robots_group_selection_and_longest_match():
    robots = parse_robots(ROBOTS, status_code=200)
    assert robots.sitemaps == ["https://example.test/sitemap.xml"]
    # The named group applies to our agent, not the wildcard group.
    assert robots.can_fetch("RankSEOBot/0.1", "https://example.test/admin/secret") is True
    assert robots.can_fetch("RankSEOBot/0.1", "https://example.test/private/x") is False
    # Another agent falls back to the wildcard group.
    assert robots.can_fetch("SomeOtherBot", "https://example.test/admin/secret") is False
    assert robots.can_fetch("SomeOtherBot", "https://example.test/admin/public/a") is True
    assert robots.can_fetch("SomeOtherBot", "https://example.test/data.json") is False
    assert robots.crawl_delay("SomeOtherBot") == 3.0


def test_missing_robots_allows_everything():
    from rankseo.crawl.robots import RobotsFile

    robots = RobotsFile(exists=False)
    assert robots.can_fetch("RankSEOBot", "https://example.test/anything") is True


def test_server_error_robots_fails_closed():
    from rankseo.crawl.robots import RobotsFile

    robots = RobotsFile(exists=False, fetch_status=503, fail_closed=True)
    assert robots.can_fetch("RankSEOBot", "https://example.test/anything") is False


def test_empty_disallow_allows_all():
    robots = parse_robots("User-agent: *\nDisallow:", status_code=200)
    assert robots.can_fetch("AnyBot", "https://example.test/x") is True


# ------------------------------------------------------------------- sitemaps
URLSET = b"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.test/a</loc><lastmod>2026-01-02</lastmod></url>
  <url><loc>https://example.test/b</loc></url>
</urlset>"""

INDEX = b"""<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://example.test/sitemap-1.xml</loc></sitemap>
  <sitemap><loc>https://example.test/sitemap-2.xml</loc></sitemap>
</sitemapindex>"""

XXE = b"""<?xml version="1.0"?>
<!DOCTYPE urlset [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>&xxe;</loc></url>
</urlset>"""

BILLION_LAUGHS = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">]>
<urlset><url><loc>&lol2;</loc></url></urlset>"""


def test_urlset_parsing():
    result = parse_sitemap(URLSET, url="https://example.test/sitemap.xml")
    assert result.kind == "urlset"
    assert [entry.url for entry in result.entries] == [
        "https://example.test/a",
        "https://example.test/b",
    ]
    assert result.entries[0].lastmod == "2026-01-02"


def test_sitemap_index_parsing():
    result = parse_sitemap(INDEX)
    assert result.kind == "sitemapindex"
    assert len(result.child_sitemaps) == 2


def test_xxe_is_refused():
    result = parse_sitemap(XXE)
    assert result.kind == "unknown"
    assert result.error
    assert not result.entries


def test_entity_expansion_is_refused():
    result = parse_sitemap(BILLION_LAUGHS)
    assert result.kind == "unknown"
    assert result.error


def test_gzipped_sitemap_is_decompressed():
    import gzip

    payload = gzip.compress(URLSET)
    result = parse_sitemap(payload, url="https://example.test/sitemap.xml.gz")
    assert len(result.entries) == 2


def test_plain_text_sitemap():
    body = b"https://example.test/a\nhttps://example.test/b\nnot-a-url\n"
    result = parse_sitemap(body, url="https://example.test/sitemap.txt")
    assert len(result.entries) == 2


# ------------------------------------------------------------------ extraction
HTML = """<!doctype html>
<html lang="en-GB"><head>
<title>Student Accommodation Manchester | Northgate</title>
<meta name="description" content="En suite rooms and studios in Manchester with all bills included and 24/7 support. Book a viewing with our city team today.">
<link rel="canonical" href="https://example.test/manchester">
<link rel="alternate" hreflang="en-gb" href="https://example.test/manchester">
<meta name="robots" content="index,follow">
<script type="application/ld+json">{"@context":"https://schema.org","@type":"Organization","name":"Northgate"}</script>
</head><body>
<h1>Student accommodation in Manchester</h1>
<h2>What is included</h2>
<p>Our Manchester rooms include bills, broadband and contents insurance. """ + ("Extra content words here. " * 40) + """</p>
<a href="/leeds">Leeds</a>
<a href="/liverpool" rel="nofollow">Liverpool</a>
<a href="https://external.test/x">External</a>
<script>var tracking = 'should not appear';</script>
<style>.a{color:red}</style>
</body></html>"""


def test_extraction_captures_seo_signals():
    extract = extract_page(HTML, final_url="https://example.test/manchester", url_prefix=PREFIX)
    assert extract.title == "Student Accommodation Manchester | Northgate"
    assert extract.meta_description.startswith("En suite rooms")
    assert extract.h1 == "Student accommodation in Manchester"
    assert extract.canonical_url == "https://example.test/manchester"
    assert extract.is_canonical_self is True
    assert extract.robots_meta == "index,follow"
    assert extract.has_json_ld is True
    assert extract.json_ld_valid is True
    assert extract.json_ld_types == ["Organization"]
    assert extract.hreflang and extract.hreflang[0].startswith("en-gb|")
    assert extract.word_count > 150
    assert extract.content_fingerprint and len(extract.content_fingerprint) == 40
    assert "should not appear" not in (extract.visible_text_excerpt or "")
    assert "color:red" not in (extract.visible_text_excerpt or "")


def test_link_extraction_separates_internal_and_external():
    extract = extract_page(HTML, final_url="https://example.test/manchester", url_prefix=PREFIX)
    by_url = {link.url: link for link in extract.links}
    assert by_url["https://example.test/leeds"].is_internal is True
    assert by_url["https://external.test/x"].is_internal is False
    assert by_url["https://example.test/liverpool"].rel == "nofollow"
    assert extract.internal_link_count == 2


def test_http_200_never_means_indexed():
    extract = extract_page(HTML, final_url="https://example.test/manchester", url_prefix=PREFIX)
    assert extract.inferred_indexable is True
    assert "self_canonical_200_no_noindex" in extract.indexability_reasons
    # The extractor has no concept of Google's index; that stays unknown elsewhere.
    assert not hasattr(extract, "google_index_status")


def test_noindex_directive_blocks_inferred_indexability():
    html = HTML.replace('content="index,follow"', 'content="noindex, nofollow"')
    extract = extract_page(html, final_url="https://example.test/manchester", url_prefix=PREFIX)
    assert extract.inferred_indexable is False
    assert "robots_noindex_directive" in extract.indexability_reasons


def test_x_robots_tag_header_is_honoured():
    extract = extract_page(
        HTML,
        final_url="https://example.test/manchester",
        url_prefix=PREFIX,
        headers={"x-robots-tag": "noindex"},
    )
    assert extract.inferred_indexable is False
    assert "robots_noindex_directive" in extract.indexability_reasons


def test_canonical_elsewhere_is_flagged():
    html = HTML.replace(
        'rel="canonical" href="https://example.test/manchester"',
        'rel="canonical" href="https://example.test/other"',
    )
    extract = extract_page(html, final_url="https://example.test/manchester", url_prefix=PREFIX)
    assert extract.is_canonical_self is False
    assert "canonical_points_elsewhere" in extract.issues
    assert extract.inferred_indexable is False


def test_issue_detection_for_a_poor_page():
    html = "<html><head><title>Hi</title></head><body><p>short</p></body></html>"
    extract = extract_page(html, final_url="https://example.test/thin", url_prefix=PREFIX)
    assert "title_too_short" in extract.issues
    assert "meta_description_missing" in extract.issues
    assert "h1_missing" in extract.issues
    assert "thin_content" in extract.issues
    assert "canonical_missing" in extract.issues
    assert "no_internal_links" in extract.issues


def test_invalid_json_ld_is_reported_not_crashed():
    html = HTML.replace('{"@context":"https://schema.org","@type":"Organization","name":"Northgate"}', "{not json")
    extract = extract_page(html, final_url="https://example.test/x", url_prefix=PREFIX)
    assert extract.has_json_ld is True
    assert extract.json_ld_valid is False
    assert "json_ld_invalid" in extract.issues


def test_error_status_pages_are_not_inferred_indexable():
    extract = extract_page(HTML, final_url="https://example.test/gone", url_prefix=PREFIX, status_code=404)
    assert extract.inferred_indexable is False
    assert "http_status_404" in extract.indexability_reasons
    assert "client_error" in extract.issues

"""Sitemap and sitemap-index parsing.

XML is parsed with ``defusedxml``: entity expansion, external entities and DTDs
are rejected, so a hostile sitemap cannot read local files or exhaust memory.
"""

from __future__ import annotations

import gzip
from dataclasses import dataclass, field

from defusedxml import ElementTree as DefusedET
from defusedxml.common import DefusedXmlException

MAX_SITEMAP_BYTES = 52_428_800  # 50 MiB, the published sitemap limit
MAX_URLS_PER_SITEMAP = 50_000
MAX_SITEMAP_DEPTH = 3
MAX_SITEMAPS_PER_CRAWL = 100


@dataclass(slots=True)
class SitemapEntry:
    url: str
    lastmod: str | None = None
    priority: str | None = None
    changefreq: str | None = None


@dataclass(slots=True)
class SitemapResult:
    kind: str = "urlset"  # urlset | sitemapindex | unknown
    entries: list[SitemapEntry] = field(default_factory=list)
    child_sitemaps: list[str] = field(default_factory=list)
    error: str | None = None
    truncated: bool = False


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def maybe_gunzip(body: bytes, *, url: str = "", content_type: str = "") -> bytes:
    looks_gzipped = body[:2] == b"\x1f\x8b" or url.endswith(".gz") or "gzip" in content_type
    if not looks_gzipped:
        return body
    try:
        with gzip.GzipFile(fileobj=__import__("io").BytesIO(body)) as handle:
            out = bytearray()
            while True:
                chunk = handle.read(65536)
                if not chunk:
                    break
                out.extend(chunk)
                if len(out) > MAX_SITEMAP_BYTES:
                    raise ValueError("Decompressed sitemap exceeds the size limit")
            return bytes(out)
    except (OSError, EOFError, ValueError):
        return body


def parse_sitemap(body: bytes, *, url: str = "", content_type: str = "") -> SitemapResult:
    if len(body) > MAX_SITEMAP_BYTES:
        return SitemapResult(kind="unknown", error="sitemap exceeds size limit")
    payload = maybe_gunzip(body, url=url, content_type=content_type)
    if len(payload) > MAX_SITEMAP_BYTES:
        return SitemapResult(kind="unknown", error="decompressed sitemap exceeds size limit")

    stripped = payload.lstrip()
    if stripped and not stripped.startswith(b"<"):
        return _parse_text_sitemap(payload)

    try:
        root = DefusedET.fromstring(payload, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except DefusedXmlException:
        return SitemapResult(kind="unknown", error="sitemap contains disallowed XML constructs")
    except Exception as exc:  # noqa: BLE001 - any malformed XML
        return SitemapResult(kind="unknown", error=f"sitemap could not be parsed: {type(exc).__name__}")

    tag = _localname(root.tag)
    result = SitemapResult(kind="sitemapindex" if tag == "sitemapindex" else "urlset")
    if tag == "sitemapindex":
        for node in root:
            if _localname(node.tag) != "sitemap":
                continue
            loc = _child_text(node, "loc")
            if loc:
                result.child_sitemaps.append(loc)
            if len(result.child_sitemaps) >= MAX_SITEMAPS_PER_CRAWL:
                result.truncated = True
                break
        return result

    if tag != "urlset":
        result.kind = "unknown"
        result.error = f"unexpected sitemap root element <{tag}>"
        return result

    for node in root:
        if _localname(node.tag) != "url":
            continue
        loc = _child_text(node, "loc")
        if not loc:
            continue
        result.entries.append(
            SitemapEntry(
                url=loc,
                lastmod=_child_text(node, "lastmod"),
                priority=_child_text(node, "priority"),
                changefreq=_child_text(node, "changefreq"),
            )
        )
        if len(result.entries) >= MAX_URLS_PER_SITEMAP:
            result.truncated = True
            break
    return result


def _parse_text_sitemap(payload: bytes) -> SitemapResult:
    result = SitemapResult(kind="urlset")
    for line in payload.decode("utf-8", errors="replace").splitlines():
        candidate = line.strip()
        if candidate.startswith(("http://", "https://")):
            result.entries.append(SitemapEntry(url=candidate))
        if len(result.entries) >= MAX_URLS_PER_SITEMAP:
            result.truncated = True
            break
    return result


def _child_text(node, name: str) -> str | None:
    for child in node:
        if _localname(child.tag) == name and child.text:
            return child.text.strip()
    return None


def default_sitemap_candidates(origin: str) -> list[str]:
    base = origin.rstrip("/")
    return [f"{base}/sitemap.xml", f"{base}/sitemap_index.xml", f"{base}/sitemap-index.xml"]

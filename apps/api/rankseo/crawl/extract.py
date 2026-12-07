"""HTML extraction: on-page SEO signals, links, and indexability inference.

Indexability is reported in three clearly separate concepts:

``crawl_eligible``      our crawler was permitted to fetch the URL (scope + robots)
``inferred_indexable``  what the page's own signals imply — a heuristic, not truth
``google_index_status`` only ever set from an authoritative Google source

A page is never labelled indexed because it returned HTTP 200.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from bs4 import BeautifulSoup

from .urls import is_in_scope, resolve_link

MAX_TEXT_CHARS = 20_000
MAX_EXCERPT_CHARS = 4_000
MAX_LINKS_PER_PAGE = 500
TITLE_MIN, TITLE_MAX = 15, 60
DESC_MIN, DESC_MAX = 70, 160

_WS = re.compile(r"\s+")
_WORD = re.compile(r"[\w'’-]+", re.UNICODE)
NOINDEX = re.compile(r"\bnone\b|\bnoindex\b", re.IGNORECASE)
NOFOLLOW = re.compile(r"\bnone\b|\bnofollow\b", re.IGNORECASE)
DROP_TAGS = ("script", "style", "noscript", "template", "svg", "iframe", "nav", "footer", "header", "form")


@dataclass(slots=True)
class ExtractedLink:
    url: str
    anchor_text: str | None
    rel: str | None
    is_internal: bool


@dataclass(slots=True)
class PageExtract:
    title: str | None = None
    meta_description: str | None = None
    h1: str | None = None
    headings: dict[str, list[str]] = field(default_factory=dict)
    canonical_url: str | None = None
    robots_meta: str | None = None
    x_robots_tag: str | None = None
    hreflang: list[str] = field(default_factory=list)
    has_json_ld: bool = False
    json_ld_valid: bool | None = None
    json_ld_types: list[str] = field(default_factory=list)
    word_count: int = 0
    content_fingerprint: str | None = None
    visible_text_excerpt: str | None = None
    links: list[ExtractedLink] = field(default_factory=list)
    internal_link_count: int = 0
    issues: list[str] = field(default_factory=list)
    inferred_indexable: bool | None = None
    indexability_reasons: list[str] = field(default_factory=list)
    is_canonical_self: bool | None = None
    lang: str | None = None
    meta_robots_noindex: bool = False
    html_byte_size: int = 0
    images_missing_alt_count: int = 0
    mixed_content_count: int = 0

    def as_page_fields(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "meta_description": self.meta_description,
            "h1": self.h1,
            "headings": {k: v for k, v in self.headings.items()},
            "canonical_url": self.canonical_url,
            "robots_meta": self.robots_meta,
            "x_robots_tag": self.x_robots_tag,
            "hreflang": self.hreflang,
            "has_json_ld": self.has_json_ld,
            "json_ld_valid": self.json_ld_valid,
            "json_ld_types": self.json_ld_types,
            "word_count": self.word_count,
            "content_fingerprint": self.content_fingerprint,
            "visible_text_excerpt": self.visible_text_excerpt,
            "internal_link_count": self.internal_link_count,
            "issues": self.issues,
            "inferred_indexable": self.inferred_indexable,
            "indexability_reasons": self.indexability_reasons,
            "is_canonical_self": self.is_canonical_self,
            "html_byte_size": self.html_byte_size,
            "images_missing_alt_count": self.images_missing_alt_count,
            "mixed_content_count": self.mixed_content_count,
        }


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = _WS.sub(" ", value).strip()
    return cleaned or None


def extract_page(
    html: str,
    *,
    final_url: str,
    url_prefix: str,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
    truncated: bool = False,
) -> PageExtract:
    headers = headers or {}
    extract = PageExtract()
    extract.html_byte_size = len((html or "").encode("utf-8", errors="ignore"))
    soup = BeautifulSoup(html or "", "lxml")

    html_tag = soup.find("html")
    if html_tag is not None:
        extract.lang = _clean(html_tag.get("lang"))

    if soup.title and soup.title.string:
        extract.title = _clean(str(soup.title.string))

    for tag in soup.find_all("meta"):
        name = (tag.get("name") or tag.get("property") or "").strip().lower()
        content = tag.get("content")
        if not name or content is None:
            continue
        if name == "description" and extract.meta_description is None:
            extract.meta_description = _clean(content)
        elif name == "robots":
            extract.robots_meta = _clean(content)
        elif name == "googlebot" and not extract.robots_meta:
            extract.robots_meta = _clean(content)

    extract.x_robots_tag = _clean(headers.get("x-robots-tag"))

    for link in soup.find_all("link"):
        rel_values = {r.lower() for r in (link.get("rel") or [])}
        href = link.get("href")
        if not href:
            continue
        if "canonical" in rel_values and extract.canonical_url is None:
            extract.canonical_url = resolve_link(final_url, href)
        if "alternate" in rel_values and link.get("hreflang"):
            extract.hreflang.append(f"{link.get('hreflang').strip()}|{href.strip()}"[:300])

    headings: dict[str, list[str]] = {}
    for level in range(1, 7):
        tag_name = f"h{level}"
        values = [t for t in (_clean(node.get_text(" ")) for node in soup.find_all(tag_name)) if t]
        if values:
            headings[tag_name] = values[:20]
    extract.headings = headings
    if headings.get("h1"):
        extract.h1 = headings["h1"][0]

    # JSON-LD
    blocks = soup.find_all("script", attrs={"type": re.compile("^application/ld\\+json$", re.I)})
    if blocks:
        extract.has_json_ld = True
        all_valid = True
        types: list[str] = []
        for block in blocks:
            payload = block.string or block.get_text() or ""
            try:
                data = json.loads(payload)
            except (ValueError, TypeError):
                all_valid = False
                continue
            types.extend(_json_ld_types(data))
        extract.json_ld_valid = all_valid
        extract.json_ld_types = sorted({t for t in types if t})[:20]
        if not all_valid:
            extract.issues.append("json_ld_invalid")

    # Images missing meaningful alt text, and mixed-content resource refs
    # (an http:// resource loaded by an https:// page) — both deterministic,
    # bounded scans of already-parsed tags, no extra network or page cost.
    extract.images_missing_alt_count = sum(
        1 for img in soup.find_all("img") if not (img.get("alt") or "").strip()
    )
    if final_url.startswith("https://"):
        mixed = 0
        for tag_name, attr in (("img", "src"), ("script", "src"), ("link", "href"), ("iframe", "src")):
            for tag in soup.find_all(tag_name):
                value = (tag.get(attr) or "").strip()
                if value.lower().startswith("http://"):
                    mixed += 1
        extract.mixed_content_count = mixed

    # Visible text
    body = soup.body or soup
    for tag in body.find_all(DROP_TAGS):
        tag.decompose()
    text = _WS.sub(" ", body.get_text(" ", strip=True))[:MAX_TEXT_CHARS]
    words = _WORD.findall(text)
    extract.word_count = len(words)
    extract.visible_text_excerpt = text[:MAX_EXCERPT_CHARS] or None
    fingerprint_basis = " ".join(words).lower()
    extract.content_fingerprint = hashlib.sha256(fingerprint_basis.encode("utf-8")).hexdigest()[:40]

    # Links
    seen: set[str] = set()
    for anchor in body.find_all("a", href=True):
        resolved = resolve_link(final_url, anchor["href"])
        if not resolved or resolved in seen:
            continue
        seen.add(resolved)
        rel = anchor.get("rel")
        extract.links.append(
            ExtractedLink(
                url=resolved,
                anchor_text=(_clean(anchor.get_text(" ")) or "")[:500] or None,
                rel=" ".join(rel).lower()[:120] if rel else None,
                is_internal=is_in_scope(resolved, url_prefix),
            )
        )
        if len(extract.links) >= MAX_LINKS_PER_PAGE:
            extract.issues.append("link_extraction_truncated")
            break
    extract.internal_link_count = sum(1 for link in extract.links if link.is_internal)

    _apply_issue_rules(extract, status_code=status_code, final_url=final_url, truncated=truncated)
    _infer_indexability(extract, status_code=status_code, final_url=final_url)
    return extract


def _json_ld_types(data: Any, depth: int = 0) -> list[str]:
    if depth > 6:
        return []
    found: list[str] = []
    if isinstance(data, dict):
        value = data.get("@type")
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, list):
            found.extend(str(v) for v in value if isinstance(v, str))
        for key in ("@graph", "mainEntity", "itemListElement"):
            if key in data:
                found.extend(_json_ld_types(data[key], depth + 1))
    elif isinstance(data, list):
        for item in data[:50]:
            found.extend(_json_ld_types(item, depth + 1))
    return found


def _apply_issue_rules(extract: PageExtract, *, status_code: int, final_url: str, truncated: bool) -> None:
    issues = extract.issues
    if truncated:
        issues.append("response_truncated")
    if status_code >= 500:
        issues.append("server_error")
    elif status_code >= 400:
        issues.append("client_error")
    if status_code == 200:
        if not extract.title:
            issues.append("title_missing")
        else:
            length = len(extract.title)
            if length < TITLE_MIN:
                issues.append("title_too_short")
            elif length > TITLE_MAX:
                issues.append("title_too_long")
        if not extract.meta_description:
            issues.append("meta_description_missing")
        else:
            length = len(extract.meta_description)
            if length < DESC_MIN:
                issues.append("meta_description_too_short")
            elif length > DESC_MAX:
                issues.append("meta_description_too_long")
        h1s = extract.headings.get("h1") or []
        if not h1s:
            issues.append("h1_missing")
        elif len(h1s) > 1:
            issues.append("h1_multiple")
        if extract.word_count < 150:
            issues.append("thin_content")
        if not extract.canonical_url:
            issues.append("canonical_missing")
        if extract.internal_link_count == 0:
            issues.append("no_internal_links")
    if extract.canonical_url:
        extract.is_canonical_self = extract.canonical_url.rstrip("/") == final_url.rstrip("/")
        if not extract.is_canonical_self:
            issues.append("canonical_points_elsewhere")
    extract.issues = sorted(set(issues))


def _infer_indexability(extract: PageExtract, *, status_code: int, final_url: str) -> None:
    reasons: list[str] = []
    robots_values = " ".join(filter(None, [extract.robots_meta, extract.x_robots_tag]))
    noindex = bool(robots_values) and bool(NOINDEX.search(robots_values))
    extract.meta_robots_noindex = noindex

    if status_code >= 400:
        reasons.append(f"http_status_{status_code}")
    elif status_code >= 300:
        reasons.append("redirect_response")
    if noindex:
        reasons.append("robots_noindex_directive")
    if extract.is_canonical_self is False:
        reasons.append("canonical_points_elsewhere")
    if status_code == 200 and extract.word_count == 0:
        reasons.append("no_extractable_content")

    if reasons:
        extract.inferred_indexable = False
    elif status_code == 200:
        extract.inferred_indexable = True
        reasons.append("self_canonical_200_no_noindex")
    else:
        extract.inferred_indexable = None
        reasons.append("insufficient_signals")
    extract.indexability_reasons = reasons

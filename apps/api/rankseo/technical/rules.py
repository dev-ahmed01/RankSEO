"""Phase 7 technical audit rule registry.

Every rule is a pure function ``AuditContext -> list[RuleFinding]``: no
network calls, no database writes. ``engine.py`` runs every registered
rule and turns findings into ``TechnicalIssue`` rows with their own
lifecycle. Severity and confidence are set per-rule, deliberately not
uniform, so a handful of missing meta descriptions can never outweigh one
site-wide indexing problem on the health score (see ``scoring.py``).

Rules intentionally NOT implemented in this batch, and why: Core Web
Vitals / Lighthouse lab or field data (would require a real browser or an
authorised PageSpeed Insights call — external dependency, not a page-data
check); Google URL Inspection index status (same — requires live GSC
credentials, already tracked as an outstanding dependency); sitemap
coverage gaps (would require storing discovered sitemap URLs separately,
which the crawler does not persist yet). These are recorded in
docs/TECHNICAL_SEO_ENGINE.md as explicit gaps, not silently skipped.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..models import Page, PageLink
from ..security import stable_hash

RULE_VERSION = "technical-2026.01"

CAT_CRAWL = "crawling_indexing"
CAT_ONPAGE = "metadata_onpage"
CAT_CANONICAL = "canonical_international"
CAT_SCHEMA = "structured_data"
CAT_LINKS = "links_architecture"
CAT_PERF = "performance_accessibility"

SLOW_RESPONSE_MS = 3000
EXCESSIVE_DEPTH = 5
OVERSIZED_HTML_BYTES = 1_500_000
TITLE_MAX = 60
DESC_MAX = 160


@dataclass(slots=True)
class RuleFinding:
    rule_id: str
    category: str
    severity: str
    confidence: str
    title: str
    remediation: str
    automation_eligible: bool
    requires_verification: bool
    dedupe_suffix: str
    page_id: str | None = None
    page_url: str | None = None
    affected_page_ids: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class AuditContext:
    site_id: str
    pages: list[Page]
    links: list[PageLink]
    pages_by_url: dict[str, Page]
    pages_by_id: dict[str, Page]


def build_context(site_id: str, pages: list[Page], links: list[PageLink]) -> AuditContext:
    by_url: dict[str, Page] = {}
    by_id: dict[str, Page] = {}
    for page in pages:
        by_id[page.id] = page
        by_url[page.url.rstrip("/")] = page
        if page.final_url:
            by_url.setdefault(page.final_url.rstrip("/"), page)
    return AuditContext(site_id=site_id, pages=pages, links=links, pages_by_url=by_url, pages_by_id=by_id)


RuleFunc = Callable[[AuditContext], list[RuleFinding]]
_REGISTRY: dict[str, RuleFunc] = {}


def rule(rule_id: str) -> Callable[[RuleFunc], RuleFunc]:
    def decorator(func: RuleFunc) -> RuleFunc:
        _REGISTRY[rule_id] = func
        return func

    return decorator


def all_rules() -> dict[str, RuleFunc]:
    return dict(_REGISTRY)


def _lookup(ctx: AuditContext, url: str | None) -> Page | None:
    if not url:
        return None
    return ctx.pages_by_url.get(url.rstrip("/"))


# ------------------------------------------------------------ crawling/indexing
@rule("broken_page")
def _broken_page(ctx: AuditContext) -> list[RuleFinding]:
    findings = []
    for page in ctx.pages:
        if page.status_code is None or page.status_code < 400:
            continue
        severity = "high" if page.status_code >= 500 or page.status_code == 404 else "medium"
        findings.append(
            RuleFinding(
                rule_id="broken_page",
                category=CAT_CRAWL,
                severity=severity,
                confidence="high",
                title=f"Page returns HTTP {page.status_code}",
                remediation="Fix the underlying error, restore the page, or redirect it to a relevant live page.",
                automation_eligible=False,
                requires_verification=True,
                dedupe_suffix=page.id,
                page_id=page.id,
                page_url=page.url,
                affected_page_ids=[page.id],
                evidence={"status_code": page.status_code, "url": page.url},
            )
        )
    return findings


@rule("redirect_loop")
def _redirect_loop(ctx: AuditContext) -> list[RuleFinding]:
    findings = []
    for page in ctx.pages:
        chain = page.redirect_chain or []
        if len(chain) != len(set(chain)):
            findings.append(
                RuleFinding(
                    rule_id="redirect_loop",
                    category=CAT_CRAWL,
                    severity="critical",
                    confidence="high",
                    title="Redirect loop detected",
                    remediation="Break the cycle so the chain terminates in a single 200 response.",
                    automation_eligible=False,
                    requires_verification=True,
                    dedupe_suffix=page.id,
                    page_id=page.id,
                    page_url=page.url,
                    affected_page_ids=[page.id],
                    evidence={"redirect_chain": chain},
                )
            )
    return findings


@rule("redirect_chain_long")
def _redirect_chain_long(ctx: AuditContext) -> list[RuleFinding]:
    findings = []
    for page in ctx.pages:
        chain = page.redirect_chain or []
        if len(chain) == len(set(chain)) and len(chain) > 2:
            findings.append(
                RuleFinding(
                    rule_id="redirect_chain_long",
                    category=CAT_CRAWL,
                    severity="medium",
                    confidence="high",
                    title=f"Redirect chain has {len(chain)} hops",
                    remediation="Point the original link directly at the final destination to avoid wasted hops.",
                    automation_eligible=False,
                    requires_verification=True,
                    dedupe_suffix=page.id,
                    page_id=page.id,
                    page_url=page.url,
                    affected_page_ids=[page.id],
                    evidence={"redirect_chain": chain, "hop_count": len(chain)},
                )
            )
    return findings


@rule("orphan_page_candidate")
def _orphan_page(ctx: AuditContext) -> list[RuleFinding]:
    findings = []
    for page in ctx.pages:
        if page.status_code != 200 or page.depth == 0:
            continue
        if (page.inbound_internal_links or 0) == 0:
            findings.append(
                RuleFinding(
                    rule_id="orphan_page_candidate",
                    category=CAT_CRAWL,
                    severity="medium",
                    confidence="medium",
                    title="No internal links point to this page",
                    remediation="Link to this page from relevant navigation or content, or confirm it is intentionally unlinked.",
                    automation_eligible=False,
                    requires_verification=True,
                    dedupe_suffix=page.id,
                    page_id=page.id,
                    page_url=page.url,
                    affected_page_ids=[page.id],
                    evidence={"discovered_via": page.discovered_via, "depth": page.depth},
                )
            )
    return findings


@rule("excessive_crawl_depth")
def _excessive_depth(ctx: AuditContext) -> list[RuleFinding]:
    findings = []
    for page in ctx.pages:
        if page.status_code == 200 and page.depth > EXCESSIVE_DEPTH:
            findings.append(
                RuleFinding(
                    rule_id="excessive_crawl_depth",
                    category=CAT_CRAWL,
                    severity="low",
                    confidence="high",
                    title=f"Page is {page.depth} clicks from the entry point",
                    remediation="Add internal links to bring this page within a shallower click depth.",
                    automation_eligible=False,
                    requires_verification=True,
                    dedupe_suffix=page.id,
                    page_id=page.id,
                    page_url=page.url,
                    affected_page_ids=[page.id],
                    evidence={"depth": page.depth, "threshold": EXCESSIVE_DEPTH},
                )
            )
    return findings


@rule("unexpected_noindex")
def _unexpected_noindex(ctx: AuditContext) -> list[RuleFinding]:
    findings = []
    for page in ctx.pages:
        if page.status_code != 200 or not (page.word_count or 0) > 0:
            continue
        combined = " ".join(filter(None, [page.robots_meta, page.x_robots_tag])).lower()
        if "noindex" in combined:
            findings.append(
                RuleFinding(
                    rule_id="unexpected_noindex",
                    category=CAT_CRAWL,
                    severity="medium",
                    confidence="medium",
                    title="Page returns real content but is marked noindex",
                    remediation="Confirm this is intentional. If not, remove the noindex directive — never do this automatically.",
                    automation_eligible=False,
                    requires_verification=True,
                    dedupe_suffix=page.id,
                    page_id=page.id,
                    page_url=page.url,
                    affected_page_ids=[page.id],
                    evidence={"robots_meta": page.robots_meta, "x_robots_tag": page.x_robots_tag},
                )
            )
    return findings


# ------------------------------------------------------------------- on-page
@rule("missing_title")
def _missing_title(ctx: AuditContext) -> list[RuleFinding]:
    return [
        RuleFinding(
            rule_id="missing_title", category=CAT_ONPAGE, severity="medium", confidence="high",
            title="Page has no <title>", remediation="Add a concise, descriptive title.",
            automation_eligible=True, requires_verification=True, dedupe_suffix=page.id,
            page_id=page.id, page_url=page.url, affected_page_ids=[page.id], evidence={},
        )
        for page in ctx.pages
        if page.status_code == 200 and not (page.title or "").strip()
    ]


@rule("missing_meta_description")
def _missing_meta_description(ctx: AuditContext) -> list[RuleFinding]:
    return [
        RuleFinding(
            rule_id="missing_meta_description", category=CAT_ONPAGE, severity="low", confidence="high",
            title="Page has no meta description",
            remediation="Add a meta description; Google may still rewrite the shown snippet.",
            automation_eligible=True, requires_verification=True, dedupe_suffix=page.id,
            page_id=page.id, page_url=page.url, affected_page_ids=[page.id], evidence={},
        )
        for page in ctx.pages
        if page.status_code == 200 and not (page.meta_description or "").strip()
    ]


@rule("missing_h1")
def _missing_h1(ctx: AuditContext) -> list[RuleFinding]:
    return [
        RuleFinding(
            rule_id="missing_h1", category=CAT_ONPAGE, severity="low", confidence="high",
            title="Page has no H1", remediation="Add a single, descriptive H1 heading.",
            automation_eligible=False, requires_verification=True, dedupe_suffix=page.id,
            page_id=page.id, page_url=page.url, affected_page_ids=[page.id], evidence={},
        )
        for page in ctx.pages
        if page.status_code == 200 and not (page.h1 or "").strip()
    ]


@rule("multiple_h1")
def _multiple_h1(ctx: AuditContext) -> list[RuleFinding]:
    findings = []
    for page in ctx.pages:
        h1s = (page.headings or {}).get("h1") or []
        if page.status_code == 200 and len(h1s) > 1:
            findings.append(
                RuleFinding(
                    rule_id="multiple_h1", category=CAT_ONPAGE, severity="low", confidence="medium",
                    title=f"Page has {len(h1s)} H1 headings",
                    remediation="Keep one primary H1; demote the rest to H2/H3 as appropriate.",
                    automation_eligible=False, requires_verification=True, dedupe_suffix=page.id,
                    page_id=page.id, page_url=page.url, affected_page_ids=[page.id],
                    evidence={"h1s": h1s[:10]},
                )
            )
    return findings


def _duplicate_group(ctx: AuditContext, field_name: str, rule_id: str, severity: str) -> list[RuleFinding]:
    groups: dict[str, list[Page]] = {}
    for page in ctx.pages:
        if page.status_code != 200:
            continue
        value = (getattr(page, field_name) or "").strip()
        if not value:
            continue
        groups.setdefault(value.lower(), []).append(page)
    findings = []
    for value, pages in groups.items():
        if len(pages) < 2:
            continue
        key = stable_hash(f"{rule_id}:{value}")[:24]
        findings.append(
            RuleFinding(
                rule_id=rule_id, category=CAT_ONPAGE, severity=severity, confidence="high",
                title=f"{len(pages)} pages share the same {field_name.replace('_', ' ')}",
                remediation=f"Write a unique {field_name.replace('_', ' ')} for each page.",
                automation_eligible=False, requires_verification=True, dedupe_suffix=key,
                page_id=None, page_url=pages[0].url, affected_page_ids=[p.id for p in pages],
                evidence={"value": value[:300], "urls": [p.url for p in pages][:20]},
            )
        )
    return findings


@rule("duplicate_title")
def _duplicate_title(ctx: AuditContext) -> list[RuleFinding]:
    return _duplicate_group(ctx, "title", "duplicate_title", "medium")


@rule("duplicate_meta_description")
def _duplicate_meta_description(ctx: AuditContext) -> list[RuleFinding]:
    return _duplicate_group(ctx, "meta_description", "duplicate_meta_description", "medium")


# -------------------------------------------------------- canonical/international
@rule("missing_canonical")
def _missing_canonical(ctx: AuditContext) -> list[RuleFinding]:
    return [
        RuleFinding(
            rule_id="missing_canonical", category=CAT_CANONICAL, severity="low", confidence="medium",
            title="Page has no canonical tag",
            remediation="Add a self-referencing canonical unless this page intentionally defers to another.",
            automation_eligible=True, requires_verification=True, dedupe_suffix=page.id,
            page_id=page.id, page_url=page.url, affected_page_ids=[page.id], evidence={},
        )
        for page in ctx.pages
        if page.status_code == 200 and page.inferred_indexable is not False and not (page.canonical_url or "").strip()
    ]


@rule("canonical_to_unhealthy_target")
def _canonical_to_unhealthy_target(ctx: AuditContext) -> list[RuleFinding]:
    findings = []
    for page in ctx.pages:
        if not page.canonical_url or page.is_canonical_self or page.status_code != 200:
            continue
        target = _lookup(ctx, page.canonical_url)
        if target is None:
            continue
        if target.status_code is not None and target.status_code != 200:
            findings.append(
                RuleFinding(
                    rule_id="canonical_to_unhealthy_target", category=CAT_CANONICAL, severity="high",
                    confidence="high", title="Canonical points to a non-200 page",
                    remediation="Point the canonical at a page that actually returns 200, or remove the canonical.",
                    automation_eligible=False, requires_verification=True, dedupe_suffix=page.id,
                    page_id=page.id, page_url=page.url, affected_page_ids=[page.id],
                    evidence={"canonical_url": page.canonical_url, "target_status": target.status_code},
                )
            )
        elif target.canonical_url and not target.is_canonical_self and _lookup(ctx, target.canonical_url) is page:
            findings.append(
                RuleFinding(
                    rule_id="canonical_to_unhealthy_target", category=CAT_CANONICAL, severity="high",
                    confidence="high", title="Canonical cycle between two pages",
                    remediation="Pick one page as the true canonical; make the other point to it, not back.",
                    automation_eligible=False, requires_verification=True, dedupe_suffix=f"{page.id}:cycle",
                    page_id=page.id, page_url=page.url, affected_page_ids=[page.id, target.id],
                    evidence={"canonical_url": page.canonical_url, "other_page": target.url},
                )
            )
    return findings


@rule("hreflang_missing_reciprocal")
def _hreflang_missing_reciprocal(ctx: AuditContext) -> list[RuleFinding]:
    findings = []
    for page in ctx.pages:
        for entry in page.hreflang or []:
            if "|" not in entry:
                continue
            _, _, href = entry.partition("|")
            target = _lookup(ctx, href)
            if target is None:
                continue
            target_urls = {h.partition("|")[2].rstrip("/") for h in (target.hreflang or []) if "|" in h}
            if page.url.rstrip("/") not in target_urls and (page.final_url or "").rstrip("/") not in target_urls:
                findings.append(
                    RuleFinding(
                        rule_id="hreflang_missing_reciprocal", category=CAT_CANONICAL, severity="medium",
                        confidence="high", title="hreflang alternate does not link back",
                        remediation="Add a matching hreflang annotation on the target page pointing back to this one.",
                        automation_eligible=False, requires_verification=True, dedupe_suffix=f"{page.id}:{target.id}",
                        page_id=page.id, page_url=page.url, affected_page_ids=[page.id, target.id],
                        evidence={"target_url": href},
                    )
                )
    return findings


# ---------------------------------------------------------------- structured data
@rule("invalid_json_ld")
def _invalid_json_ld(ctx: AuditContext) -> list[RuleFinding]:
    return [
        RuleFinding(
            rule_id="invalid_json_ld", category=CAT_SCHEMA, severity="medium", confidence="high",
            title="Page has invalid JSON-LD", remediation="Fix the JSON-LD syntax so it parses as valid JSON.",
            automation_eligible=False, requires_verification=True, dedupe_suffix=page.id,
            page_id=page.id, page_url=page.url, affected_page_ids=[page.id], evidence={},
        )
        for page in ctx.pages
        if page.has_json_ld and page.json_ld_valid is False
    ]


# ------------------------------------------------------------- links/architecture
@rule("broken_internal_link")
def _broken_internal_link(ctx: AuditContext) -> list[RuleFinding]:
    by_source: dict[str, list[PageLink]] = {}
    for link in ctx.links:
        if not link.is_internal:
            continue
        target = ctx.pages_by_id.get(link.to_page_id) if link.to_page_id else _lookup(ctx, link.to_url)
        if target is not None and target.status_code is not None and target.status_code >= 400:
            by_source.setdefault(link.from_page_id, []).append(link)
    findings = []
    for from_page_id, links in by_source.items():
        source = ctx.pages_by_id.get(from_page_id)
        if source is None:
            continue
        findings.append(
            RuleFinding(
                rule_id="broken_internal_link", category=CAT_LINKS, severity="high", confidence="high",
                title=f"Page links to {len(links)} broken URL(s)",
                remediation="Update or remove links to pages that no longer resolve.",
                automation_eligible=False, requires_verification=True, dedupe_suffix=from_page_id,
                page_id=from_page_id, page_url=source.url, affected_page_ids=[from_page_id],
                evidence={"broken_targets": [link.to_url for link in links][:20]},
            )
        )
    return findings


# ------------------------------------------------------- performance/accessibility
@rule("slow_response_time")
def _slow_response(ctx: AuditContext) -> list[RuleFinding]:
    return [
        RuleFinding(
            rule_id="slow_response_time", category=CAT_PERF, severity="medium", confidence="high",
            title=f"Server took {page.response_time_ms}ms to respond",
            remediation="Investigate server/backend latency for this page.",
            automation_eligible=False, requires_verification=True, dedupe_suffix=page.id,
            page_id=page.id, page_url=page.url, affected_page_ids=[page.id],
            evidence={"response_time_ms": page.response_time_ms, "threshold_ms": SLOW_RESPONSE_MS},
        )
        for page in ctx.pages
        if (page.response_time_ms or 0) > SLOW_RESPONSE_MS
    ]


@rule("oversized_html_payload")
def _oversized_html(ctx: AuditContext) -> list[RuleFinding]:
    return [
        RuleFinding(
            rule_id="oversized_html_payload", category=CAT_PERF, severity="low", confidence="high",
            title=f"HTML response is {round((page.html_byte_size or 0) / 1_000_000, 2)} MB",
            remediation="Reduce page weight (inline scripts/styles, excessive markup) where practical.",
            automation_eligible=False, requires_verification=True, dedupe_suffix=page.id,
            page_id=page.id, page_url=page.url, affected_page_ids=[page.id],
            evidence={"html_byte_size": page.html_byte_size, "threshold_bytes": OVERSIZED_HTML_BYTES},
        )
        for page in ctx.pages
        if (page.html_byte_size or 0) > OVERSIZED_HTML_BYTES
    ]


@rule("missing_alt_text")
def _missing_alt(ctx: AuditContext) -> list[RuleFinding]:
    return [
        RuleFinding(
            rule_id="missing_alt_text", category=CAT_PERF, severity="low", confidence="high",
            title=f"{page.images_missing_alt_count} image(s) have no alt text",
            remediation="Add meaningful alt text for images that convey information.",
            automation_eligible=False, requires_verification=True, dedupe_suffix=page.id,
            page_id=page.id, page_url=page.url, affected_page_ids=[page.id],
            evidence={"images_missing_alt_count": page.images_missing_alt_count},
        )
        for page in ctx.pages
        if (page.images_missing_alt_count or 0) > 0
    ]


@rule("mixed_content")
def _mixed_content(ctx: AuditContext) -> list[RuleFinding]:
    return [
        RuleFinding(
            rule_id="mixed_content", category=CAT_PERF, severity="high", confidence="high",
            title=f"{page.mixed_content_count} resource(s) load over plain HTTP on an HTTPS page",
            remediation="Serve every resource reference over HTTPS.",
            automation_eligible=False, requires_verification=True, dedupe_suffix=page.id,
            page_id=page.id, page_url=page.url, affected_page_ids=[page.id],
            evidence={"mixed_content_count": page.mixed_content_count},
        )
        for page in ctx.pages
        if (page.mixed_content_count or 0) > 0
    ]

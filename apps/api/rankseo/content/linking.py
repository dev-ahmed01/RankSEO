"""Phase 8.5/8.6: internal linking intelligence.

Builds the directed internal-link graph from existing crawl data
(``Page``/``PageLink``, Phase 2), computes simple, documented
architecture metrics, and recommends new links for weakly-linked
("orphan candidate") pages from topically similar pages that do not
already link to them. Suggestion-only in this batch - CLAUDE.md's Batch
3 brief requires a typed, fingerprint-checked content-block publisher
with rollback before any of this could safely be applied automatically,
and that does not exist yet (see docs/INTERNAL_LINKING_ENGINE.md).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..intelligence.relevance import BusinessFacts
from ..models import InternalLinkRecommendation, Page, PageLink, Site
from .graph import page_excluded_reasons, page_is_linkable_target, topic_similarity

RULE_VERSION = "internal-linking-2026.01"
MIN_SIMILARITY = 0.12
MAX_RECOMMENDATIONS_PER_TARGET = 3
WEAK_INBOUND_LINK_THRESHOLD = 1


@dataclass(slots=True)
class LinkGraphStats:
    page_count: int
    orphan_candidates: int
    avg_inbound_links: float
    max_depth: int


def compute_link_graph_stats(pages: list[Page]) -> LinkGraphStats:
    active = [p for p in pages if p.is_active and p.status_code == 200]
    if not active:
        return LinkGraphStats(0, 0, 0.0, 0)
    orphans = sum(1 for p in active if (p.inbound_internal_links or 0) == 0 and p.depth > 0)
    avg_inbound = round(sum(p.inbound_internal_links or 0 for p in active) / len(active), 2)
    max_depth = max((p.depth for p in active), default=0)
    return LinkGraphStats(len(active), orphans, avg_inbound, max_depth)


@dataclass(slots=True)
class LinkOutcome:
    created: int
    updated: int
    skipped_excluded: int
    graph_stats: LinkGraphStats


def detect_internal_link_opportunities(session: Session, *, site: Site, trigger: str = "manual") -> LinkOutcome:
    facts = BusinessFacts.from_profile(site.business_profile)
    pages = list(
        session.execute(
            select(Page).where(Page.site_id == site.id, Page.workspace_id == site.workspace_id, Page.is_active.is_(True))
        ).scalars()
    )
    graph_stats = compute_link_graph_stats(pages)
    eligible = [p for p in pages if page_is_linkable_target(p)]

    existing_links: set[tuple[str, str]] = {
        (row.from_page_id, row.to_page_id)
        for row in session.execute(
            select(PageLink.from_page_id, PageLink.to_page_id).where(
                PageLink.site_id == site.id, PageLink.workspace_id == site.workspace_id, PageLink.to_page_id.isnot(None)
            )
        ).all()
    }

    weak_candidates = [
        p for p in eligible
        if (p.inbound_internal_links or 0) <= WEAK_INBOUND_LINK_THRESHOLD and p.depth > 0
    ]
    weak_targets = [p for p in weak_candidates if not page_excluded_reasons(p, facts)]
    skipped_excluded = len(weak_candidates) - len(weak_targets)

    created = updated = 0
    now = utcnow()
    for destination in weak_targets:
        candidates = []
        for source in eligible:
            if source.id == destination.id:
                continue
            if (source.id, destination.id) in existing_links:
                continue
            similarity = topic_similarity(source, destination)
            if similarity < MIN_SIMILARITY:
                continue
            candidates.append((similarity, source))
        candidates.sort(key=lambda item: -item[0])

        for similarity, source in candidates[:MAX_RECOMMENDATIONS_PER_TARGET]:
            business_relevance = round(max(0.0, 1.0 - min(1.0, destination.depth / 10)), 4)
            estimated_benefit = round(similarity * 0.6 + business_relevance * 0.4, 4)
            existing = session.execute(
                select(InternalLinkRecommendation).where(
                    InternalLinkRecommendation.site_id == site.id,
                    InternalLinkRecommendation.source_page_id == source.id,
                    InternalLinkRecommendation.destination_page_id == destination.id,
                )
            ).scalar_one_or_none()
            is_new = existing is None
            rec = existing or InternalLinkRecommendation(
                workspace_id=site.workspace_id, site_id=site.id,
                source_page_id=source.id, destination_page_id=destination.id,
            )
            rec.source_page_url = source.url
            rec.destination_page_url = destination.url
            rec.suggested_anchor_text = (destination.h1 or destination.title or destination.url_path)[:300]
            rec.reason = (
                f"'{source.url_path}' and '{destination.url_path}' share overlapping topic terms, and "
                f"'{destination.url_path}' currently has {destination.inbound_internal_links or 0} internal link(s) pointing to it."
            )
            rec.topic_similarity = similarity
            rec.business_relevance = business_relevance
            rec.estimated_benefit = estimated_benefit
            rec.confidence = "medium" if similarity >= 0.25 else "low"
            rec.existing_link_status = "none"
            rec.rule_version = RULE_VERSION
            rec.last_evaluated_at = now
            if is_new:
                session.add(rec)
                created += 1
            else:
                updated += 1
    session.flush()
    return LinkOutcome(created=created, updated=updated, skipped_excluded=skipped_excluded, graph_stats=graph_stats)

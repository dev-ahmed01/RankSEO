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
from .graph import (
    MAX_CANDIDATES_BEFORE_PRUNING,
    build_token_index,
    page_excluded_reasons,
    page_is_linkable_target,
    similarity_from_tokens,
)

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


def _rank_candidates(
    destination: Page, candidate_ids: set[str], pages_by_id: dict[str, Page], index, existing_links: set[tuple[str, str]],
) -> list[tuple[float, Page]]:
    destination_tokens = index.tokens_by_page.get(destination.id, frozenset())
    ranked: list[tuple[float, Page]] = []
    for source_id in candidate_ids:
        if (source_id, destination.id) in existing_links:
            continue
        source = pages_by_id.get(source_id)
        if source is None:
            continue
        similarity = similarity_from_tokens(index.tokens_by_page.get(source_id, frozenset()), destination_tokens)
        if similarity >= MIN_SIMILARITY:
            ranked.append((similarity, source))
    # Candidate retrieval goes through an inverted index keyed by a set,
    # whose iteration order is not guaranteed - sorting by page id as a
    # secondary key (not insertion/discovery order) keeps the result
    # deterministic across runs even when two candidates tie exactly on
    # similarity, which an unordered-set-driven scan alone would not.
    ranked.sort(key=lambda item: (-item[0], item[1].id))
    return ranked


def detect_internal_link_opportunities(session: Session, *, site: Site, trigger: str = "manual") -> LinkOutcome:
    """Candidate generation uses an inverted token index
    (``content.graph.build_token_index``) rather than comparing every
    weakly-linked page against every other eligible page. This is exact,
    not approximate, for any page pair that shares at least one token:
    ``similarity_from_tokens`` is 0.0 whenever two token sets have no
    intersection (both Jaccard and containment are 0), so restricting
    comparisons to pages sharing a token can never omit a pair that would
    have scored above ``MIN_SIMILARITY`` anyway. The only approximate step
    is the high-frequency-token-pruning fallback, which only engages when
    a destination's candidate set is implausibly large (every page on the
    site sharing some generic term) - see
    docs/CONTENT_INTELLIGENCE.md for the measured precision/recall cost
    of that fallback specifically.
    """
    facts = BusinessFacts.from_profile(site.business_profile)
    pages = list(
        session.execute(
            select(Page).where(Page.site_id == site.id, Page.workspace_id == site.workspace_id, Page.is_active.is_(True))
        ).scalars()
    )
    graph_stats = compute_link_graph_stats(pages)
    eligible = [p for p in pages if page_is_linkable_target(p)]
    pages_by_id = {p.id: p for p in eligible}

    existing_links: set[tuple[str, str]] = {
        (row.from_page_id, row.to_page_id)
        for row in session.execute(
            select(PageLink.from_page_id, PageLink.to_page_id).where(
                PageLink.site_id == site.id, PageLink.workspace_id == site.workspace_id, PageLink.to_page_id.isnot(None)
            )
        ).all()
    }
    existing_recommendations = {
        (row.source_page_id, row.destination_page_id): row
        for row in session.execute(
            select(InternalLinkRecommendation).where(
                InternalLinkRecommendation.site_id == site.id, InternalLinkRecommendation.workspace_id == site.workspace_id
            )
        ).scalars()
    }

    weak_candidates = [
        p for p in eligible
        if (p.inbound_internal_links or 0) <= WEAK_INBOUND_LINK_THRESHOLD and p.depth > 0
    ]
    weak_targets = [p for p in weak_candidates if not page_excluded_reasons(p, facts)]
    skipped_excluded = len(weak_candidates) - len(weak_targets)

    index = build_token_index(eligible)

    created = updated = 0
    now = utcnow()
    for destination in weak_targets:
        candidate_ids = index.candidates_for(destination.id)
        if len(candidate_ids) > MAX_CANDIDATES_BEFORE_PRUNING:
            # Approximate fallback: only reached when the exact candidate
            # set is implausibly large (see module docstring).
            candidate_ids = index.candidates_for(destination.id, prune_high_frequency=True)
        ranked = _rank_candidates(destination, candidate_ids, pages_by_id, index, existing_links)

        for similarity, source in ranked[:MAX_RECOMMENDATIONS_PER_TARGET]:
            business_relevance = round(max(0.0, 1.0 - min(1.0, destination.depth / 10)), 4)
            estimated_benefit = round(similarity * 0.6 + business_relevance * 0.4, 4)
            existing = existing_recommendations.get((source.id, destination.id))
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
                existing_recommendations[(source.id, destination.id)] = rec
                created += 1
            else:
                updated += 1
    session.flush()
    return LinkOutcome(created=created, updated=updated, skipped_excluded=skipped_excluded, graph_stats=graph_stats)

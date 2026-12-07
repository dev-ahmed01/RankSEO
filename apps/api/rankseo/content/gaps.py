"""Phase 8.2: content gap detection.

A content gap is a *confirmed*, evidenced mismatch between what a page
ranks for and what the page's own content actually covers - never a
fabricated opportunity from keyword volume alone. The coverage signal is
plain lexical containment (Phase 3's own ``intelligence.normalise``
primitives): the proportion of a query cluster's distinct terms that
actually appear in the page's title/H1/headings/body. A low containment
score with real observed impressions is lexical-mismatch evidence; a low
containment score with no impressions is not reported at all, because
there is nothing to be a confirmed gap in.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..intelligence.normalise import containment, token_set
from ..intelligence.relevance import BusinessFacts
from ..models import (
    ClusterMember,
    ContentGapBrief,
    Page,
    QueryCluster,
    SearchPageQueryDaily,
    Site,
)
from .graph import page_excluded_reasons, page_text_blob

RULE_VERSION = "content-gaps-2026.01"
MIN_IMPRESSIONS_FOR_EVIDENCE = 50
COVERAGE_GAP_THRESHOLD = 0.45  # below this, the page meaningfully fails to cover the cluster


@dataclass(slots=True)
class GapOutcome:
    created: int
    updated: int
    skipped_excluded: int
    skipped_insufficient_evidence: int


def _best_matching_page(session: Session, site: Site, cluster: QueryCluster) -> tuple[Page | None, int]:
    hashes = [
        row[0]
        for row in session.execute(
            select(ClusterMember.query_hash).where(ClusterMember.cluster_id == cluster.id)
        ).all()
    ]
    if not hashes or not cluster.window_start or not cluster.window_end:
        return None, 0
    rows = (
        session.execute(
            select(SearchPageQueryDaily.page_url, func.sum(SearchPageQueryDaily.impressions))
            .where(
                SearchPageQueryDaily.site_id == site.id,
                SearchPageQueryDaily.query_hash.in_(hashes[:500]),
                SearchPageQueryDaily.date >= cluster.window_start,
                SearchPageQueryDaily.date <= cluster.window_end,
            )
            .group_by(SearchPageQueryDaily.page_url)
            .order_by(func.sum(SearchPageQueryDaily.impressions).desc())
            .limit(1)
        ).all()
    )
    if not rows:
        return None, 0
    url, impressions = rows[0]
    page = session.execute(select(Page).where(Page.site_id == site.id, Page.url == url)).scalar_one_or_none()
    return page, int(impressions or 0)


def _missing_terms(cluster_tokens: frozenset[str], page_tokens: frozenset[str]) -> list[str]:
    return sorted(t for t in cluster_tokens if t not in page_tokens)[:15]


@dataclass(slots=True)
class _BriefWriteResult:
    brief: ContentGapBrief | None
    skip_reason: str | None
    is_new: bool


def _brief_from_cluster(
    session: Session, site: Site, cluster: QueryCluster, facts: BusinessFacts, now,
) -> _BriefWriteResult:
    page, page_impressions = _best_matching_page(session, site, cluster)
    if page is None:
        # No landing page observed for this cluster yet - a missing page is a
        # different problem (Phase 9's geographic/opportunity work), not a
        # content gap on an existing page.
        return _BriefWriteResult(None, None, False)

    exclusion_reasons = page_excluded_reasons(page, facts)
    if exclusion_reasons:
        return _BriefWriteResult(None, "excluded", False)

    if cluster.impressions < MIN_IMPRESSIONS_FOR_EVIDENCE:
        return _BriefWriteResult(None, "insufficient_evidence", False)

    cluster_tokens = token_set(" ".join(cluster.head_terms or [cluster.label]))
    page_tokens = token_set(page_text_blob(page))
    if not cluster_tokens:
        return _BriefWriteResult(None, "insufficient_evidence", False)
    coverage = round(containment(cluster_tokens, page_tokens), 4)
    if coverage >= COVERAGE_GAP_THRESHOLD:
        return _BriefWriteResult(None, None, False)  # already covers this cluster adequately - not a gap

    missing = _missing_terms(cluster_tokens, page_tokens)
    dedupe_key = f"{page.id}:{cluster.id}"
    existing = session.execute(
        select(ContentGapBrief).where(ContentGapBrief.site_id == site.id, ContentGapBrief.dedupe_key == dedupe_key)
    ).scalar_one_or_none()
    brief = existing or ContentGapBrief(workspace_id=site.workspace_id, site_id=site.id, dedupe_key=dedupe_key)
    is_new = existing is None
    brief.page_id = page.id
    brief.page_url = page.url
    brief.cluster_id = cluster.id
    brief.cluster_label = cluster.label
    brief.intent = cluster.intent
    brief.title = f"Content gap: “{cluster.label}” on {page.url_path}"[:300]
    brief.existing_coverage_summary = (
        f"This page covers {round(coverage * 100)}% of the terms real searchers use for "
        f"“{cluster.label}” ({page_impressions:,} observed impressions landing here)."
    )
    brief.coverage_score = coverage
    brief.missing_terms = missing
    brief.missing_questions = [f"What does '{term}' mean for this page's offering?" for term in missing[:5]]
    brief.suggested_headings = [cluster.label.title()] + [t.title() for t in missing[:4]]
    brief.relevant_business_facts = [s for s in facts.served_services if s][:5]
    brief.suggested_internal_link_page_ids = []
    brief.priority = round(min(100.0, (cluster.impressions / 10.0) * (1 - coverage)), 1)
    brief.confidence = "high" if cluster.impressions >= 500 else "medium"
    brief.evidence = {
        "cluster_impressions": cluster.impressions,
        "cluster_clicks": cluster.clicks,
        "page_impressions": page_impressions,
        "missing_term_count": len(missing),
    }
    brief.rule_version = RULE_VERSION
    brief.last_evaluated_at = now
    if is_new:
        session.add(brief)
        session.flush()
    return _BriefWriteResult(brief, None, is_new)


def detect_content_gaps(session: Session, *, site: Site, trigger: str = "manual") -> GapOutcome:
    facts = BusinessFacts.from_profile(site.business_profile)
    clusters = list(
        session.execute(
            select(QueryCluster).where(
                QueryCluster.site_id == site.id, QueryCluster.workspace_id == site.workspace_id,
                QueryCluster.is_excluded.is_(False),
            ).order_by(QueryCluster.impressions.desc()).limit(500)
        ).scalars()
    )
    created = updated = skipped_excluded = skipped_insufficient = 0
    now = utcnow()
    for cluster in clusters:
        result = _brief_from_cluster(session, site, cluster, facts, now)
        if result.skip_reason == "excluded":
            skipped_excluded += 1
        elif result.skip_reason == "insufficient_evidence":
            skipped_insufficient += 1
        elif result.brief is not None:
            if result.is_new:
                created += 1
            else:
                updated += 1
    session.flush()
    return GapOutcome(
        created=created, updated=updated, skipped_excluded=skipped_excluded,
        skipped_insufficient_evidence=skipped_insufficient,
    )

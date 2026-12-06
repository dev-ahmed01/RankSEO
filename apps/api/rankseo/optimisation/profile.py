"""Page Intelligence Profile — a read-through cache over Phase 2/3 data.

``build_profile`` is the single place that assembles everything the metadata
engine needs about a page: it reads ``Page``, ``PageSnapshot``,
``QueryCluster``, ``ClusterMember``, ``SearchPageDaily``/``SearchPageQueryDaily``
and ``BusinessProfile`` — nothing here is a new source of truth, and nothing
here performs network I/O. The result is persisted to
``PageIntelligenceProfile`` purely as a cache (so the Optimisation dashboard's
list views don't recompute this for every page on every request); any caller
that needs guaranteed-fresh data calls ``build_profile`` directly and ignores
the cache.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..gsc.client import final_data_through
from ..intelligence.intent import classify_intent
from ..intelligence.normalise import normalise_query, phrase_in_tokens, term_tokens, tokenise
from ..intelligence.relevance import BusinessFacts, page_eligible_for_targeting, score_relevance
from ..metrics import build_comparison_windows, safe_ctr, weighted_position
from ..models import (
    RECOMMENDATION_NON_TERMINAL,
    BusinessProfile,
    ClusterMember,
    OptimisationRecommendation,
    Page,
    PageIntelligenceProfile,
    QueryCluster,
    SearchPageDaily,
    SearchPageQueryDaily,
    Site,
)

WINDOW_DAYS = 28

PAGE_CATEGORY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("home", re.compile(r"^/?$")),
    ("pricing", re.compile(r"/(pricing|plans?|price)s?(/|$)", re.I)),
    ("contact", re.compile(r"/(contact|about)(-us)?(/|$)", re.I)),
    ("guide", re.compile(r"/(guide|guides|blog|article|articles|news|checklist)s?(/|$)", re.I)),
    ("legal", re.compile(r"/(privacy|terms|legal|cookie)s?(/|$)", re.I)),
)


@dataclass(slots=True)
class ClusterAttribution:
    cluster_id: str
    label: str
    intent: str
    intent_confidence: float
    impressions: int


@dataclass(slots=True)
class ProfileResult:
    """In-memory result; ``persist`` writes/updates the cache row."""

    page_id: str
    site_id: str
    workspace_id: str
    canonical_url: str | None
    page_category: str
    primary_intent: str | None
    primary_intent_confidence: float | None
    secondary_intents: list[str]
    clusters: list[ClusterAttribution]
    clicks_28d: int
    impressions_28d: int
    ctr_28d: float | None
    avg_position_28d: float | None
    business_relevance: float | None
    relevance_explanation: str
    facts: BusinessFacts
    brand_constraints: str | None
    optimisation_status: str
    previous_outcomes: list[str]
    is_eligible: bool
    ineligibility_reasons: list[str]
    evidence_through: datetime | None
    evidence_sources: list[str]

    def persist(self, session: Session, page: Page) -> PageIntelligenceProfile:
        row = session.execute(
            select(PageIntelligenceProfile).where(PageIntelligenceProfile.page_id == self.page_id)
        ).scalar_one_or_none()
        if row is None:
            row = PageIntelligenceProfile(
                workspace_id=self.workspace_id, site_id=self.site_id, page_id=self.page_id
            )
            session.add(row)
        row.canonical_url = self.canonical_url
        row.page_category = self.page_category
        row.primary_intent = self.primary_intent
        row.primary_intent_confidence = self.primary_intent_confidence
        row.secondary_intents = self.secondary_intents
        row.cluster_ids = [c.cluster_id for c in self.clusters]
        row.cluster_labels = [c.label for c in self.clusters]
        row.clicks_28d = self.clicks_28d
        row.impressions_28d = self.impressions_28d
        row.ctr_28d = self.ctr_28d
        row.avg_position_28d = self.avg_position_28d
        row.business_relevance = self.business_relevance
        row.business_name = self.facts.business_name or None
        row.business_category = self.facts.category
        row.served_locations = sorted({*self.facts.served_cities, *self.facts.served_countries})
        row.excluded_locations = list(self.facts.excluded_locations)
        row.served_services = list(self.facts.served_services)
        row.excluded_services = list(self.facts.excluded_services)
        row.brand_terms = list(self.facts.brand_terms)
        row.brand_constraints = self.brand_constraints
        row.verified_facts = {
            "conversion_goals": list(self.facts.conversion_goals),
            "locale": self.facts.locale,
        }
        row.optimisation_status = self.optimisation_status
        row.previous_outcomes = self.previous_outcomes
        row.previous_metadata_version_count = len(self.previous_outcomes)
        row.is_eligible = self.is_eligible
        row.ineligibility_reasons = self.ineligibility_reasons
        row.evidence_through = self.evidence_through
        row.evidence_sources = self.evidence_sources
        row.computed_at = utcnow()
        session.flush()
        return row


def classify_page_category(page: Page, facts: BusinessFacts) -> str:
    """Deterministic page-type classification from the URL path and title.

    Order matters: served-location/service matches are checked before the
    generic path patterns, so e.g. a URL like ``/manchester/pricing`` is
    classified by its most specific signal — here, as a location page,
    because a location page offering pricing is still fundamentally a
    location page for metadata purposes.
    """
    path = (page.url_path or "/").lower()
    title_tokens = tokenise(normalise_query(f"{page.title or ''} {page.h1 or ''}"))
    path_tokens = tokenise(normalise_query(path.replace("/", " ").replace("-", " ")))
    haystack = tuple({*title_tokens, *path_tokens})

    for place in facts.served_cities:
        place_tokens = term_tokens(place)
        if place_tokens and (
            phrase_in_tokens(place_tokens, path_tokens) or phrase_in_tokens(place_tokens, title_tokens)
        ):
            return "location"
    for service in facts.served_services:
        service_tokens = term_tokens(service)
        if service_tokens and (
            phrase_in_tokens(service_tokens, path_tokens) or phrase_in_tokens(service_tokens, title_tokens)
        ):
            return "service"
    for category, pattern in PAGE_CATEGORY_PATTERNS:
        if pattern.search(path):
            return category
    if haystack:
        return "other"
    return "other"


def _page_metrics(session: Session, site_id: str, page_url: str, start: date, end: date) -> tuple[int, int, float | None, float | None]:
    """Clicks/impressions/CTR/position for one page over one window.

    Prefers the page_daily grain; falls back to page_query_daily when a site
    has no separate page grain (e.g. a CSV import that only had page+query
    rows). Never mixes the two grains in one total.
    """
    row = session.execute(
        select(
            func.coalesce(func.sum(SearchPageDaily.clicks), 0),
            func.coalesce(func.sum(SearchPageDaily.impressions), 0),
            func.coalesce(func.sum(SearchPageDaily.sum_top_position), 0.0),
        ).where(
            SearchPageDaily.site_id == site_id,
            SearchPageDaily.page_url == page_url,
            SearchPageDaily.date >= start,
            SearchPageDaily.date <= end,
        )
    ).one()
    clicks, impressions, sum_pos = int(row[0] or 0), int(row[1] or 0), float(row[2] or 0.0)
    if impressions == 0:
        row = session.execute(
            select(
                func.coalesce(func.sum(SearchPageQueryDaily.clicks), 0),
                func.coalesce(func.sum(SearchPageQueryDaily.impressions), 0),
                func.coalesce(func.sum(SearchPageQueryDaily.sum_top_position), 0.0),
            ).where(
                SearchPageQueryDaily.site_id == site_id,
                SearchPageQueryDaily.page_url == page_url,
                SearchPageQueryDaily.date >= start,
                SearchPageQueryDaily.date <= end,
            )
        ).one()
        clicks, impressions, sum_pos = int(row[0] or 0), int(row[1] or 0), float(row[2] or 0.0)
    return clicks, impressions, safe_ctr(clicks, impressions), weighted_position(sum_pos, impressions)


def _clusters_for_page(
    session: Session, site_id: str, page_url: str, start: date, end: date, limit: int = 10
) -> list[ClusterAttribution]:
    """Query clusters whose member queries actually brought impressions to
    this exact page URL in the window — attribution via the stored
    page+query grain, not a guess."""
    rows = session.execute(
        select(ClusterMember.cluster_id, func.sum(SearchPageQueryDaily.impressions))
        .join(
            SearchPageQueryDaily,
            (SearchPageQueryDaily.site_id == ClusterMember.site_id)
            & (SearchPageQueryDaily.query_hash == ClusterMember.query_hash)
            & (SearchPageQueryDaily.page_url == page_url)
            & (SearchPageQueryDaily.date >= start)
            & (SearchPageQueryDaily.date <= end),
        )
        .where(ClusterMember.site_id == site_id)
        .group_by(ClusterMember.cluster_id)
        .order_by(func.sum(SearchPageQueryDaily.impressions).desc())
        .limit(limit)
    ).all()
    if not rows:
        return []
    cluster_ids = [r[0] for r in rows]
    impressions_by_id = {r[0]: int(r[1] or 0) for r in rows}
    clusters = session.execute(select(QueryCluster).where(QueryCluster.id.in_(cluster_ids))).scalars()
    out = [
        ClusterAttribution(
            cluster_id=c.id,
            label=c.label,
            intent=c.intent,
            intent_confidence=c.intent_confidence,
            impressions=impressions_by_id.get(c.id, 0),
        )
        for c in clusters
    ]
    out.sort(key=lambda c: -c.impressions)
    return out


def _dominant_intent(clusters: list[ClusterAttribution]) -> tuple[str | None, float | None, list[str]]:
    if not clusters:
        return None, None, []
    total = sum(c.impressions for c in clusters) or 1
    primary = clusters[0]
    secondary = sorted({c.intent for c in clusters[1:] if c.intent != primary.intent})
    # Confidence blends the cluster's own classification confidence with how
    # dominant it is among this page's attributed clusters.
    dominance = primary.impressions / total
    confidence = round(min(0.95, primary.intent_confidence * (0.6 + 0.4 * dominance)), 4)
    return primary.intent, confidence, secondary


def build_profile(session: Session, *, page: Page, site: Site) -> ProfileResult:
    """Pure read-and-compute. Does not touch the network and does not persist
    unless the caller calls ``.persist(...)`` on the result."""
    profile = getattr(site, "business_profile", None)
    if profile is None:
        profile = session.execute(
            select(BusinessProfile).where(BusinessProfile.site_id == site.id)
        ).scalar_one_or_none()
    facts = BusinessFacts.from_profile(profile)

    final_through = final_data_through()
    windows = build_comparison_windows(final_through=final_through, days=WINDOW_DAYS)
    clicks, impressions, ctr, position = _page_metrics(
        session, site.id, page.url, windows.current_start, windows.current_end
    )
    clusters = _clusters_for_page(session, site.id, page.url, windows.current_start, windows.current_end)
    primary_intent, primary_confidence, secondary_intents = _dominant_intent(clusters)
    if primary_intent is None and (page.title or page.h1):
        # No attributed search clusters yet (new page, or no search data): fall
        # back to classifying intent from the page's own heading text so the
        # generator still has *something* principled to align candidates to.
        fallback = classify_intent(
            f"{page.title or ''} {page.h1 or ''}",
            brand_terms=facts.brand_terms,
            geo_terms=facts.served_cities,
            service_terms=facts.served_services,
        )
        primary_intent, primary_confidence = fallback.intent, fallback.confidence * 0.5  # discounted: a weaker signal

    relevance_query = clusters[0].label if clusters else f"{page.title or ''} {page.h1 or ''}".strip()
    eligible, ineligibility_reasons = page_eligible_for_targeting(page)
    relevance_result = score_relevance(
        relevance_query or (page.url_path or "/"),
        facts,
        page_text=page.visible_text_excerpt or "",
        page_title=page.title,
        page_h1=page.h1,
        page_observed_impressions=impressions,
        page_is_eligible=eligible,
    )

    page_category = classify_page_category(page, facts)

    existing = session.execute(
        select(OptimisationRecommendation)
        .where(OptimisationRecommendation.page_id == page.id)
        .order_by(OptimisationRecommendation.updated_at.desc())
    ).scalars().all()
    active = next((r for r in existing if r.status in RECOMMENDATION_NON_TERMINAL), None)
    optimisation_status = active.status if active else "none"
    previous_outcomes = [r.status for r in existing if r.status in ("retained", "rollback", "rejected")]

    evidence_candidates = [page.last_crawled_at]
    if impressions > 0:
        evidence_candidates.append(datetime.combine(windows.current_end, time.min, tzinfo=timezone.utc))
    evidence_through = max((d for d in evidence_candidates if d is not None), default=None)
    evidence_sources = []
    if page.last_crawled_at:
        evidence_sources.append(page.data_source)
    if impressions > 0:
        evidence_sources.append("gsc_api_or_csv")

    return ProfileResult(
        page_id=page.id,
        site_id=site.id,
        workspace_id=site.workspace_id,
        canonical_url=page.canonical_url or page.url,
        page_category=page_category,
        primary_intent=primary_intent,
        primary_intent_confidence=primary_confidence,
        secondary_intents=secondary_intents,
        clusters=clusters,
        clicks_28d=clicks,
        impressions_28d=impressions,
        ctr_28d=ctr,
        avg_position_28d=position,
        business_relevance=relevance_result.score if clusters or impressions > 0 else None,
        relevance_explanation=relevance_result.explanation,
        facts=facts,
        brand_constraints=getattr(profile, "brand_constraints", None),
        optimisation_status=optimisation_status,
        previous_outcomes=previous_outcomes,
        is_eligible=eligible,
        ineligibility_reasons=ineligibility_reasons,
        evidence_through=evidence_through,
        evidence_sources=sorted(set(evidence_sources)),
    )


def get_or_build_profile(
    session: Session, *, page: Page, site: Site, max_age_hours: float = 6.0
) -> PageIntelligenceProfile:
    """Read-through cache: reuse a recent cached row, else recompute."""
    cached = session.execute(
        select(PageIntelligenceProfile).where(PageIntelligenceProfile.page_id == page.id)
    ).scalar_one_or_none()
    if cached is not None:
        age_hours = (utcnow() - cached.computed_at).total_seconds() / 3600.0
        if age_hours <= max_age_hours:
            return cached
    result = build_profile(session, page=page, site=site)
    return result.persist(session, page)

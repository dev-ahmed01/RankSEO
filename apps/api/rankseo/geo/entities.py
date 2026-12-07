"""Phase 9.5: geographic entity synchronisation.

Builds a per-site materialised view of every place name real search
demand actually named (``QueryCluster.geo_terms``, already extracted
deterministically by Phase 3's clustering - no new NLP here), joined
against the verified, served/excluded business facts. This is
deliberately a *view*, recomputed each run, not an accumulating ledger -
calling ``sync_geographic_entities`` twice in a row produces the same
rows, not duplicates.

The one rule every test in this module exists to prove: an explicitly
excluded location must never be reported as served, regardless of how
much demand it shows - CLAUDE.md's own worked example (a student
accommodation business must never treat London as a target even though
it is the single highest-demand place name in the data).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..intelligence.normalise import normalise_query, phrase_in_tokens, term_tokens
from ..intelligence.relevance import BusinessFacts
from ..models import GeographicEntity, Page, QueryCluster, Site


@dataclass(slots=True)
class GeoSyncOutcome:
    entities: int
    served: int
    excluded: int


def _find_location_page(session: Session, site: Site, place: str) -> Page | None:
    needle = term_tokens(place)
    if not needle:
        return None
    pages = session.execute(
        select(Page).where(Page.site_id == site.id, Page.workspace_id == site.workspace_id, Page.status_code == 200).limit(1000)
    ).scalars()
    for page in pages:
        haystack = term_tokens(f"{page.title or ''} {page.h1 or ''} {page.url_path or ''}")
        if phrase_in_tokens(needle, haystack):
            return page
    return None


def sync_geographic_entities(session: Session, *, site: Site) -> GeoSyncOutcome:
    facts = BusinessFacts.from_profile(site.business_profile)
    served = {normalise_query(c) for c in (*facts.served_cities, *facts.served_countries)}
    excluded = {normalise_query(c) for c in facts.excluded_locations}

    clusters = list(
        session.execute(select(QueryCluster).where(QueryCluster.site_id == site.id, QueryCluster.workspace_id == site.workspace_id)).scalars()
    )
    observed: dict[str, dict[str, int]] = {}
    for cluster in clusters:
        for term in cluster.geo_terms or []:
            key = normalise_query(term)
            if not key:
                continue
            bucket = observed.setdefault(key, {"impressions": 0, "clicks": 0})
            bucket["impressions"] += cluster.impressions
            bucket["clicks"] += cluster.clicks

    # Also surface every known place name explicitly configured, even with
    # zero observed demand yet, so a served city always has a row.
    for place in served | excluded:
        observed.setdefault(place, {"impressions": 0, "clicks": 0})

    existing = {
        row.normalised_name: row
        for row in session.execute(select(GeographicEntity).where(GeographicEntity.site_id == site.id)).scalars()
    }
    now = utcnow()
    served_count = excluded_count = 0
    for key, totals in observed.items():
        is_served = key in served
        is_excluded = key in excluded
        page = _find_location_page(session, site, key) if (is_served or is_excluded) else None
        row = existing.get(key) or GeographicEntity(workspace_id=site.workspace_id, site_id=site.id, name=key, normalised_name=key)
        row.name = key
        row.is_served = is_served
        row.is_excluded = is_excluded
        row.observed_impressions = totals["impressions"]
        row.observed_clicks = totals["clicks"]
        row.has_location_page = page is not None
        row.matched_page_id = page.id if page else None
        row.last_evaluated_at = now
        if row.id is None:
            session.add(row)
        if is_served:
            served_count += 1
        if is_excluded:
            excluded_count += 1
    session.flush()
    return GeoSyncOutcome(entities=len(observed), served=served_count, excluded=excluded_count)

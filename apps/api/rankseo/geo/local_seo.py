"""Phase 9.7: local SEO readiness.

Deterministic consistency checks against verified business facts and
``BusinessLocation`` records - never a claim of access to an external
Google Business Profile. CLAUDE.md is explicit: "do not implement fake
live profile monitoring" and "do not claim access to external business
profile metrics without actual authorisation" - this module reads only
this site's own verified profile and crawled pages.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..intelligence.normalise import phrase_in_tokens, term_tokens
from ..intelligence.relevance import BusinessFacts
from ..models import BusinessLocation, LocalSeoAssessment, Page, Site

RULE_VERSION = "local-seo-2026.01"

COMPLETENESS_FIELDS = ("business_name", "category", "served_services", "served_cities")


def _page_text(page: Page) -> tuple[str, ...]:
    return term_tokens(f"{page.title or ''} {page.h1 or ''} {page.meta_description or ''}")


def compute_local_seo_assessment(session: Session, *, site: Site) -> LocalSeoAssessment:
    facts = BusinessFacts.from_profile(site.business_profile)
    locations = list(
        session.execute(select(BusinessLocation).where(BusinessLocation.site_id == site.id, BusinessLocation.workspace_id == site.workspace_id)).scalars()
    )

    issues: list[str] = []
    evidence: dict[str, object] = {}

    present = sum(1 for f in COMPLETENESS_FIELDS if getattr(facts, f, None))
    completeness_score = round(present / len(COMPLETENESS_FIELDS) * 100, 1)
    if present < len(COMPLETENESS_FIELDS):
        issues.append("business_profile_incomplete")

    name_consistency_score = None
    address_consistency_score = None
    contact_consistency_score = None

    if locations:
        name_hits = address_hits = contact_hits = 0
        checked_contact = 0
        for loc in locations:
            page = session.get(Page, loc.location_page_id) if loc.location_page_id else None
            if page is None:
                issues.append(f"location_missing_page:{loc.name}")
                continue
            tokens = _page_text(page)
            name_tokens = term_tokens(facts.business_name)
            if name_tokens and phrase_in_tokens(name_tokens, tokens):
                name_hits += 1
            else:
                issues.append(f"name_mismatch:{loc.name}")
            city_tokens = term_tokens(loc.city)
            if city_tokens and phrase_in_tokens(city_tokens, tokens):
                address_hits += 1
            else:
                issues.append(f"address_mismatch:{loc.name}")
            if loc.phone:
                checked_contact += 1
                digits_only = "".join(ch for ch in loc.phone if ch.isdigit())
                page_digits = "".join(ch for ch in (page.visible_text_excerpt or "") if ch.isdigit())
                if digits_only and digits_only in page_digits:
                    contact_hits += 1
                else:
                    issues.append(f"contact_mismatch:{loc.name}")
        name_consistency_score = round(name_hits / len(locations) * 100, 1)
        address_consistency_score = round(address_hits / len(locations) * 100, 1)
        contact_consistency_score = round(contact_hits / checked_contact * 100, 1) if checked_contact else None
        evidence["locations_checked"] = len(locations)
    else:
        issues.append("no_business_locations_configured")

    components = {
        "completeness": completeness_score,
        "name_consistency": name_consistency_score,
        "address_consistency": address_consistency_score,
        "contact_consistency": contact_consistency_score,
    }
    available = [v for v in components.values() if v is not None]
    overall_score = round(sum(available) / len(available), 1) if available else None

    assessment = LocalSeoAssessment(
        workspace_id=site.workspace_id,
        site_id=site.id,
        overall_score=overall_score,
        name_consistency_score=name_consistency_score,
        address_consistency_score=address_consistency_score,
        contact_consistency_score=contact_consistency_score,
        completeness_score=completeness_score,
        issues=sorted(set(issues)),
        evidence=evidence,
        rule_version=RULE_VERSION,
        created_at=utcnow(),
    )
    session.add(assessment)
    session.flush()
    return assessment

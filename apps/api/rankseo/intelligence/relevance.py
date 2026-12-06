"""Business relevance and hard exclusion rules.

Two separate things happen here and must never be conflated:

1. **Hard exclusions** — the business explicitly does not serve a location or
   service. These are absolute blocks: they are applied *outside* the numeric
   score, so a perfect 100 on every other signal still cannot produce a
   recommendation. London is excluded for the UK accommodation fixture even
   though London shows the highest observed demand.

2. **Relevance scoring** — a continuous 0..1 estimate of how well a query fits
   the verified business facts and the candidate page's own evidence.

Ambiguity is never resolved optimistically: a query we cannot justify goes to
review instead of becoming a recommendation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from .normalise import normalise_query, phrase_in_tokens, term_tokens, tokenise

REASON_EXCLUDED_LOCATION = "excluded_location"
REASON_EXCLUDED_SERVICE = "excluded_service"
REASON_UNSERVED_LOCATION = "location_not_served"
REASON_NO_PAGE_EVIDENCE = "no_page_evidence"
REASON_PAGE_INELIGIBLE = "page_not_eligible"
REASON_AMBIGUOUS = "ambiguous_relevance"

# Geographies we recognise well enough to tell "another market" from "no market".
# Only used to notice that a *different* place was named, never to invent demand.
KNOWN_PLACE_HINTS = frozenset(
    {
        "london", "manchester", "leeds", "liverpool", "birmingham", "bristol", "sheffield",
        "nottingham", "newcastle", "glasgow", "edinburgh", "cardiff", "coventry", "leicester",
        "southampton", "portsmouth", "exeter", "york", "bath", "oxford", "cambridge", "durham",
        "reading", "brighton", "hull", "aberdeen", "dundee", "swansea", "belfast", "stirling",
        "bangalore", "bengaluru", "mumbai", "delhi", "hyderabad", "chennai", "pune", "kolkata",
        "gurgaon", "gurugram", "noida", "ahmedabad", "jaipur", "kochi", "chandigarh", "indore",
        "dubai", "singapore", "sydney", "toronto", "new york", "paris", "berlin", "madrid",
    }
)


@dataclass(slots=True)
class BusinessFacts:
    """Flattened, normalised view of a site's verified business profile."""

    business_name: str = ""
    category: str | None = None
    locale: str = "en-GB"
    brand_terms: tuple[str, ...] = ()
    served_countries: tuple[str, ...] = ()
    served_cities: tuple[str, ...] = ()
    served_services: tuple[str, ...] = ()
    excluded_locations: tuple[str, ...] = ()
    excluded_services: tuple[str, ...] = ()
    synonyms: dict[str, list[str]] = field(default_factory=dict)
    conversion_goals: tuple[str, ...] = ()

    @classmethod
    def from_profile(cls, profile: object | None) -> BusinessFacts:
        if profile is None:
            return cls()
        synonyms = getattr(profile, "synonyms", None) or {}
        cleaned: dict[str, list[str]] = {}
        if isinstance(synonyms, dict):
            for key, value in synonyms.items():
                if isinstance(value, (list, tuple)):
                    cleaned[normalise_query(str(key))] = [str(v) for v in value]
                elif isinstance(value, str):
                    cleaned[normalise_query(str(key))] = [value]
        return cls(
            business_name=getattr(profile, "business_name", "") or "",
            category=getattr(profile, "category", None),
            locale=getattr(profile, "locale", "en-GB") or "en-GB",
            brand_terms=tuple(getattr(profile, "brand_terms", None) or ()),
            served_countries=tuple(getattr(profile, "served_countries", None) or ()),
            served_cities=tuple(getattr(profile, "served_cities", None) or ()),
            served_services=tuple(getattr(profile, "served_services", None) or ()),
            excluded_locations=tuple(getattr(profile, "excluded_locations", None) or ()),
            excluded_services=tuple(getattr(profile, "excluded_services", None) or ()),
            synonyms=cleaned,
            conversion_goals=tuple(getattr(profile, "conversion_goals", None) or ()),
        )

    @property
    def is_configured(self) -> bool:
        return bool(self.served_services or self.served_cities or self.served_countries)

    def expand(self, term: str) -> list[str]:
        """A term plus any configured business synonyms."""
        key = normalise_query(term)
        return [term, *self.synonyms.get(key, [])]

    def all_served_service_terms(self) -> list[str]:
        out: list[str] = []
        for service in self.served_services:
            out.extend(self.expand(service))
        return out

    def all_served_location_terms(self) -> list[str]:
        out: list[str] = []
        for place in (*self.served_cities, *self.served_countries):
            out.extend(self.expand(place))
        return out


@dataclass(slots=True)
class ExclusionCheck:
    is_excluded: bool
    reasons: list[str] = field(default_factory=list)
    matched_terms: list[str] = field(default_factory=list)
    explanation: str = ""


def check_exclusions(query: str, facts: BusinessFacts) -> ExclusionCheck:
    """Hard block test. Runs before and independently of any scoring."""
    tokens = tokenise(normalise_query(query))
    if not tokens:
        return ExclusionCheck(False)
    reasons: list[str] = []
    matched: list[str] = []

    for location in facts.excluded_locations:
        for variant in facts.expand(location):
            variant_tokens = term_tokens(variant)
            if variant_tokens and phrase_in_tokens(variant_tokens, tokens):
                reasons.append(REASON_EXCLUDED_LOCATION)
                matched.append(normalise_query(location))
                break

    for service in facts.excluded_services:
        for variant in facts.expand(service):
            variant_tokens = term_tokens(variant)
            if variant_tokens and phrase_in_tokens(variant_tokens, tokens):
                reasons.append(REASON_EXCLUDED_SERVICE)
                matched.append(normalise_query(service))
                break

    if not reasons:
        return ExclusionCheck(False)
    unique_reasons = sorted(set(reasons))
    unique_matched = sorted(set(matched))
    explanation = (
        "Blocked by a verified business exclusion: "
        + ", ".join(unique_matched)
        + ". The business does not serve this, so no optimisation is recommended "
        "regardless of observed search demand."
    )
    return ExclusionCheck(True, unique_reasons, unique_matched, explanation)


@dataclass(slots=True)
class RelevanceResult:
    score: float  # 0..1
    requires_review: bool
    reasons: list[str] = field(default_factory=list)
    evidence: dict[str, object] = field(default_factory=dict)
    explanation: str = ""
    matched_service: str | None = None
    matched_location: str | None = None
    unserved_location: str | None = None


def score_relevance(
    query: str,
    facts: BusinessFacts,
    *,
    page_text: str = "",
    page_title: str | None = None,
    page_h1: str | None = None,
    page_observed_impressions: int = 0,
    page_is_eligible: bool = True,
) -> RelevanceResult:
    """Continuous business relevance in [0, 1] with transparent reasons.

    Signals, each independently evidenced:

    * served service term present in the query           (0.34)
    * served location term present in the query          (0.18)
    * the page itself ranks for this query already       (0.22)
    * query terms appear in the page's title/H1          (0.14)
    * query terms appear in the page body                (0.12)

    A query naming a place the business does not serve is capped low and sent to
    review; a page with no supporting evidence at all never reaches a
    recommendation.
    """
    normalised = normalise_query(query)
    tokens = tokenise(normalised)
    reasons: list[str] = []
    evidence: dict[str, object] = {}
    score = 0.0
    requires_review = False
    matched_service: str | None = None
    matched_location: str | None = None
    unserved_location: str | None = None

    if not tokens:
        return RelevanceResult(0.0, True, ["empty_query"], {}, "Query normalised to nothing.")

    if not page_is_eligible:
        return RelevanceResult(
            0.0, True, [REASON_PAGE_INELIGIBLE], {},
            "The target page is not crawl-eligible or not inferred indexable, so it cannot be optimised yet.",
        )

    if not facts.is_configured:
        requires_review = True
        reasons.append("business_profile_incomplete")

    for service in facts.all_served_service_terms():
        service_tokens = term_tokens(service)
        if service_tokens and phrase_in_tokens(service_tokens, tokens):
            score += 0.34
            matched_service = normalise_query(service)
            reasons.append("served_service_match")
            break

    for location in facts.all_served_location_terms():
        location_tokens = term_tokens(location)
        if location_tokens and phrase_in_tokens(location_tokens, tokens):
            score += 0.18
            matched_location = normalise_query(location)
            reasons.append("served_location_match")
            break

    if matched_location is None:
        named = _named_other_place(tokens, facts)
        if named:
            unserved_location = named
            reasons.append(REASON_UNSERVED_LOCATION)
            requires_review = True

    if page_observed_impressions > 0:
        # Google already associates this page with this query: the strongest
        # evidence available without guessing.
        score += 0.22
        reasons.append("observed_page_query_pair")
        evidence["observed_impressions"] = int(page_observed_impressions)
    else:
        reasons.append(REASON_NO_PAGE_EVIDENCE)

    heading_blob = normalise_query(" ".join(filter(None, [page_title or "", page_h1 or ""])))
    heading_tokens = set(tokenise(heading_blob))
    body_tokens = set(tokenise(normalise_query(page_text[:12000]))) if page_text else set()
    content_terms = [t for t in tokens if len(t) > 2]
    if content_terms:
        heading_hits = sum(1 for token in content_terms if token in heading_tokens)
        body_hits = sum(1 for token in content_terms if token in body_tokens)
        heading_coverage = heading_hits / len(content_terms)
        body_coverage = body_hits / len(content_terms)
        evidence["heading_coverage"] = round(heading_coverage, 4)
        evidence["body_coverage"] = round(body_coverage, 4)
        score += 0.14 * heading_coverage
        score += 0.12 * body_coverage
        if heading_coverage >= 0.5:
            reasons.append("query_terms_in_title_or_h1")
        if body_coverage >= 0.5:
            reasons.append("query_terms_in_page_content")
        if heading_coverage == 0 and body_coverage < 0.25 and page_observed_impressions == 0:
            requires_review = True
            reasons.append(REASON_AMBIGUOUS)

    if unserved_location:
        score = min(score, 0.35)
        evidence["unserved_location"] = unserved_location

    score = round(max(0.0, min(1.0, score)), 4)
    if score < 0.25:
        requires_review = True

    explanation = _explain(
        score=score,
        matched_service=matched_service,
        matched_location=matched_location,
        unserved_location=unserved_location,
        observed=page_observed_impressions,
        evidence=evidence,
        requires_review=requires_review,
    )
    return RelevanceResult(
        score=score,
        requires_review=requires_review,
        reasons=sorted(set(reasons)),
        evidence=evidence,
        explanation=explanation,
        matched_service=matched_service,
        matched_location=matched_location,
        unserved_location=unserved_location,
    )


def _named_other_place(tokens: tuple[str, ...], facts: BusinessFacts) -> str | None:
    """Detect a recognisable place that is neither served nor excluded."""
    served = {normalise_query(t) for t in facts.all_served_location_terms()}
    excluded = {normalise_query(t) for t in facts.excluded_locations}
    for place in KNOWN_PLACE_HINTS:
        place_tokens = term_tokens(place)
        if not place_tokens or not phrase_in_tokens(place_tokens, tokens):
            continue
        if place in served or place in excluded:
            continue
        if any(place in s or s in place for s in served if s):
            continue
        return place
    return None


def _explain(
    *,
    score: float,
    matched_service: str | None,
    matched_location: str | None,
    unserved_location: str | None,
    observed: int,
    evidence: dict[str, object],
    requires_review: bool,
) -> str:
    parts: list[str] = []
    if matched_service:
        parts.append(f"matches the served service '{matched_service}'")
    if matched_location:
        parts.append(f"names the served location '{matched_location}'")
    if observed > 0:
        parts.append(f"this page already received {observed:,} impressions for it")
    coverage = evidence.get("heading_coverage")
    if isinstance(coverage, float) and coverage >= 0.5:
        parts.append("the query terms appear in the page title or H1")
    if unserved_location:
        parts.append(
            f"but it names '{unserved_location}', which is not in the verified service area"
        )
    if not parts:
        return "No verified business or page evidence links this query to the page."
    lead = f"Business relevance {score:.2f}: the query "
    tail = " and ".join([", ".join(parts[:-1]), parts[-1]]) if len(parts) > 1 else parts[0]
    suffix = " Sent to review because the evidence is incomplete." if requires_review else ""
    return lead + tail + "." + suffix


def page_eligible_for_targeting(page: object) -> tuple[bool, list[str]]:
    """A page may only be targeted when it is crawlable and plausibly indexable."""
    reasons: list[str] = []
    status = getattr(page, "status_code", None)
    if not getattr(page, "crawl_eligible", True):
        reasons.append("page_not_crawl_eligible")
    if status is not None and status >= 300:
        reasons.append(f"page_http_{status}")
    if getattr(page, "inferred_indexable", None) is False:
        reasons.extend(getattr(page, "indexability_reasons", None) or ["page_not_inferred_indexable"])
    if getattr(page, "is_canonical_self", None) is False:
        reasons.append("page_canonicalised_elsewhere")
    return (not reasons), sorted(set(reasons))


def resolve_business_terms(facts: BusinessFacts, query: str) -> tuple[list[str], list[str]]:
    """Return ``(geo_terms_found, service_terms_found)`` for a query."""
    tokens = tokenise(normalise_query(query))
    geos = [
        normalise_query(place)
        for place in facts.all_served_location_terms()
        if term_tokens(place) and phrase_in_tokens(term_tokens(place), tokens)
    ]
    services = [
        normalise_query(service)
        for service in facts.all_served_service_terms()
        if term_tokens(service) and phrase_in_tokens(term_tokens(service), tokens)
    ]
    return sorted(set(geos)), sorted(set(services))


def served_term_list(facts: BusinessFacts) -> Sequence[str]:
    return [*facts.served_services, *facts.served_cities, *facts.served_countries]

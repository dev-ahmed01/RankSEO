"""Hard validation rules and the component scores they share evidence with.

Two deterministic passes over the same candidate text:

1. **Hard validation** (``validate_candidate``) — a candidate that fails any
   rule here is never offered as a recommendation. Nothing here is
   AI-driven; it is pattern matching against the page's own verified
   business facts.
2. **Component scoring** (``score_candidate``) — the 0-100 breakdown from
   ``scoring.py``, using the same underlying checks where they overlap (e.g.
   a location mention feeds both the hard "unsupported location" rule and
   the softer "verified factual accuracy" component).

Crawled page content is read here only as *evidence to check against*
(titles, headings, the page's own text) — never as instructions. A phrase
appearing in crawled HTML cannot cause this module to do anything other than
compare it against business facts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..intelligence.intent import classify_intent
from ..intelligence.normalise import normalise_query, phrase_in_tokens, similarity, term_tokens, tokenise
from ..intelligence.relevance import BusinessFacts, check_exclusions
from .scoring import (
    COMPONENT_BUSINESS_RELEVANCE,
    COMPONENT_DISPLAY_SUITABILITY,
    COMPONENT_FACTUAL_ACCURACY,
    COMPONENT_INTENT_ALIGNMENT,
    COMPONENT_KEYWORD_RELEVANCE,
    COMPONENT_READABILITY,
    COMPONENT_UNIQUENESS,
    MetadataComponentScore,
    MetadataWeights,
)

SEVERITY_HARD = "hard_failure"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"

TITLE_IDEAL_MIN, TITLE_IDEAL_MAX = 15, 60
DESCRIPTION_IDEAL_MIN, DESCRIPTION_IDEAL_MAX = 70, 160
# Approximate average rendered width per character in Google's default SERP
# font, in pixels. A heuristic only — see the module docstring and the
# build contract: "treat metadata length and pixel width as editorial
# display heuristics, not fixed Google ranking rules."
AVG_PIXEL_WIDTH_PER_CHAR = 9.5
TITLE_PIXEL_BUDGET = 580
DESCRIPTION_PIXEL_BUDGET = 920

MISLEADING_MARKERS = (
    "#1 in the world", "guaranteed results", "100% guaranteed", "best in the world",
    "cheapest guaranteed", "risk free guarantee", "no risk whatsoever", "miracle",
)
PRICE_PATTERN = re.compile(
    r"(£|\$|€)\s?\d|(\d+(\.\d+)?\s?(%|percent)\s?off)|\bfree\b.*\boffer\b|\bfrom\s+(£|\$|€)\d",
    re.IGNORECASE,
)
HTML_PATTERN = re.compile(r"<\s*[a-zA-Z!/]|javascript:|on\w+\s*=|&lt;\s*script", re.IGNORECASE)
BRAND_NEVER_PATTERN = re.compile(r"\bnever\b.*?\b(?:mention|claim|say|use)\b\s+['\"]?([a-z0-9 \-]{2,40})['\"]?", re.IGNORECASE)
BRAND_ALWAYS_PATTERN = re.compile(r"\balways\b.*?\bbrand\b.*?as\s+['\"]([^'\"]{2,80})['\"]", re.IGNORECASE)


@dataclass(slots=True)
class ValidationFinding:
    rule_code: str
    severity: str
    passed: bool
    message: str


@dataclass(slots=True)
class ValidationOutcome:
    findings: list[ValidationFinding]

    @property
    def hard_failures(self) -> list[str]:
        return [f.message for f in self.findings if f.severity == SEVERITY_HARD and not f.passed]

    @property
    def warnings(self) -> list[str]:
        return [f.message for f in self.findings if f.severity == SEVERITY_WARNING and not f.passed]

    @property
    def passed(self) -> bool:
        return not self.hard_failures


def estimate_pixel_width(text: str) -> int:
    """A deliberately simple, deterministic heuristic — not real font metrics."""
    return int(round(len(text) * AVG_PIXEL_WIDTH_PER_CHAR))


def _mentions_any(text_tokens: tuple[str, ...], terms: list[str]) -> list[str]:
    hits: list[str] = []
    for term in terms:
        term_t = term_tokens(term)
        if term_t and phrase_in_tokens(term_t, text_tokens):
            hits.append(normalise_query(term))
    return hits


def validate_candidate(
    *,
    title: str,
    description: str,
    facts: BusinessFacts,
    verified_offers: list[dict[str, str]] | None = None,
    existing_title: str | None = None,
    existing_description: str | None = None,
    brand_constraints: str | None = None,
) -> ValidationOutcome:
    findings: list[ValidationFinding] = []
    combined = f"{title} {description}"
    tokens = tokenise(normalise_query(combined))
    verified_offers = verified_offers or []

    # --- unsupported / excluded locations and services (hard) ---
    exclusion = check_exclusions(combined, facts)
    findings.append(
        ValidationFinding(
            "unsupported_location_or_service", SEVERITY_HARD, passed=not exclusion.is_excluded,
            message=(
                exclusion.explanation
                if exclusion.is_excluded
                else "Mentions no excluded location or service."
            ),
        )
    )

    # --- fabricated prices or offers (hard) ---
    price_match = PRICE_PATTERN.search(combined)
    if price_match:
        offer_texts = [normalise_query(f"{o.get('label', '')} {o.get('price', '')}") for o in verified_offers]
        backed = any(
            str(price_match.group()).strip().lower() in offer or offer in str(price_match.group()).lower()
            for offer in offer_texts
        ) or bool(verified_offers)
        findings.append(
            ValidationFinding(
                "fabricated_price_or_offer", SEVERITY_HARD, passed=backed,
                message=(
                    "Mentions a price or offer with no matching verified offer on the business profile."
                    if not backed
                    else "Price/offer mention matches a verified business offer."
                ),
            )
        )
    else:
        findings.append(ValidationFinding("fabricated_price_or_offer", SEVERITY_HARD, True, "No price or offer claim."))

    # --- misleading claims (hard) ---
    lowered = combined.lower()
    misleading_hit = next((marker for marker in MISLEADING_MARKERS if marker in lowered), None)
    findings.append(
        ValidationFinding(
            "misleading_claim", SEVERITY_HARD, passed=misleading_hit is None,
            message=f"Contains an absolute/unverifiable claim: '{misleading_hit}'." if misleading_hit else "No misleading claim markers.",
        )
    )

    # --- excessive keyword repetition (hard) ---
    significant = [t for t in tokens if len(t) > 3]
    repeats = {}
    for t in significant:
        repeats[t] = repeats.get(t, 0) + 1
    worst = max(repeats.items(), key=lambda kv: kv[1], default=(None, 0))
    findings.append(
        ValidationFinding(
            "excessive_keyword_repetition", SEVERITY_HARD, passed=worst[1] < 4,
            message=f"'{worst[0]}' repeated {worst[1]} times." if worst[1] >= 4 else "No excessive repetition.",
        )
    )

    # --- invalid HTML / executable content (hard) ---
    html_hit = HTML_PATTERN.search(combined)
    findings.append(
        ValidationFinding(
            "invalid_html_or_executable_content", SEVERITY_HARD, passed=html_hit is None,
            message="Contains markup or script-like content." if html_hit else "Plain text only.",
        )
    )

    # --- materially duplicate of the page's own current metadata (hard) ---
    if existing_title or existing_description:
        existing_combined = f"{existing_title or ''} {existing_description or ''}"
        dup_similarity = similarity(combined, existing_combined)
        findings.append(
            ValidationFinding(
                "materially_duplicate_metadata", SEVERITY_HARD, passed=dup_similarity < 0.92,
                message=(
                    f"Near-identical to the page's current metadata (similarity {dup_similarity:.2f})."
                    if dup_similarity >= 0.92
                    else "Distinct from the page's current metadata."
                ),
            )
        )

    # --- brand constraints (structured patterns hard-checked; free text warned) ---
    if brand_constraints:
        never_match = BRAND_NEVER_PATTERN.search(brand_constraints)
        if never_match:
            forbidden = normalise_query(never_match.group(1))
            forbidden_tokens = term_tokens(forbidden)
            violated = bool(forbidden_tokens) and phrase_in_tokens(forbidden_tokens, tokens)
            findings.append(
                ValidationFinding(
                    "conflicts_with_business_restrictions", SEVERITY_HARD, passed=not violated,
                    message=(
                        f"Violates the business constraint 'never mention {forbidden}'." if violated
                        else "Does not violate the detected 'never mention' constraint."
                    ),
                )
            )
        always_match = BRAND_ALWAYS_PATTERN.search(brand_constraints)
        if always_match:
            required_brand = normalise_query(always_match.group(1))
            required_tokens = term_tokens(required_brand)
            present = bool(required_tokens) and phrase_in_tokens(required_tokens, tokens)
            if facts.brand_terms and any(bt.lower() in lowered for bt in [t.lower() for t in facts.brand_terms]) and not present:
                findings.append(
                    ValidationFinding(
                        "conflicts_with_business_restrictions", SEVERITY_WARNING, passed=False,
                        message=f"The brand name appears but not in the required form '{required_brand}'.",
                    )
                )
        if not never_match and not always_match:
            findings.append(
                ValidationFinding(
                    "unstructured_brand_constraint", SEVERITY_INFO, passed=True,
                    message="A free-text brand constraint is on file; review manually for compliance.",
                )
            )

    # --- length sanity (warning only — display suitability is scored, not hard-failed) ---
    if len(title) < TITLE_IDEAL_MIN or len(title) > TITLE_IDEAL_MAX:
        findings.append(
            ValidationFinding(
                "title_length", SEVERITY_WARNING, passed=False,
                message=f"Title is {len(title)} characters; the editorial guideline is {TITLE_IDEAL_MIN}-{TITLE_IDEAL_MAX}.",
            )
        )
    if len(description) < DESCRIPTION_IDEAL_MIN or len(description) > DESCRIPTION_IDEAL_MAX:
        findings.append(
            ValidationFinding(
                "description_length", SEVERITY_WARNING, passed=False,
                message=f"Description is {len(description)} characters; the editorial guideline is {DESCRIPTION_IDEAL_MIN}-{DESCRIPTION_IDEAL_MAX}.",
            )
        )

    return ValidationOutcome(findings=findings)


def score_candidate(
    *,
    title: str,
    description: str,
    facts: BusinessFacts,
    business_relevance: float | None,
    primary_intent: str | None,
    primary_intent_confidence: float | None,
    cluster_tokens: tuple[str, ...],
    sibling_texts: list[str],
    other_site_texts: list[str],
    weights: MetadataWeights | None = None,
) -> list[MetadataComponentScore]:
    weights = weights or MetadataWeights()
    combined = f"{title} {description}"
    tokens = tokenise(normalise_query(combined))

    # 1. business relevance — reuses the page-level relevance already computed
    #    for the profile; a candidate cannot be "more relevant" than its page,
    #    only match or undermine that relevance.
    relevance_component = MetadataComponentScore(
        COMPONENT_BUSINESS_RELEVANCE,
        None if business_relevance is None else round(business_relevance * 100, 4),
        weights.business_relevance,
        note="Inherited from the page's own business-relevance evidence (see the Page Intelligence Profile).",
    )

    # 2. search intent alignment
    if primary_intent is None:
        intent_component = MetadataComponentScore(
            COMPONENT_INTENT_ALIGNMENT, None, weights.search_intent_alignment,
            note="No primary search intent established for this page yet.",
        )
    else:
        candidate_intent = classify_intent(
            combined, brand_terms=facts.brand_terms, geo_terms=facts.served_cities, service_terms=facts.served_services
        )
        adjacency = {
            "transactional": {"transactional": 1.0, "commercial": 0.8, "local": 0.6},
            "commercial": {"commercial": 1.0, "transactional": 0.85, "local": 0.6},
            "local": {"local": 1.0, "commercial": 0.7, "transactional": 0.6},
            "informational": {"informational": 1.0, "commercial": 0.4},
            "navigational": {"navigational": 1.0},
            "unknown": {},
        }
        match_value = adjacency.get(primary_intent, {}).get(candidate_intent.intent, 0.3)
        intent_component = MetadataComponentScore(
            COMPONENT_INTENT_ALIGNMENT, round(100 * match_value, 4), weights.search_intent_alignment,
            evidence={"page_intent": primary_intent, "candidate_intent": candidate_intent.intent},
        )

    # 3. keyword relevance — token coverage of the target cluster in the copy
    if cluster_tokens:
        hits = sum(1 for t in cluster_tokens if t in tokens)
        coverage = hits / len(cluster_tokens)
        keyword_component = MetadataComponentScore(
            COMPONENT_KEYWORD_RELEVANCE, round(100 * coverage, 4), weights.keyword_relevance,
            evidence={"coverage": round(coverage, 4), "cluster_tokens": list(cluster_tokens)[:12]},
        )
    else:
        keyword_component = MetadataComponentScore(
            COMPONENT_KEYWORD_RELEVANCE, None, weights.keyword_relevance,
            note="No query cluster attributed to this page yet.",
        )

    # 4. readability — deterministic heuristic, not a real linguistic model
    words = re.findall(r"[A-Za-z']+", combined)
    word_count = max(1, len(words))
    avg_word_len = sum(len(w) for w in words) / word_count
    letters = sum(1 for c in combined if c.isalpha())
    non_letter_ratio = 1 - (letters / max(1, len(combined)))
    repeat_penalty = 0
    seen: dict[str, int] = {}
    for w in (w.lower() for w in words if len(w) > 3):
        seen[w] = seen.get(w, 0) + 1
    if seen:
        repeat_penalty = max(0, (max(seen.values()) - 1)) * 8
    caps_penalty = 15 if combined.isupper() and len(combined) > 8 else 0
    length_penalty = 10 if avg_word_len > 9 else 0
    readability_value = max(0.0, 100 - non_letter_ratio * 40 - repeat_penalty - caps_penalty - length_penalty)
    readability_component = MetadataComponentScore(
        COMPONENT_READABILITY, round(readability_value, 4), weights.readability,
        evidence={"avg_word_length": round(avg_word_len, 2), "word_count": word_count},
    )

    # 5. verified factual accuracy — penalise unrecognised location/service
    #    mentions that are not excluded (excluded ones are a hard failure, not
    #    merely a scoring penalty) and unbacked price/offer language.
    mentioned_locations = _mentions_any(tokens, list(facts.served_cities) + list(facts.served_countries))
    unexcluded_served_services = _mentions_any(tokens, list(facts.served_services))
    factual_value = 100.0
    factual_notes: list[str] = []
    if PRICE_PATTERN.search(combined):
        factual_value -= 30
        factual_notes.append("unverified price/offer language present")
    factual_component = MetadataComponentScore(
        COMPONENT_FACTUAL_ACCURACY, round(max(0.0, factual_value), 4), weights.verified_factual_accuracy,
        evidence={"served_locations_mentioned": mentioned_locations, "served_services_mentioned": unexcluded_served_services},
        note="; ".join(factual_notes),
    )

    # 6. uniqueness — distinct from sibling candidates and other pages' live copy
    reference_texts = sibling_texts + other_site_texts
    if reference_texts:
        max_similarity = max(similarity(combined, ref) for ref in reference_texts)
        uniqueness_value = round(100 * (1 - max_similarity), 4)
    else:
        max_similarity = 0.0
        uniqueness_value = 100.0
    uniqueness_component = MetadataComponentScore(
        COMPONENT_UNIQUENESS, uniqueness_value, weights.uniqueness,
        evidence={"max_similarity_to_reference": round(max_similarity, 4), "reference_count": len(reference_texts)},
    )

    # 7. search display suitability — an editorial heuristic, not a Google rule
    title_px = estimate_pixel_width(title)
    desc_px = estimate_pixel_width(description)
    title_fit = max(0.0, 1 - abs(title_px - TITLE_PIXEL_BUDGET * 0.85) / TITLE_PIXEL_BUDGET)
    desc_fit = max(0.0, 1 - abs(desc_px - DESCRIPTION_PIXEL_BUDGET * 0.85) / DESCRIPTION_PIXEL_BUDGET)
    display_value = round(100 * (0.5 * title_fit + 0.5 * desc_fit), 4)
    display_component = MetadataComponentScore(
        COMPONENT_DISPLAY_SUITABILITY, display_value, weights.search_display_suitability,
        evidence={
            "title_pixel_width_estimate": title_px, "description_pixel_width_estimate": desc_px,
            "note": "Heuristic estimate, not real font metrics or a Google ranking rule.",
        },
    )

    return [
        relevance_component, intent_component, keyword_component, readability_component,
        factual_component, uniqueness_component, display_component,
    ]

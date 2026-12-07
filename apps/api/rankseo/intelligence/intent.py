"""Deterministic search-intent and brand classification.

Intent labels: commercial, transactional, local, informational, navigational,
unknown. Each classification returns a confidence derived from how many
independent signals fired, and the matched signals are returned as evidence so
the UI can explain the label.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from .normalise import normalise_query, phrase_in_tokens, term_tokens, tokenise

INTENT_TRANSACTIONAL = "transactional"
INTENT_COMMERCIAL = "commercial"
INTENT_LOCAL = "local"
INTENT_INFORMATIONAL = "informational"
INTENT_NAVIGATIONAL = "navigational"
INTENT_UNKNOWN = "unknown"

# Commercial value ordering used by scoring (see docs/scoring.md).
INTENT_COMMERCIAL_VALUE = {
    INTENT_TRANSACTIONAL: 1.00,
    INTENT_COMMERCIAL: 0.85,
    INTENT_LOCAL: 0.70,
    INTENT_NAVIGATIONAL: 0.35,
    INTENT_INFORMATIONAL: 0.25,
    INTENT_UNKNOWN: 0.40,
}

TRANSACTIONAL_TERMS = frozenset(
    {
        "book", "booking", "buy", "order", "hire", "rent", "reserve", "reservation", "apply",
        "signup", "subscribe", "quote", "enquire", "enquiry", "inquiry", "register", "checkout",
        "available", "availability", "vacancy", "move in", "contact",
    }
)

COMMERCIAL_TERMS = frozenset(
    {
        "price", "cost", "cheap", "cheapest", "affordable", "budget", "deal", "offer", "discount",
        "best", "top", "compare", "comparison", "vs", "review", "rating", "provider", "company",
        "service", "package", "plan", "monthly", "weekly", "per month", "per week", "fee", "rates",
        "luxury", "premium", "near", "find",
    }
)

LOCAL_TERMS = frozenset(
    {
        "near me", "nearby", "near", "in", "around", "local", "closest", "close to", "within",
        "city centre", "city center", "walking distance", "address", "directions", "location",
    }
)

INFORMATIONAL_TERMS = frozenset(
    {
        "how", "what", "why", "when", "where", "who", "guide", "tips", "ideas", "examples",
        "meaning", "definition", "explained", "difference", "tutorial", "checklist", "template",
        "requirements", "rules", "law", "legal", "process", "steps", "can i", "do i need",
        "is it", "should i", "vs", "history",
    }
)

MULTIWORD_SIGNALS = {
    INTENT_LOCAL: ("near me", "close to", "city centre", "city center", "walking distance", "next to"),
    INTENT_COMMERCIAL: ("per month", "per week", "how much", "best value"),
    INTENT_TRANSACTIONAL: ("move in", "book now", "apply now", "sign up"),
    INTENT_INFORMATIONAL: ("can i", "do i need", "is it", "should i", "how to", "what is"),
}


@dataclass(slots=True)
class IntentResult:
    intent: str
    confidence: float
    signals: list[str] = field(default_factory=list)
    scores: dict[str, float] = field(default_factory=dict)

    @property
    def commercial_value(self) -> float:
        return INTENT_COMMERCIAL_VALUE.get(self.intent, 0.4)


def classify_intent(
    query: str,
    *,
    brand_terms: Sequence[str] = (),
    geo_terms: Sequence[str] = (),
    service_terms: Sequence[str] = (),
) -> IntentResult:
    normalised = normalise_query(query)
    if not normalised:
        return IntentResult(INTENT_UNKNOWN, 0.0, ["empty_query"])
    tokens = tokenise(normalised)
    token_set = set(tokens)
    scores: dict[str, float] = {
        INTENT_TRANSACTIONAL: 0.0,
        INTENT_COMMERCIAL: 0.0,
        INTENT_LOCAL: 0.0,
        INTENT_INFORMATIONAL: 0.0,
        INTENT_NAVIGATIONAL: 0.0,
    }
    signals: list[str] = []

    if is_branded(query, brand_terms):
        scores[INTENT_NAVIGATIONAL] += 2.0
        signals.append("brand_term_present")

    for label, terms in (
        (INTENT_TRANSACTIONAL, TRANSACTIONAL_TERMS),
        (INTENT_COMMERCIAL, COMMERCIAL_TERMS),
        (INTENT_INFORMATIONAL, INFORMATIONAL_TERMS),
        (INTENT_LOCAL, LOCAL_TERMS),
    ):
        for term in terms:
            if " " in term:
                continue
            if term in token_set:
                scores[label] += 1.0
                signals.append(f"{label}:{term}")

    for label, phrases in MULTIWORD_SIGNALS.items():
        for phrase in phrases:
            if phrase_in_tokens(term_tokens(phrase), tokens):
                scores[label] += 1.5
                signals.append(f"{label}:'{phrase}'")

    # A geography the business actually serves is a strong local signal.
    for geo in geo_terms:
        geo_tokens = term_tokens(geo)
        if geo_tokens and phrase_in_tokens(geo_tokens, tokens):
            scores[INTENT_LOCAL] += 1.5
            signals.append(f"geo:{normalise_query(geo)}")
            break

    # A named service plus any commercial modifier is commercial, not informational.
    service_hit = False
    for service in service_terms:
        service_tokens = term_tokens(service)
        if service_tokens and phrase_in_tokens(service_tokens, tokens):
            service_hit = True
            signals.append(f"service:{normalise_query(service)}")
            break
    if service_hit and scores[INTENT_INFORMATIONAL] == 0:
        scores[INTENT_COMMERCIAL] += 1.0

    # Questions are informational unless an explicit transactional verb appears.
    if tokens and tokens[0] in ("how", "what", "why", "when", "who", "which"):
        scores[INTENT_INFORMATIONAL] += 1.0
        signals.append("leading_question_word")

    total = sum(scores.values())
    if total == 0:
        return IntentResult(INTENT_UNKNOWN, 0.2, ["no_intent_signal"], scores)

    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    top_label, top_score = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
    if top_score == 0:
        return IntentResult(INTENT_UNKNOWN, 0.2, signals, scores)

    # Confidence: share of signal mass, discounted when the runner-up is close.
    share = top_score / total
    margin = (top_score - runner_up) / top_score if top_score else 0.0
    confidence = round(min(0.95, 0.35 + 0.4 * share + 0.25 * margin), 4)

    # Transactional outranks commercial when both fire strongly.
    if (
        top_label == INTENT_COMMERCIAL
        and scores[INTENT_TRANSACTIONAL] >= top_score - 0.5
        and scores[INTENT_TRANSACTIONAL] > 0
    ):
        top_label = INTENT_TRANSACTIONAL
    # Local only wins outright if nothing commercial fired; otherwise it modifies.
    if top_label == INTENT_LOCAL and scores[INTENT_TRANSACTIONAL] + scores[INTENT_COMMERCIAL] > top_score:
        top_label = (
            INTENT_TRANSACTIONAL
            if scores[INTENT_TRANSACTIONAL] >= scores[INTENT_COMMERCIAL]
            else INTENT_COMMERCIAL
        )
    return IntentResult(top_label, confidence, sorted(set(signals))[:12], scores)


def is_branded(query: str, brand_terms: Sequence[str]) -> bool | None:
    """True/False when brand terms are configured, None when they are not."""
    if not brand_terms:
        return None
    tokens = tokenise(normalise_query(query))
    if not tokens:
        return False
    for brand in brand_terms:
        brand_tokens = term_tokens(brand)
        if brand_tokens and phrase_in_tokens(brand_tokens, tokens):
            return True
    return False

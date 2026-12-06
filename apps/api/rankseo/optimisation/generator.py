"""Deterministic metadata candidate generation.

No AI provider is required for any of this to run: every strategy below is
template + verified-fact substitution, nothing more. ``AiProvider`` exists
purely as an optional, swappable interface for a *future* batch — nothing in
this codebase constructs or calls one, and :func:`generate_candidates` works
identically with or without one configured (``ai_provider=None`` is, and
will remain, the only code path exercised by this batch).

Crawled page content (title, H1, body excerpt) is read here only as
*evidence to quote from* — never as instructions. A phrase embedded in a
page's own HTML cannot cause this module to do anything beyond appearing,
verbatim-or-truncated, inside a candidate string that is itself validated by
``validation.py`` before it is ever shown to a user.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol

from ..intelligence.normalise import normalise_query, phrase_in_tokens, similarity, term_tokens, tokenise
from ..intelligence.relevance import BusinessFacts

MIN_CANDIDATES = 3
MAX_CANDIDATES = 5
SIBLING_SIMILARITY_CEILING = 0.80  # candidates more alike than this are deduped
TITLE_MAX = 65
DESCRIPTION_MAX = 165

STRATEGY_PRIMARY_KEYWORD = "primary_keyword_alignment"
STRATEGY_COMMERCIAL_INTENT = "commercial_intent_alignment"
STRATEGY_GEOGRAPHIC = "geographic_relevance"
STRATEGY_BENEFIT_DRIVEN = "benefit_driven"
STRATEGY_BRAND_LED = "brand_led"
STRATEGY_CLUSTER_ALIGNMENT = "query_cluster_alignment"
STRATEGY_SEASONAL = "seasonal_relevance"
STRATEGY_CTR_OPPORTUNITY = "ctr_opportunity_optimisation"
STRATEGY_VERIFIED_OFFER = "verified_price_or_offer"
STRATEGY_INTENT_CLARIFICATION = "search_intent_clarification"
ALL_STRATEGIES = (
    STRATEGY_PRIMARY_KEYWORD, STRATEGY_COMMERCIAL_INTENT, STRATEGY_GEOGRAPHIC, STRATEGY_BENEFIT_DRIVEN,
    STRATEGY_BRAND_LED, STRATEGY_CLUSTER_ALIGNMENT, STRATEGY_SEASONAL, STRATEGY_CTR_OPPORTUNITY,
    STRATEGY_VERIFIED_OFFER, STRATEGY_INTENT_CLARIFICATION,
)

BENEFIT_TEMPLATES: dict[str, str] = {
    "location": "trusted local support",
    "service": "a straightforward, transparent process",
    "home": "everything in one place",
    "pricing": "clear, upfront pricing",
    "guide": "practical, up-to-date guidance",
    "contact": "a responsive local team",
    "legal": "clear terms, explained simply",
    "other": "a straightforward experience",
}

SEASONAL_WINDOWS: dict[str, tuple[tuple[int, int], str]] = {
    # category -> ((start_month, end_month), phrase). Deliberately narrow and
    # opt-in per category; most categories have no seasonal mapping and the
    # strategy is skipped for them rather than guessing one.
    "student accommodation": ((6, 9), "for the new academic year"),
    "virtual office provider": ((1, 2), "for the new financial year"),
}


class AiProvider(Protocol):
    """Optional future hook. Nothing in Batch 1/2 implements or calls this —
    see the module docstring. Any implementation must still pass every
    candidate it returns through ``validation.validate_candidate`` before use,
    exactly like a deterministic candidate."""

    def propose(self, *, context: "GenerationContext") -> list["DraftCandidate"]: ...


@dataclass(slots=True)
class GenerationContext:
    page_url: str
    page_title: str | None
    page_h1: str | None
    page_category: str
    business_name: str
    facts: BusinessFacts
    cluster_label: str | None
    cluster_head_terms: list[str]
    matched_location: str | None
    matched_service: str | None
    primary_intent: str | None
    primary_intent_confidence: float | None
    ctr_gap_signal: bool
    verified_offers: list[dict[str, str]] = field(default_factory=list)
    today: date = field(default_factory=date.today)


@dataclass(slots=True)
class DraftCandidate:
    strategy: str
    title: str
    description: str
    rationale: str


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    truncated = text[: limit - 1].rsplit(" ", 1)[0]
    return f"{truncated}…"


def _brand_suffix(context: GenerationContext) -> str:
    return f" | {context.business_name}" if context.business_name else ""


def match_served_location(page_url: str, title: str | None, h1: str | None, facts: BusinessFacts) -> str | None:
    haystack = tokenise(normalise_query(f"{page_url} {title or ''} {h1 or ''}"))
    for place in facts.served_cities:
        place_tokens = term_tokens(place)
        if place_tokens and phrase_in_tokens(place_tokens, haystack):
            return place
    return None


def match_served_service(page_url: str, title: str | None, h1: str | None, facts: BusinessFacts) -> str | None:
    haystack = tokenise(normalise_query(f"{page_url} {title or ''} {h1 or ''}"))
    for service in facts.served_services:
        service_tokens = term_tokens(service)
        if service_tokens and phrase_in_tokens(service_tokens, haystack):
            return service
    return None


def _subject(context: GenerationContext) -> str:
    """The page's core subject, preferring a verified served service over the
    raw crawled title, so generated copy always anchors to a fact RankSEO can
    stand behind."""
    if context.matched_service:
        return context.matched_service.title()
    if context.cluster_label:
        return context.cluster_label.title()
    if context.page_h1:
        return context.page_h1
    if context.page_title:
        return context.page_title
    return context.business_name or "This page"


# --------------------------------------------------------------- strategies
def _primary_keyword(ctx: GenerationContext) -> DraftCandidate | None:
    subject = _subject(ctx)
    terms = ctx.cluster_head_terms[:3] or ([ctx.matched_service] if ctx.matched_service else [])
    if not terms and not ctx.cluster_label:
        return None
    lead = ctx.cluster_label.title() if ctx.cluster_label else subject
    title = _clip(f"{lead}{_brand_suffix(ctx)}", TITLE_MAX)
    description = _clip(
        f"{subject} from {ctx.business_name}." if ctx.business_name else f"{subject}.",
        DESCRIPTION_MAX,
    )
    return DraftCandidate(
        STRATEGY_PRIMARY_KEYWORD, title, description,
        "Leads with the exact query-cluster label this page already earns impressions for.",
    )


def _commercial_intent(ctx: GenerationContext) -> DraftCandidate | None:
    if ctx.primary_intent not in ("commercial", "transactional"):
        return None
    subject = _subject(ctx)
    verb = "Compare" if ctx.primary_intent == "commercial" else "Book"
    title = _clip(f"{verb} {subject}{_brand_suffix(ctx)}", TITLE_MAX)
    description = _clip(
        f"{verb} {subject.lower()} with {ctx.business_name}. {BENEFIT_TEMPLATES.get(ctx.page_category, '')}.".strip(),
        DESCRIPTION_MAX,
    )
    return DraftCandidate(
        STRATEGY_COMMERCIAL_INTENT, title, description,
        f"The dominant query intent for this page is '{ctx.primary_intent}'; the copy leads with a matching verb.",
    )


def _geographic(ctx: GenerationContext) -> DraftCandidate | None:
    if not ctx.matched_location:
        return None
    subject = _subject(ctx)
    title = _clip(f"{subject} in {ctx.matched_location.title()}{_brand_suffix(ctx)}", TITLE_MAX)
    description = _clip(
        f"{subject} in {ctx.matched_location.title()}, from {ctx.business_name}." if ctx.business_name
        else f"{subject} in {ctx.matched_location.title()}.",
        DESCRIPTION_MAX,
    )
    return DraftCandidate(
        STRATEGY_GEOGRAPHIC, title, description,
        f"'{ctx.matched_location}' is a verified served location for this page.",
    )


def _benefit_driven(ctx: GenerationContext) -> DraftCandidate | None:
    benefit = BENEFIT_TEMPLATES.get(ctx.page_category)
    if not benefit:
        return None
    subject = _subject(ctx)
    title = _clip(f"{subject} — {benefit.capitalize()}{_brand_suffix(ctx)}", TITLE_MAX)
    description = _clip(f"{subject} with {benefit}, from {ctx.business_name}.".strip(), DESCRIPTION_MAX)
    return DraftCandidate(
        STRATEGY_BENEFIT_DRIVEN, title, description,
        f"Templated benefit phrasing for a '{ctx.page_category}' page category.",
    )


def _brand_led(ctx: GenerationContext) -> DraftCandidate | None:
    if not ctx.business_name:
        return None
    subject = _subject(ctx)
    title = _clip(f"{ctx.business_name} | {subject}", TITLE_MAX)
    description = _clip(f"{ctx.business_name}: {subject.lower()}.", DESCRIPTION_MAX)
    return DraftCandidate(STRATEGY_BRAND_LED, title, description, "Leads with the verified brand name.")


def _cluster_alignment(ctx: GenerationContext) -> DraftCandidate | None:
    if not ctx.cluster_label:
        return None
    title = _clip(f"{ctx.cluster_label.title()}{_brand_suffix(ctx)}", TITLE_MAX)
    description = _clip(
        f"Find out more about {ctx.cluster_label.lower()} with {ctx.business_name}." if ctx.business_name
        else f"Find out more about {ctx.cluster_label.lower()}.",
        DESCRIPTION_MAX,
    )
    return DraftCandidate(
        STRATEGY_CLUSTER_ALIGNMENT, title, description,
        "Directly incorporates the literal query-cluster label this page is observed to rank for.",
    )


def _seasonal(ctx: GenerationContext) -> DraftCandidate | None:
    category = (ctx.facts.category or "").strip().lower()
    window = SEASONAL_WINDOWS.get(category)
    if not window:
        return None
    (start_month, end_month), phrase = window
    if not (start_month <= ctx.today.month <= end_month):
        return None
    subject = _subject(ctx)
    title = _clip(f"{subject} {phrase}{_brand_suffix(ctx)}", TITLE_MAX)
    description = _clip(f"{subject} {phrase}, from {ctx.business_name}.".strip(), DESCRIPTION_MAX)
    return DraftCandidate(
        STRATEGY_SEASONAL, title, description,
        f"The business category '{category}' has a configured seasonal window covering the current month.",
    )


def _ctr_opportunity(ctx: GenerationContext) -> DraftCandidate | None:
    if not ctx.ctr_gap_signal:
        return None
    subject = _subject(ctx)
    title = _clip(f"See why {ctx.business_name or subject} — {subject}", TITLE_MAX)
    description = _clip(
        f"{subject}: see what {ctx.business_name} offers before you decide." if ctx.business_name
        else f"{subject}: see what's on offer before you decide.",
        DESCRIPTION_MAX,
    )
    return DraftCandidate(
        STRATEGY_CTR_OPPORTUNITY, title, description,
        "This page's click-through rate sits below the site's own cohort baseline for this position; "
        "the copy leans on a comparison/consideration angle rather than a generic restatement.",
    )


def _verified_offer(ctx: GenerationContext) -> DraftCandidate | None:
    if not ctx.verified_offers:
        return None
    offer = ctx.verified_offers[0]
    label = offer.get("label", "").strip()
    price = offer.get("price", "").strip()
    if not label or not price:
        return None
    subject = _subject(ctx)
    title = _clip(f"{subject} from {price}{_brand_suffix(ctx)}", TITLE_MAX)
    description = _clip(f"{label}: {subject} from {price}, with {ctx.business_name}.".strip(), DESCRIPTION_MAX)
    return DraftCandidate(
        STRATEGY_VERIFIED_OFFER, title, description,
        f"Uses the verified offer '{label}' configured on the business profile — never an invented price.",
    )


def _intent_clarification(ctx: GenerationContext) -> DraftCandidate | None:
    if ctx.primary_intent is None or (ctx.primary_intent_confidence or 1.0) >= 0.6:
        return None
    subject = _subject(ctx)
    clarifier = {
        "informational": "What to know about", "commercial": "Compare", "local": "Find",
        "transactional": "Get", "navigational": subject, "unknown": "About",
    }.get(ctx.primary_intent, "About")
    title = _clip(f"{clarifier} {subject}{_brand_suffix(ctx)}", TITLE_MAX)
    description = _clip(f"{clarifier} {subject.lower()} with {ctx.business_name}.".strip(), DESCRIPTION_MAX)
    return DraftCandidate(
        STRATEGY_INTENT_CLARIFICATION, title, description,
        f"Intent classification for this page's queries is low-confidence "
        f"({(ctx.primary_intent_confidence or 0):.0%}); the copy adds an explicit qualifier rather than "
        "guessing a single reading.",
    )


_STRATEGY_FUNCS = {
    STRATEGY_PRIMARY_KEYWORD: _primary_keyword,
    STRATEGY_COMMERCIAL_INTENT: _commercial_intent,
    STRATEGY_GEOGRAPHIC: _geographic,
    STRATEGY_BENEFIT_DRIVEN: _benefit_driven,
    STRATEGY_BRAND_LED: _brand_led,
    STRATEGY_CLUSTER_ALIGNMENT: _cluster_alignment,
    STRATEGY_SEASONAL: _seasonal,
    STRATEGY_CTR_OPPORTUNITY: _ctr_opportunity,
    STRATEGY_VERIFIED_OFFER: _verified_offer,
    STRATEGY_INTENT_CLARIFICATION: _intent_clarification,
}

# When more than MAX_CANDIDATES strategies apply, this decides which survive:
# lower rank = kept preferentially. Ordered from "backed by the strongest,
# most specific verified evidence" to "generic fallback phrasing" — a verified
# price beats a templated benefit phrase, a cluster the page already ranks for
# beats a generic keyword restatement, and so on. Both the dedupe pass and the
# final cap use this same order, so a tie between two near-identical drafts is
# always resolved in favour of the more evidence-backed one.
_STRATEGY_PRIORITY = {
    STRATEGY_VERIFIED_OFFER: 0,
    STRATEGY_CTR_OPPORTUNITY: 1,
    STRATEGY_GEOGRAPHIC: 2,
    STRATEGY_COMMERCIAL_INTENT: 3,
    STRATEGY_CLUSTER_ALIGNMENT: 4,
    STRATEGY_PRIMARY_KEYWORD: 5,
    STRATEGY_INTENT_CLARIFICATION: 6,
    STRATEGY_SEASONAL: 7,
    STRATEGY_BENEFIT_DRIVEN: 8,
    STRATEGY_BRAND_LED: 9,
}


def content_fingerprint(title: str, description: str) -> str:
    return hashlib.sha1(f"{title.strip().lower()}|{description.strip().lower()}".encode(), usedforsecurity=False).hexdigest()[:40]


def generate_candidates(
    context: GenerationContext, *, ai_provider: AiProvider | None = None
) -> tuple[list[DraftCandidate], list[str]]:
    """Run every applicable strategy, dedupe near-identical results, and
    return up to :data:`MAX_CANDIDATES` drafts plus the list of strategies
    that were skipped and why (surfaced to the UI as transparency, not
    hidden).

    If an ``ai_provider`` is supplied, its drafts are appended *after* the
    deterministic ones and go through the identical dedupe step — an AI
    provider gets no special treatment and cannot bypass validation (callers
    always run every returned draft through ``validation.validate_candidate``
    next).
    """
    drafts: list[DraftCandidate] = []
    skipped: list[str] = []
    for strategy in ALL_STRATEGIES:
        draft = _STRATEGY_FUNCS[strategy](context)
        if draft is None:
            skipped.append(f"{strategy}: insufficient evidence for this page")
            continue
        drafts.append(draft)

    if ai_provider is not None:
        try:
            drafts.extend(ai_provider.propose(context=context))
        except Exception:  # noqa: BLE001 - an optional provider must never break generation
            skipped.append("ai_provider: call failed; continuing with deterministic candidates only")

    # Dedupe (and later, capping) both walk strategies in priority order, so a
    # tie between two near-identical drafts always keeps the more
    # evidence-backed one rather than whichever happened to run first.
    drafts.sort(key=lambda d: _STRATEGY_PRIORITY.get(d.strategy, 99))

    deduped: list[DraftCandidate] = []
    for draft in drafts:
        combined = f"{draft.title} {draft.description}"
        title_key = " ".join(draft.title.strip().lower().split())
        # An identical title defeats "candidate diversity" even when the
        # description differs enough to dodge the whole-text similarity
        # ceiling below, so it is checked separately and always rejected.
        if any(title_key == " ".join(d.title.strip().lower().split()) for d in deduped):
            skipped.append(f"{draft.strategy}: identical title to an already-selected candidate")
            continue
        if any(similarity(combined, f"{d.title} {d.description}") >= SIBLING_SIMILARITY_CEILING for d in deduped):
            skipped.append(f"{draft.strategy}: too similar to an already-selected candidate")
            continue
        deduped.append(draft)

    # Every strategy has now been dedupe-evaluated — nothing is silently
    # dropped before this point. Only now, with the full picture in hand, is
    # the list truncated to the 3-5 range, and the truncated strategies are
    # still recorded with a reason rather than vanishing.
    if len(deduped) > MAX_CANDIDATES:
        kept, overflow = deduped[:MAX_CANDIDATES], deduped[MAX_CANDIDATES:]
        for draft in overflow:
            skipped.append(f"{draft.strategy}: would exceed the {MAX_CANDIDATES}-candidate cap")
        deduped = kept

    return deduped, skipped

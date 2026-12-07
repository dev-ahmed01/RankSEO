"""Shared lexical helpers for Phase 8 (content gaps, decay, internal
linking). Deliberately built entirely on Phase 3's existing deterministic
text-processing primitives (``intelligence/normalise.py``,
``intelligence/relevance.py``) - no paid embeddings, no LLM, and the same
hard-exclusion machinery that already protects Phase 3/4 from recommending
an excluded market or service.
"""

from __future__ import annotations

from ..intelligence.normalise import containment, phrase_in_tokens, term_tokens, token_set
from ..intelligence.relevance import BusinessFacts
from ..models import Page

MAX_BODY_CHARS = 4000


def page_text_blob(page: Page) -> str:
    """A bounded blob of everything we know about a page's own content."""
    parts = [page.title or "", page.h1 or ""]
    for values in (page.headings or {}).values():
        parts.extend(values[:10])
    parts.append((page.visible_text_excerpt or "")[:MAX_BODY_CHARS])
    return " ".join(p for p in parts if p)


def page_tokens(page: Page) -> frozenset[str]:
    return token_set(page_text_blob(page))


def page_excluded_reasons(page: Page, facts: BusinessFacts) -> list[str]:
    """Hard-block check for using a page as a content/linking *target*.

    A page whose own title/H1/URL names an explicitly excluded location or
    service must never be the destination of a content gap brief or an
    internal link recommendation, regardless of how well it otherwise
    matches - this is the same "exclusions override everything" rule
    Phase 3/4 already enforce for queries, applied here to pages.
    """
    haystack = term_tokens(f"{page.title or ''} {page.h1 or ''} {page.url_path or ''}")
    reasons: list[str] = []
    for location in facts.excluded_locations:
        for variant in facts.expand(location):
            variant_tokens = term_tokens(variant)
            if variant_tokens and phrase_in_tokens(variant_tokens, haystack):
                reasons.append(f"excluded_location:{location}")
                break
    for service in facts.excluded_services:
        for variant in facts.expand(service):
            variant_tokens = term_tokens(variant)
            if variant_tokens and phrase_in_tokens(variant_tokens, haystack):
                reasons.append(f"excluded_service:{service}")
                break
    return reasons


def page_is_linkable_target(page: Page) -> bool:
    """A destination must actually resolve - never recommend a link to a
    broken, non-indexable, or inactive page."""
    return bool(
        page.is_active
        and page.status_code == 200
        and page.crawl_eligible
        and page.inferred_indexable is not False
    )


def topic_similarity(page_a: Page, page_b: Page) -> float:
    a = page_tokens(page_a)
    b = page_tokens(page_b)
    if not a or not b:
        return 0.0
    return round(0.6 * _jaccard(a, b) + 0.4 * max(containment(a, b), containment(b, a)), 4)


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / len(a | b) if inter else 0.0

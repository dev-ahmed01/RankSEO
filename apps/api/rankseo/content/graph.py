"""Shared lexical helpers for Phase 8 (content gaps, decay, internal
linking). Deliberately built entirely on Phase 3's existing deterministic
text-processing primitives (``intelligence/normalise.py``,
``intelligence/relevance.py``) - no paid embeddings, no LLM, and the same
hard-exclusion machinery that already protects Phase 3/4 from recommending
an excluded market or service.
"""

from __future__ import annotations

from dataclasses import dataclass, field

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
    """Convenience wrapper that recomputes both pages' tokens from raw
    text. Fine for a one-off comparison or a test; never call this inside
    an O(n^2) loop over many pages - use a ``TokenIndex`` (built once)
    and ``similarity_from_tokens`` instead, which is exactly what
    ``content/linking.py`` does at scale. See that module's docstring
    for why: this function was the actual bottleneck a 1,850-page
    benchmark surfaced, because it rebuilds each page's token set from
    scratch (title/H1/headings/body text, up to ~4,000 chars, through a
    regex tokeniser) on every single call, so comparing every page
    against every other page redundantly re-tokenises the same page
    thousands of times.
    """
    a = page_tokens(page_a)
    b = page_tokens(page_b)
    return similarity_from_tokens(a, b)


def similarity_from_tokens(a: frozenset[str], b: frozenset[str]) -> float:
    """The same blended Jaccard/containment score as ``topic_similarity``,
    but over already-computed token sets - the hot-path version."""
    if not a or not b:
        return 0.0
    return round(0.6 * _jaccard(a, b) + 0.4 * max(containment(a, b), containment(b, a)), 4)


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / len(a | b) if inter else 0.0


# ------------------------------------------------------------- token index
# A real inverted index: token -> set of page ids containing it, plus each
# page's own token set computed exactly once. Two pages with zero tokens
# in common always score exactly 0.0 under similarity_from_tokens (Jaccard
# and containment are both 0 when the intersection is empty), so using the
# index to only ever compare pages that share at least one token is a
# LOSSLESS optimisation against the exhaustive all-pairs scan - it can
# never produce a different set of recommendations, only skip comparisons
# that were always going to score 0 and be filtered out anyway.
#
# The one place this stops being exact is high-frequency token
# suppression (below), which is an approximation with a measured
# precision/recall cost - see docs/CONTENT_INTELLIGENCE.md and
# test_linking_performance.py for the numbers.
HIGH_FREQUENCY_DOCUMENT_FRACTION = 0.35
MAX_CANDIDATES_BEFORE_PRUNING = 300


@dataclass(slots=True)
class TokenIndex:
    tokens_by_page: dict[str, frozenset[str]] = field(default_factory=dict)
    postings: dict[str, set[str]] = field(default_factory=dict)
    high_frequency_tokens: frozenset[str] = frozenset()

    def candidates_for(self, page_id: str, *, prune_high_frequency: bool = False) -> set[str]:
        """Every other page id sharing at least one token with ``page_id``
        (excluding ``page_id`` itself). With ``prune_high_frequency=True``,
        tokens present on more than ``HIGH_FREQUENCY_DOCUMENT_FRACTION`` of
        the corpus are excluded from the lookup - this is the approximate
        fallback, only meant to be used when the exact candidate set is
        too large to score exhaustively.
        """
        tokens = self.tokens_by_page.get(page_id, frozenset())
        if prune_high_frequency:
            tokens = tokens - self.high_frequency_tokens
        out: set[str] = set()
        for token in tokens:
            out.update(self.postings.get(token, ()))
        out.discard(page_id)
        return out


def build_token_index(pages: list[Page]) -> TokenIndex:
    """Computes every page's token set exactly once (the fix for the O(n^2)
    retokenisation bottleneck) and builds the inverted postings list used
    for candidate retrieval."""
    index = TokenIndex()
    document_frequency: dict[str, int] = {}
    for page in pages:
        tokens = page_tokens(page)
        index.tokens_by_page[page.id] = tokens
        for token in tokens:
            index.postings.setdefault(token, set()).add(page.id)
            document_frequency[token] = document_frequency.get(token, 0) + 1
    total = max(1, len(pages))
    index.high_frequency_tokens = frozenset(
        token for token, count in document_frequency.items() if count / total > HIGH_FREQUENCY_DOCUMENT_FRACTION
    )
    return index

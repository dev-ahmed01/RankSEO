"""Query normalisation and tokenisation.

The original query string is always preserved alongside the normalised form;
normalisation only ever drives grouping and matching, never display.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

_WS = re.compile(r"\s+")
_PUNCT = re.compile(r"[^\w\s'’-]", re.UNICODE)
_TOKEN = re.compile(r"[\w'’-]+", re.UNICODE)

# Deliberately small: an aggressive stop list destroys intent signals such as
# "near me", "for students", "without deposit".
STOPWORDS = frozenset(
    {
        "a", "an", "the", "of", "to", "and", "or", "is", "are", "was", "were", "be", "been",
        "at", "by", "it", "its", "that", "this", "these", "those", "as", "on", "do", "does",
    }
)

# Light, reversible morphology. No stemmer: "housing" and "house" must not merge.
IRREGULAR_SINGULARS = {
    "offices": "office",
    "studios": "studio",
    "addresses": "address",
    "prices": "price",
    "cities": "city",
    "companies": "company",
    "properties": "property",
    "universities": "university",
    "facilities": "facility",
    "amenities": "amenity",
    "vacancies": "vacancy",
    "agencies": "agency",
    "services": "service",
    "reviews": "review",
    "rooms": "room",
    "flats": "flat",
    "halls": "hall",
    "beds": "bed",
    "deals": "deal",
    "rates": "rate",
    "costs": "cost",
    "options": "option",
    "providers": "provider",
    "students": "student",
    "apartments": "apartment",
    "residences": "residence",
}


def normalise_query(raw: str) -> str:
    """Case-fold, NFKC-normalise, strip punctuation and collapse whitespace."""
    if not raw:
        return ""
    text = unicodedata.normalize("NFKC", raw)
    text = text.replace("’", "'").replace("‘", "'")
    text = text.casefold()
    text = _PUNCT.sub(" ", text)
    text = _WS.sub(" ", text).strip()
    return text


@lru_cache(maxsize=8192)
def tokenise(normalised: str, *, drop_stopwords: bool = True) -> tuple[str, ...]:
    tokens = _TOKEN.findall(normalised)
    out: list[str] = []
    for token in tokens:
        token = token.strip("'-")
        if not token:
            continue
        if drop_stopwords and token in STOPWORDS:
            continue
        out.append(singularise(token))
    return tuple(out)


@lru_cache(maxsize=8192)
def singularise(token: str) -> str:
    """Conservative plural reduction. Short tokens and -ss endings are untouched."""
    if token in IRREGULAR_SINGULARS:
        return IRREGULAR_SINGULARS[token]
    if len(token) <= 3 or not token.endswith("s"):
        return token
    if token.endswith(("ss", "us", "is", "ous")):
        return token
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if token.endswith("ses") and len(token) > 4:
        return token[:-2]
    return token[:-1]


def token_set(raw: str) -> frozenset[str]:
    return frozenset(tokenise(normalise_query(raw)))


def jaccard(left: frozenset[str] | set[str], right: frozenset[str] | set[str]) -> float:
    if not left or not right:
        return 0.0
    intersection = len(left & right)
    if intersection == 0:
        return 0.0
    return intersection / len(left | right)


def containment(subset: frozenset[str] | set[str], superset: frozenset[str] | set[str]) -> float:
    """Fraction of ``subset`` present in ``superset``. Asymmetric by design."""
    if not subset:
        return 0.0
    return len(subset & superset) / len(subset)


def similarity(left: str, right: str) -> float:
    """Transparent lexical similarity in [0, 1].

    A blend of token Jaccard and the stronger containment direction, so
    "student accommodation" and "student accommodation manchester" score highly
    while unrelated phrases of the same length do not.
    """
    left_tokens = token_set(left)
    right_tokens = token_set(right)
    if not left_tokens or not right_tokens:
        return 0.0
    if left_tokens == right_tokens:
        return 1.0
    best_containment = max(
        containment(left_tokens, right_tokens), containment(right_tokens, left_tokens)
    )
    return round(0.6 * jaccard(left_tokens, right_tokens) + 0.4 * best_containment, 6)


def normalise_term(raw: str) -> str:
    """Normalise a business term (city, service, brand) for comparison."""
    return normalise_query(raw)


def term_tokens(raw: str) -> tuple[str, ...]:
    return tokenise(normalise_term(raw))


def phrase_in_tokens(phrase_tokens: tuple[str, ...], haystack: tuple[str, ...]) -> bool:
    """Ordered sub-sequence match, so 'new york' does not match 'york new'."""
    if not phrase_tokens:
        return False
    span = len(phrase_tokens)
    if span > len(haystack):
        return False
    for index in range(len(haystack) - span + 1):
        if haystack[index : index + span] == phrase_tokens:
            return True
    return False

"""Deterministic lexical query clustering.

Method (documented in docs/scoring.md):

1. Queries are normalised and tokenised (``intelligence.normalise``).
2. They are visited in a fixed order: descending impressions, then the
   normalised query ascending. The order never depends on dict iteration, so two
   runs over the same data produce byte-identical clusters.
3. Each query joins the existing cluster whose seed has the highest lexical
   similarity, provided that similarity meets the threshold (default 0.6) and
   the two share at least one non-geographic head term. Otherwise it seeds a new
   cluster.
4. Geographic modifiers never merge two different places: "virtual office
   bangalore" and "virtual office mumbai" stay apart even though they are
   lexically close.

No embeddings, no external API, no randomness.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Sequence

from ..security import stable_hash
from .normalise import normalise_query, phrase_in_tokens, similarity, term_tokens, tokenise

DEFAULT_SIMILARITY_THRESHOLD = 0.6
MAX_CLUSTER_MEMBERS = 500
MAX_SEED_COMPARISONS = 4000


@dataclass(slots=True)
class QueryStat:
    query: str
    clicks: int = 0
    impressions: int = 0
    sum_top_position: float = 0.0

    @property
    def normalised(self) -> str:
        return normalise_query(self.query)


@dataclass(slots=True)
class ClusterMemberDraft:
    query: str
    normalised: str
    query_hash: str
    similarity: float
    clicks: int
    impressions: int
    sum_top_position: float
    assignment: str = "auto"


@dataclass(slots=True)
class ClusterDraft:
    seed_query: str
    label: str
    cluster_key: str
    head_terms: list[str] = field(default_factory=list)
    geo_terms: list[str] = field(default_factory=list)
    service_terms: list[str] = field(default_factory=list)
    members: list[ClusterMemberDraft] = field(default_factory=list)

    @property
    def clicks(self) -> int:
        return sum(m.clicks for m in self.members)

    @property
    def impressions(self) -> int:
        return sum(m.impressions for m in self.members)

    @property
    def sum_top_position(self) -> float:
        return sum(m.sum_top_position for m in self.members)

    @property
    def query_count(self) -> int:
        return len(self.members)


def _geo_terms_in(tokens: tuple[str, ...], geo_vocabulary: Sequence[str]) -> list[str]:
    found: list[str] = []
    for place in geo_vocabulary:
        place_tokens = term_tokens(place)
        if place_tokens and phrase_in_tokens(place_tokens, tokens):
            found.append(normalise_query(place))
    return sorted(set(found))


def cluster_key_for(normalised_seed: str) -> str:
    """Stable, human-readable key derived from the seed query."""
    trimmed = normalised_seed[:200]
    return f"lex:{trimmed}" if len(normalised_seed) <= 200 else f"lex:{stable_hash(normalised_seed)}"


def build_clusters(
    stats: Iterable[QueryStat],
    *,
    threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    geo_vocabulary: Sequence[str] = (),
    service_vocabulary: Sequence[str] = (),
    manual_overrides: dict[str, str] | None = None,
) -> list[ClusterDraft]:
    """Group queries into deterministic lexical clusters.

    ``manual_overrides`` maps a normalised query to a cluster key, letting a user
    pin a query into a specific cluster; pinned queries bypass similarity.
    """
    manual_overrides = manual_overrides or {}
    merged: dict[str, QueryStat] = {}
    for stat in stats:
        normalised = stat.normalised
        if not normalised:
            continue
        existing = merged.get(normalised)
        if existing is None:
            merged[normalised] = QueryStat(
                query=stat.query,
                clicks=stat.clicks,
                impressions=stat.impressions,
                sum_top_position=stat.sum_top_position,
            )
        else:
            existing.clicks += stat.clicks
            existing.impressions += stat.impressions
            existing.sum_top_position += stat.sum_top_position

    ordered = sorted(merged.items(), key=lambda item: (-item[1].impressions, item[0]))

    clusters: list[ClusterDraft] = []
    by_key: dict[str, ClusterDraft] = {}
    seed_cache: list[tuple[ClusterDraft, tuple[str, ...], frozenset[str], frozenset[str]]] = []

    for normalised, stat in ordered:
        tokens = tokenise(normalised)
        if not tokens:
            continue
        geos = frozenset(_geo_terms_in(tokens, geo_vocabulary))
        core = frozenset(t for t in tokens if t not in {g for geo in geos for g in geo.split()})

        pinned_key = manual_overrides.get(normalised)
        if pinned_key and pinned_key in by_key:
            target = by_key[pinned_key]
            _append_member(target, stat, normalised, 1.0, assignment="manual")
            continue

        best: ClusterDraft | None = None
        best_score = 0.0
        for cluster, seed_tokens, seed_geos, seed_core in seed_cache[:MAX_SEED_COMPARISONS]:
            if len(cluster.members) >= MAX_CLUSTER_MEMBERS:
                continue
            # Different named geographies never merge.
            if geos and seed_geos and geos != seed_geos:
                continue
            if bool(geos) != bool(seed_geos) and (geos or seed_geos):
                # One query is geo-qualified and the other is not: keep apart so
                # "virtual office" (generic) stays separate from "virtual office bangalore".
                continue
            if not (core & seed_core):
                continue
            score = similarity(normalised, " ".join(seed_tokens))
            if score > best_score:
                best_score = score
                best = cluster

        if best is not None and best_score >= threshold:
            _append_member(best, stat, normalised, round(best_score, 4))
            continue

        cluster = ClusterDraft(
            seed_query=stat.query,
            label=stat.query.strip()[:300] or normalised[:300],
            cluster_key=cluster_key_for(normalised),
            head_terms=sorted(core)[:12],
            geo_terms=sorted(geos),
            service_terms=_service_terms_in(tokens, service_vocabulary),
        )
        _append_member(cluster, stat, normalised, 1.0, assignment="seed")
        clusters.append(cluster)
        by_key[cluster.cluster_key] = cluster
        seed_cache.append((cluster, tokens, geos, core))

    clusters.sort(key=lambda c: (-c.impressions, c.cluster_key))
    return clusters


def _service_terms_in(tokens: tuple[str, ...], service_vocabulary: Sequence[str]) -> list[str]:
    found: list[str] = []
    for service in service_vocabulary:
        service_tokens = term_tokens(service)
        if service_tokens and phrase_in_tokens(service_tokens, tokens):
            found.append(normalise_query(service))
    return sorted(set(found))[:12]


def _append_member(
    cluster: ClusterDraft,
    stat: QueryStat,
    normalised: str,
    score: float,
    *,
    assignment: str = "auto",
) -> None:
    cluster.members.append(
        ClusterMemberDraft(
            query=stat.query.strip()[:600],
            normalised=normalised[:600],
            query_hash=stable_hash(normalised),
            similarity=score,
            clicks=stat.clicks,
            impressions=stat.impressions,
            sum_top_position=stat.sum_top_position,
            assignment=assignment,
        )
    )
    # The highest-impression member is the cluster label.
    top = max(cluster.members, key=lambda m: (m.impressions, m.normalised))
    cluster.label = top.query[:300]

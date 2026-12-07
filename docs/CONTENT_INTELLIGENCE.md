# Content and Internal Linking Intelligence (Phase 8)

Three deterministic engines in `apps/api/rankseo/content/`, all built on
Phase 3's existing text-processing primitives
(`intelligence/normalise.py`'s tokeniser/Jaccard/containment, and
`intelligence/relevance.py`'s `BusinessFacts`/hard-exclusion checks) — no
paid embeddings, no LLM, and the same exclusion machinery that already
keeps Phase 3/4 from recommending an excluded market or service, now
reused to keep Phase 8 from doing the same.

## 8.1/8.2 — Content knowledge graph and gap detection

CLAUDE.md asks for a "lightweight content relationship graph" using
existing PostgreSQL data, not a new graph database. That graph already
exists as data — `QueryCluster` (topics/intent/geo/service terms,
Phase 3), `Page`/`PageSnapshot` (content), `PageLink` (internal links) —
so Phase 8 does not introduce a new graph table; `content/graph.py`
provides the shared traversal/lexical helpers (`page_text_blob`,
`page_tokens`, `topic_similarity`, `page_excluded_reasons`) that
`gaps.py`, `linking.py` and `decay.py` all use.

**`content/gaps.py`** — for each non-excluded query cluster with real
impressions, finds the page Google already associates the most
impressions with (`search_page_query_daily`, grouped by `page_url`
within the cluster's own member queries and window — the same query
shape `GET /clusters/{id}` already uses), then measures **containment**:
what fraction of the cluster's distinct terms actually appear in that
page's title/H1/headings/body. Below `COVERAGE_GAP_THRESHOLD` (0.45),
with at least `MIN_IMPRESSIONS_FOR_EVIDENCE` (50) impressions backing it,
a `ContentGapBrief` is created with the missing terms, draft questions,
and suggested headings — a structured starting point for a human to
write from, never generated page copy.

This is deliberately lexical-mismatch detection, not keyword-volume
chasing: a cluster with huge impressions but zero backing page is
**skipped**, not reported as a gap (`_best_matching_page` returning
`None`) — a missing landing page is a different problem than an existing
page that under-covers its topic, and CLAUDE.md is explicit that content
gaps must not become an excuse to spin up pages from keyword lists.

Every candidate page is checked with `page_excluded_reasons` before
anything else runs: a page whose own title/H1/URL names an excluded
location or service can never receive a gap brief, regardless of
impressions — confirmed by `test_content_gap_skips_excluded_page_london`.

## 8.3 — Content decay (page-level cause classification)

Phase 3 already flags cluster-level `declining_performance` when
clicks/impressions fall for a query cluster, with an explicit
"investigate before acting" note — it does not say *why*. `content/decay.py`
adds the why, at the page level, using the exact same complete-equal-length
window comparison Phase 3's own scoring requires
(`metrics.build_comparison_windows`, never an incomplete trailing period
against a complete one):

| Cause | Signal |
|---|---|
| `insufficient_evidence` | Either window has under 30 impressions |
| `no_material_decline` | Clicks did not fall by 20%+ |
| `technical_regression` | An open Phase 7 `TechnicalIssue` (crawling/indexing or canonical category) exists on this exact page |
| `reduced_search_demand` | Impressions fell materially, position held |
| `ranking_decline` | Average position worsened by a full point or more |
| `query_composition_change` | Top-10 query overlap between windows under 50% |
| `ctr_decline` | Position held, CTR fell materially |
| `possible_content_relevance_decline` | None of the above — the residual, least-confident label |

`technical_regression` is checked **first** and is the one place in
Batch 3 where one new module reads another's output as evidence — the
cross-module integration CLAUDE.md's brief asks for, implemented as a
real dependency rather than a shared dashboard tab. Findings persist as
`Opportunity` rows (`type="content_decay"`, `kind="diagnosis"`,
`score=None`) — reusing the existing table rather than adding a parallel
one, and deliberately *never* scored, since a diagnosis is not a ranked
opportunity.

**Not implemented, documented rather than silently skipped**: explicit
seasonal-pattern comparison (CLAUDE.md allows this "where sufficient
history exists" — doing it honestly needs comparing the same calendar
window a year prior, which needs ≥395 days of `search_page_daily`
history; none of this batch's fixtures have that much history to verify
the check against, so it was not built rather than built unverified).

## 8.5/8.6 — Internal linking

`content/linking.py` computes simple, named graph metrics
(`compute_link_graph_stats`: active page count, orphan candidates, mean
inbound links, max crawl depth — all straight off existing `Page` columns,
no new traversal needed) and recommends up to 3 links per weakly-linked
page (`inbound_internal_links <= 1`, excluding the homepage) from the
most topically similar already-strong pages that do not already link to
it.

`topic_similarity` is the same blended Jaccard/containment score
`intelligence/normalise.py::similarity` already uses for queries, applied
to page title/H1/headings/body token sets instead. A recommendation is
refused outright, before any scoring, when:

- the destination is not `page_is_linkable_target` (not active, not
  status 200, not crawl-eligible, or inferred non-indexable) —
  `test_internal_link_never_recommends_broken_destination`;
- the destination names an excluded location/service —
  `test_internal_link_never_recommends_excluded_destination`;
- the pair already has a real `PageLink` —
  `test_internal_link_skips_pairs_that_already_link`.

Suggestion-only in this batch: CLAUDE.md requires "a stable content block"
publisher with fingerprint checks, approval, and rollback before any
internal-link write could go to a live site, and Phase 5's connector
protocol does not have that content-block primitive yet (it publishes
metadata, not arbitrary body HTML). Building that safely is real new
scope for Batch 4, not a corner cut here.

### Performance: a real bottleneck found and fixed, not just a design note

The first full-scale benchmark run (1,850 pages) found this function
took **646.87 seconds** — `topic_similarity` was rebuilding both pages'
token sets from raw text on every single comparison in an exhaustive
all-pairs scan. Fixed with an inverted token index
(`content/graph.py::build_token_index`/`TokenIndex`): each page's tokens
are computed once, and candidate retrieval goes through token postings
instead of a full scan — **provably lossless** for any pair sharing at
least one token, since the similarity formula scores exactly 0.0
otherwise. A rerun at the identical scale confirmed **9.12 seconds
(70.9x faster)**. Full detail, the one approximate fallback path's
measured precision/recall, and the scaling behaviour observed at 5,000
pages are in `docs/PERFORMANCE_BENCHMARKS.md`'s Batch 3 section and
`docs/INTERNAL_LINKING_ENGINE.md`.

## 8.7 — Cannibalisation

Already built in Phase 3 (`intelligence/opportunities.py::_detect_cannibalisation`,
`TYPE_CANNIBALISATION`) and already does exactly what CLAUDE.md's Batch 3
brief asks for: flags multiple URLs competing for one query cluster as a
`review_required`, unscored diagnosis, with explicit language that
"Google may legitimately show different URLs for different queries
inside one cluster" — i.e. it already distinguishes legitimate multi-page
visibility from a flagged-for-review overlap. No new code needed; this
batch did not duplicate it.

## API and dashboard

`/sites/{id}/content/gaps` (list/filter/paginate), `PATCH .../gaps/{id}`
(status transitions: new/reviewing/drafted/dismissed), `/sites/{id}/content/linking`
(list/filter/paginate recommendations), `PATCH .../linking/{id}`,
`/sites/{id}/content/linking-stats` (graph metrics), `/sites/{id}/content/runs`
(triggers the `content_intelligence` job, idempotency-keyed per site).
Content decay is surfaced through the existing
`/sites/{id}/opportunities?type=content_decay` endpoint, not a new one.

Two dashboard pages: **Content Intelligence** (gap briefs + a content
decay table) and **Internal Linking** (graph stats + recommendations with
accept/dismiss), both under the sidebar's "Analyse" section.

## Tests

`apps/api/tests/test_content_intelligence.py`, 18 tests, including the
two CLAUDE.md-mandated fixtures: a student-accommodation business
excluding London (gap detection correctly skips the London page; a
Manchester-equivalent gap is still detected) and a Bangalore virtual
office business (gap detection correctly does *not* treat Bangalore as
excluded). Covers gap detection/no-gap/exclusion/insufficient-evidence/
dedup, every decay cause including the cross-module technical-regression
path, and linking's three hard refusals plus its happy path, plus tenant
isolation across all three engines.

# Internal Linking Engine (Phase 8.5/8.6)

Implemented as part of the same Phase 8 module as content gaps and
decay — see `docs/CONTENT_INTELLIGENCE.md`'s "8.5/8.6 — Internal linking"
section for the full design, the three hard refusals (broken destination,
excluded destination, already-linked pair), and the test list. This file
exists as a separate pointer only because CLAUDE.md's Batch 3 deliverable
list names it specifically.

Code: `apps/api/rankseo/content/linking.py` and the shared helpers in
`apps/api/rankseo/content/graph.py`. API: `/sites/{id}/content/linking*`.
Dashboard: `apps/web/src/app/linking/page.tsx`.

**One-line summary of the one thing to know if you only read this file**:
recommendations are suggestion-only and will stay that way until a typed,
fingerprint-checked, rollback-capable content-block publisher exists on
top of Phase 5's manifest protocol — see the "not implemented" note at
the end of `docs/CONTENT_INTELLIGENCE.md`.

## Performance: the bottleneck, the fix, and the honest scaling cost

A full-scale benchmark (`scripts/benchmark_batch3.py`, 1,850 pages)
found `detect_internal_link_opportunities` took **646.87 seconds** —
almost entirely one cause: `topic_similarity(page_a, page_b)` rebuilt
both pages' token sets from raw text (title, H1, headings, up to 4,000
characters of body, through a regex tokeniser) on **every single
comparison**, in an exhaustive scan comparing every weakly-linked
destination against every eligible page. At 1,850 pages that is on the
order of 3.4 million redundant full re-tokenisations.

**The fix** (`content/graph.py`):

- `build_token_index(pages) -> TokenIndex` computes every page's token
  set **exactly once**, plus a real inverted index
  (`postings: dict[token, set[page_id]]`).
- `TokenIndex.candidates_for(page_id)` returns only pages sharing at
  least one token — **provably lossless**, not approximate: the
  similarity formula (`similarity_from_tokens`, a blend of Jaccard and
  containment) is mathematically 0.0 whenever two token sets have no
  intersection, so a pair with zero shared tokens could never have
  scored above `MIN_SIMILARITY` anyway. Proven directly, not just
  argued, by `test_linking_performance.py::test_indexed_candidate_retrieval_is_lossless_versus_brute_force`
  against a brute-force reference implementation.
- `TokenIndex.candidates_for(page_id, prune_high_frequency=True)` is the
  **one genuinely approximate step**: used only as a fallback when a
  destination's exact candidate set exceeds `MAX_CANDIDATES_BEFORE_PRUNING`
  (300), it drops tokens present on over
  `HIGH_FREQUENCY_DOCUMENT_FRACTION` (35%) of the corpus before looking
  up candidates. Measured — not estimated — on a 350-page adversarial
  fixture built specifically to trigger it:
  **precision 1.00, recall 1.00** against the brute-force top-3
  reference on that fixture
  (`test_high_frequency_pruning_fallback_precision_and_recall`). This is
  reported as one real measurement, not a universal guarantee; the test
  prints the numbers rather than hard-coding an assertion that assumes
  they always equal 1.0.
- A second, independent defect the fix's own candidate-set-as-a-`set`
  design introduced — non-deterministic tie-breaking between candidates
  with identical similarity scores, since Python set iteration order is
  not guaranteed — was caught by the same lossless-comparison test and
  fixed with an explicit `(-similarity, page_id)` secondary sort key.
- The existing-recommendation lookup was also changed from one query
  per candidate pair (up to 3 per weakly-linked page) to a single
  bulk-loaded dict keyed by `(source_id, destination_id)`, eliminating
  that N+1 pattern alongside the similarity-computation fix.

**Measured results** (`docs/benchmark-batch3-results.json` and
`docs/benchmark-batch3-results-5000pages.json`):

| Pages | Before | After | Speedup |
|---:|---:|---:|---:|
| 1,850 | 646.87s | 9.12s | 70.9x |
| 5,000 | *(not re-measured — would be prohibitively slow)* | 60.63s | — |

**Honest limitation**: the post-fix implementation is not asymptotically
linear on this benchmark's specific fixture — 9.12s → 60.63s across a
2.7x page increase is a 6.6x time increase (empirically closer to
O(n^1.9) than O(n)). The cause is the fixture's own low vocabulary
diversity (a small, rotating set of location/service terms reused
across many pages keeps posting lists large relative to page count,
rather than genuinely sparse). The fix turned a 646.87-second
catastrophic cost into a sub-minute one even at 5,000 pages, which is
the real, measured, large improvement this session delivered; it is not
claimed to be a fully solved, linear-at-any-scale algorithm. 10,000
pages was not attempted this session — see
`docs/PERFORMANCE_BENCHMARKS.md` for the explicit reasoning.

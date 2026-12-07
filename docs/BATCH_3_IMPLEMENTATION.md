# Batch 3 Implementation (Phases 7-9) — overview

This is the overview; each phase's own doc has the real detail:
`docs/TECHNICAL_SEO_ENGINE.md` (Phase 7), `docs/CONTENT_INTELLIGENCE.md`
and `docs/INTERNAL_LINKING_ENGINE.md` (Phase 8), and
`docs/COMPETITOR_INTELLIGENCE.md` / `docs/GEOGRAPHIC_INTELLIGENCE.md` /
`docs/AI_SEARCH_INTELLIGENCE.md` (Phase 9). `docs/BUILD_STATUS.md` has
the per-item status table and actual test/CI results.

Branch `feat/batch-3-phases-7-9`, from `feat/batch-2-phases-4-6` (PR #2,
itself unmerged against PR #1). PR #3 tracks this branch.

## What this batch deliberately did and did not build

CLAUDE.md's Batch 3 brief enumerates well over a hundred distinct
sub-requirements across three phases that would realistically take a
team several weeks. Given this session's budget, the approach taken
throughout was: **build genuine, tested, working vertical slices that
cover every required category and every CLAUDE.md-mandated fixture
behaviour**, reuse existing infrastructure aggressively instead of
building parallel systems, and **document every deliberately deferred
sub-item explicitly** rather than silently skip it or fake it. Every
phase doc above has its own "explicitly deferred" section; nothing in
this batch claims a capability that was not actually built and tested.

## Cross-module integration (the brief's own explicit requirement)

Three real, code-level dependencies between the new modules exist, not
just a shared dashboard:

1. **Phase 8 reads Phase 7.** `content/decay.py`'s `technical_regression`
   cause checks for an open `TechnicalIssue` on the exact page before
   classifying a decline any other way.
2. **Phase 9 reads Phase 7 and Phase 8.** `aeo/readiness.py`'s
   `entity_consistency` and `information_architecture` components reuse
   Phase 7's `duplicate_title` findings and `links_architecture` health
   score directly; `answer_coverage` reuses Phase 8's `ContentGapBrief`
   coverage scores directly. None of these three signals is recomputed
   from scratch a second time.
3. **The unified opportunity taxonomy already existed.** `Opportunity`
   (Phase 3) already carried a free-form `type` field, a `kind`
   (opportunity/diagnosis) distinction, scored-or-unscored handling, and
   the full review/accept/dismiss/audit lifecycle before this batch.
   Phase 8's content decay (`type=content_decay`) and Phase 9's
   competitive gaps (`type=competitive_gap`) are new *values* of that
   same field, not a new table — "reuse existing entities wherever
   appropriate instead of creating redundant data structures" is
   satisfied by not building a second opportunity system at all. Phase 7
   deliberately did **not** reuse `Opportunity` for `TechnicalIssue`,
   because CLAUDE.md requires a materially richer 11-state lifecycle
   there (Detected -> ... -> Resolved, Failed remediation, etc.) that
   `Opportunity`'s simpler status enum cannot express without weakening
   it for every other module that uses it.

## Database

Three new migrations (`24e867fd1e34` Phase 7, `670c6da9f05e` Phase 8,
`f4bf95a8d5bf` Phase 9), each verified individually and as a full
from-scratch 7-migration chain (`074d6422ae1f` through the Phase 9
migration) replay with zero autogenerate drift. 15 new tables total;
every one carries `workspace_id`, a composite `(site_id, workspace_id)`
foreign key where it references `sites`, and the project's established
indexing conventions (status, severity/category, and a
site-scoped-unique dedupe key where the table deduplicates). One real
bug was caught and fixed before it reached a committed migration:
`CompetitorDomain` was initially missing its own
`UniqueConstraint(id, workspace_id)`, which SQLite's foreign-key
enforcement caught immediately as "foreign key mismatch" the first time
a test tried to reference it from `CompetitorPageSnapshot` — exactly the
composite-FK gotcha this project's own `docs/HANDOFF.md` already
documented from an earlier batch, confirming that documentation's value
by actually preventing a second occurrence from reaching main.

## Scale validation

See `docs/PERFORMANCE_BENCHMARKS.md`'s Batch 3 section for the actual
measured numbers (`scripts/benchmark_batch3.py`, run as a persistently-logged
process). It reuses the identical seeding path Batch 2.1's own benchmark
used (`fixtures.demo.seed_demo_workspace`) specifically so this run sits
on "at least the existing Batch 2.1 benchmark dataset," per CLAUDE.md's
instruction, rather than a smaller or differently-shaped fixture.

**What this benchmark actually found**: a real, severe performance
defect in Phase 8's internal-linking recommender — 646.87 seconds at
1,850 pages, from an exhaustive all-pairs similarity scan that
re-tokenised each page's text from scratch on every comparison. This
was diagnosed and fixed in this same session (an inverted token index,
provably lossless for the normal path — see
`docs/INTERNAL_LINKING_ENGINE.md` for the full mechanism and the
measured precision/recall of its one approximate fallback), confirmed
with a rerun at the identical scale: **9.12 seconds, a 70.9x speedup**,
and a second data point at 5,000 pages (60.63s) showing the fix's
scaling is real but not perfectly linear on this fixture's specific
vocabulary shape — reported honestly, not smoothed over. 10,000 pages
was not attempted this session; see that doc for why.

Every other Phase 7-9 engine measured comfortably fast at both scales
(technical audit: ~0.3-1.2s for 1,850-5,000 pages producing 1,863-5,013
real issues; content gap detection: under 0.1s; content decay: 2-3s;
geographic/local-SEO/GEO-AEO sync: under 1s) — the internal-linking
bottleneck was the one genuine scale problem Batch 3 produced, not a
general pattern across the new modules.

## Tests

- `test_technical_engine.py` — 18 tests (Phase 7)
- `test_content_intelligence.py` — 18 tests (Phase 8)
- `test_phase9_intelligence.py` — 16 tests (Phase 9)
- `test_end_to_end_lifecycle.py` — extended with 6 new steps (test_15-20)
  continuing the exact same Batch 2 journey fixture (the UK student-
  accommodation demo that excludes London) through technical audit,
  issue review/resolution, content gap/linking detection, competitor
  registration and gap detection, a fresh geographic sync re-confirming
  the London exclusion still holds after the full Phase 4-6 lifecycle,
  local SEO readiness, GEO/AEO readiness, and recording a real AI
  visibility observation.

See `docs/BUILD_STATUS.md` for the exact command output this was
verified against, and the full regression totals across backend, SDK,
and web.

## External dependencies still outstanding

Unchanged from Batch 2.1: live Google OAuth has never been exercised
against a real Google Cloud project and a real verified Search Console
property. This batch adds no new external credential dependency — Phase
9's competitor monitoring needs no credentials (public pages only), and
a real Google Business Profile or AI-platform API integration was
explicitly scoped out as a documented future adapter, not attempted
without real access.

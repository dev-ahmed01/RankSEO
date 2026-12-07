# Continuous learning engine (Phase 6)

Source of truth: `apps/api/rankseo/experiments/learning.py`, table
`learning_records`.

## What it is

A deterministic, per-site tally of how this site's own experiments have
actually turned out — nothing more. There is no model training, no
embedding, no external data source, and no cross-tenant read: every query
in `learning.py` is scoped by `site_id`, and nothing in this module (or
anywhere else in the codebase) reads one site's `LearningRecord` rows to
inform another site's generation, scoring, or decisions.

## Dimensions

Two independent tallies per site:

- **By strategy** (`dimension_type="strategy"`, keyed by the Phase 4
  generation strategy name, e.g. `primary_keyword_alignment`): has this
  particular kind of rewrite tended to help, hurt, or do nothing on *this*
  site specifically?
- **By page category** (`dimension_type="page_category"`, keyed by the
  same classifier Phase 4's `classify_page_category` already uses): does
  this site's *pricing* pages respond differently to metadata changes than
  its *guide* pages?

## What updates it, and what doesn't

Only a terminal, learning-eligible decision from the experimentation engine
— `improved`, `declined`, `no_meaningful_difference`, or
`experiment_compromised` (`models.LEARNING_ELIGIBLE_DECISIONS`) —
increments the relevant counters. `insufficient_evidence` and
`continue_monitoring` change nothing: "update preferences only from
sufficiently supported outcomes" is enforced by simply never calling
`record_outcome()` for those two decisions (see `engine.py::_persist`).

A `experiment_compromised` outcome increments `compromised_count` (so the
dashboard shows how often this dimension's experiments end up unusable)
but never moves `preference_score` either up or down — a contaminated
result taught nothing reliable about the strategy itself, only that this
particular run couldn't be trusted.

## The formula

```
preference_score = (improved_count - declined_count) / (improved_count + declined_count + no_effect_count)
```

(`compromised_count` is excluded from the denominator for the reason
above.) A dimension with zero qualifying outcomes yields
`preference_score = 0.0` — the neutral default, not a guess, and not a bias
toward or against a strategy the site has simply never tried yet.
Confidence follows the same small/medium/large-sample pattern already
established in Phase 3/4: `insufficient_evidence` (0 samples), `low`
(1-2), `medium` (3-9), `high` (10+) — see
`learning.py::MIN_SAMPLES_FOR_MEDIUM_CONFIDENCE` /
`MIN_SAMPLES_FOR_HIGH_CONFIDENCE`.

## Why the Phase 4 generator does not yet consult this

`get_preference()` is a working, tested, read-through accessor — a future
caller (the Phase 4 generator's strategy-priority ordering, for example)
could use it to prefer strategies this site's own history favours. It is
**deliberately not wired in this batch**: Phase 4's `_STRATEGY_PRIORITY`
ordering and its diversity/dedupe tests are already complete, committed,
and passing, and retrofitting a live learning signal into that ordering
under this batch's time budget risked a regression to code that already
satisfies its own acceptance tests (including the London-exclusion
acceptance test) without buying anything the brief strictly required this
batch — Phase 6's own gate asks for the learning engine to exist, update
correctly, and be surfaced, not for it to already be feeding Phase 4. That
wiring is the natural next step and is recorded here, not silently
dropped.

## UI

The **Learning Intelligence** page (`/learning`) shows both dimensions as
sortable tables — improved/declined/no-effect/compromised counts,
preference score, and confidence — with an explicit empty state explaining
that a site with no concluded experiments yet will show nothing, by
design, rather than a fabricated starting point.

## Tests

`test_experimentation_engine.py`: neutral defaults for an unseen dimension,
per-site isolation (two sites' records never cross), and the full
improved/declined/compromised update paths exercised through the real
experiment lifecycle (not just unit-tested in isolation).

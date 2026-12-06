# Scoring algorithm

Source of truth: `apps/api/rankseo/intelligence/scoring.py`,
`baselines.py` and `opportunities.py`. This document describes exactly what
that code does; if the two ever disagree, the code is correct and this file is
stale.

Current rule version: `2026.01-v1` (`Settings.scoring_rule_version`). Every
stored opportunity and cluster carries the rule version it was scored under, so
changing the weights or formulas never silently rewrites history — a
recomputation creates a new version of the evaluation, the old one stays
readable.

## 1. The default score

```
score = 0.20 × demand + 0.30 × relevance + 0.25 × intent
      + 0.15 × opportunity + 0.10 × trend
```

Each component is independently normalised to **0–100** before weighting.
Weights must sum to exactly 1.0 (`ScoreWeights.validate`); a configuration that
doesn't is rejected at write time, not silently renormalised.

### Worked example (from the build contract)

```
demand=80, relevance=95, intent=90, opportunity=75, trend=60

score = 0.20×80 + 0.30×95 + 0.25×90 + 0.15×75 + 0.10×60
       = 16     + 28.5    + 22.5    + 11.25    + 6
       = 84.25   → displayed as 84
```

Pinned exactly in `tests/test_scoring.py::test_contract_worked_example_is_exactly_84_25`.

## 2. Hard exclusions override the score — they are not part of it

If a query or cluster matches a verified business exclusion (an excluded
location or service), the result is:

```
score = 0, display = 0, confidence = "excluded"
```

**This happens before any component is computed.** A query can have perfect
100s on every signal — maximum demand, perfect relevance match, strongest
intent — and still score 0 if it names an excluded market. This is the
mechanism behind the acceptance test: the UK student-accommodation fixture
gives London the single highest-demand cluster on the whole site (771 observed
impressions, versus Manchester's 621) and London is excluded from the
business's served area, so it produces zero opportunities, with the matched
term recorded in the excluded-query report.

## 3. A missing signal is never scored as zero

If a component's underlying data is unavailable — no prior-window data for
`trend`, no sufficient-sample CTR baseline for `opportunity` — that
component's `value` is `None`, not `0`. The combination step then:

1. Drops every component with `value is None` from both the numerator and the
   weight total.
2. Computes the score as the weighted mean over only the **available**
   weight: `score = Σ(value × weight) / Σ(weight_available)`.
3. Reports `coverage = Σ(weight_available) / Σ(weight_total)`.

```python
# demand=80, relevance=95, intent=90, opportunity=None, trend=None
score = (0.20×80 + 0.30×95) / (0.20 + 0.30) = (16 + 28.5) / 0.50 = 89.33
```

A component scored as if it were zero would have pulled 90 points down to
roughly 62; renormalising instead keeps the score honest about what it
actually measures. `relevance` is the one component that is **required**: if
it cannot be computed at all, the result is `score = None`,
`confidence = "insufficient_evidence"` — never a number.

### Confidence and provisional marking

| Coverage | Confidence | `is_provisional` |
|---|---|---|
| ≥ 95% and not flagged for review | `high` | false |
| ≥ 75% and not flagged for review | `medium` | false |
| < 75%, or `requires_review` is true | `low` | true |

`requires_review` is set independently of coverage whenever the relevance
engine could not confidently attribute the query to the page (see §5).

## 4. Component formulas

### 4.1 Demand (weight 0.20)

```
demand = 100 × log1p(impressions) / log1p(reference)
```

`impressions` is **this site's own observed Search Console impressions** for
the cluster in the current window — never total market search volume, and the
UI and API responses say so explicitly in every `caveats` block. `reference`
is the site's own highest-impression cluster (so the scale is site-relative: a
small site is not permanently near zero), falling back to 1,000 when the site
has under 10 reference impressions. Clamped to [0, 100]. Zero impressions
scores a real `0`, not "no data" — the input is genuinely known.

### 4.2 Business relevance (weight 0.30)

Computed by `intelligence/relevance.py::score_relevance`, a 0–1 value that is
then mapped linearly ×100. Signals, each independently evidenced and summed:

| Signal | Added |
|---|---|
| A served service term appears in the query | +0.34 |
| A served location term appears in the query | +0.18 |
| The target page already receives impressions for this exact query | +0.22 |
| Query terms appear in the page's title/H1 | up to +0.14, proportional to coverage |
| Query terms appear in the page body text | up to +0.12, proportional to coverage |

If the query names a recognisable place that is **neither served nor
excluded** (the business profile is simply silent on it), the score is capped
at 0.35 and `requires_review` is set — RankSEO does not assume relevance for
an unconfigured location, and does not assume irrelevance either. If the
target page is not crawl-eligible, not inferred-indexable, or canonicalised
elsewhere, relevance is forced to `0` and review is required.

### 4.3 Commercial intent (weight 0.25)

```
intent = 100 × commercial_value(label) × (0.6 + 0.4 × confidence)
```

| Intent label | `commercial_value` |
|---|---|
| transactional | 1.00 |
| commercial | 0.85 |
| local | 0.70 |
| unknown | 0.40 |
| navigational | 0.35 |
| informational | 0.25 |

The 0.6 floor means a low-confidence classification is discounted, never
zeroed — an intent label the classifier is unsure about still carries at
least 60% of its commercial weight. Intent itself is classified by
`intelligence/intent.py` from lexical signal matching (transactional verbs,
commercial modifiers, local phrases, leading question words) against the
business's own geo/service/brand terms — no LLM, fully deterministic,
confidence derived from how much of the matched signal mass favours the
winning label versus the runner-up.

### 4.4 Ranking / CTR opportunity (weight 0.15)

Two independent 0–100 sub-signals, blended 60/40:

**CTR gap** (60%): requires a site-specific CTR baseline with a sufficient
sample (see §5); otherwise this sub-signal is withheld, not assumed to be
zero.

```
ctr_gap = 100 × clamp((baseline_ctr − actual_ctr) / baseline_ctr, 0, 1)
```

**Near-page-one heuristic** (40%): a deliberately labelled heuristic, not a
Google rule, peaking for average position 8–20:

```
position < 3:        15   (already strong; little metadata headroom)
3 ≤ position < 8:     30 → 85 (linear ramp)
8 ≤ position ≤ 20:   100   ("near page one")
20 < position ≤ 40:  100 → 35 (linear taper)
40 < position ≤ 80:   35 → 10 (linear taper, floor 10)
position > 80:        10
```

If neither sub-signal is available, the whole component is `None`.

### 4.5 Trend (weight 0.10)

```
trend = 50 + 50 × clamp(relative_change / sensitivity, −1, +1)
```

where `relative_change` is the impression change between two **complete,
equal-length** windows (default 28 vs the preceding 28 days — never an
incomplete trailing period compared against a complete one) and
`sensitivity = 0.5` by default (a ±50% swing saturates the component). Flat
demand scores exactly 50. Withheld (`None`) when either window's sample is
below `min_sample` (default 50 impressions) — a quiet query is not scored as
"declining".

## 5. CTR baselines

Computed per site by `intelligence/baselines.py::BaselineTable`, built fresh
for every opportunity run from that run's own current-window data — never a
cross-site or industry table, because CTR at position 5 for a branded query
bears no relation to CTR at position 5 for a generic one.

**Cohort key**: `position_bucket × device × branded_status`, where position
buckets are `1-1, 2-3, 4-5, 6-10, 11-20, 21-50, 51+`.

**Fallback hierarchy**, each level requiring ≥500 impressions and ≥5 rows
before it is trusted:

1. `position_bucket × device × branded` (most specific)
2. `position_bucket × branded` (device relaxed to "all")
3. `position_bucket` alone (coarsest)
4. **`insufficient_evidence`** — no baseline is claimed, the opportunity
   component withholds its CTR sub-signal rather than compare against noise.

**Smoothing**: an empirical-Bayes shrink toward the site-wide CTR,

```
smoothed_ctr = (cohort_clicks + m × site_ctr) / (cohort_impressions + m)
```

with `m = 1,000`. A cohort with a huge sample is barely pulled from its raw
rate; a cohort with a small-but-passing sample is pulled toward the site
average instead of swinging to an extreme 0% or 100%.

## 6. Incremental click estimate

```
incremental_clicks = impressions × max(0, baseline_ctr − actual_ctr)
```

A **conservative headroom estimate**, computed only when all three inputs are
known (returns `None` otherwise, never a confident zero). It is explicitly
labelled everywhere it is surfaced (API response, UI tooltip) as an estimate
of headroom, not a forecast and not a guarantee — the build contract's
wording exactly.

## 7. Opportunity types and what is and isn't scored

| Type | Scored? | Trigger |
|---|---|---|
| `high_impressions_low_ctr` | Yes | Impressions ≥ threshold and actual CTR below the site's own cohort baseline |
| `near_page_one` | Yes | Average position within 8–20 (the heuristic band) |
| `rising_demand` | Yes | Impressions up ≥25% window-over-window, both windows above the trend sample floor |
| `declining_performance` | Yes | Clicks or impressions down ≥25% window-over-window |
| `missing_metadata` | **No — diagnosis** | Crawl found no title or no meta description |
| `duplicate_metadata` | **No — diagnosis** | Two or more pages share an identical title or description |
| `potential_cannibalisation` | **No — review item** | Multiple URLs receive impressions for the same cluster; genuinely ambiguous, so it is routed to human review rather than scored as a fault |

Technical diagnoses and cannibalisation review items carry `score = None` and
`score_display = None` by design — they are evidence-based findings, not
measured opportunities, and mixing them numerically with scored items would
imply a confidence they don't have.

## 8. Dedupe, history and recomputation

Every opportunity has a stable `dedupe_key` (`type:page_id:cluster_id`), so
recomputing on new data **updates the existing row** rather than creating a
duplicate. A dismissed opportunity is not silently reopened on noise: it only
returns to `new` status when the new score exceeds its dismissed score by more
than **10 points**, and the reopen is recorded (`reopen_count`,
`status_note`) rather than happening invisibly. Items not re-detected in a run
are marked `dismissed` with a note explaining why, preserving history rather
than deleting rows.

## 9. Configuration surface

Both the component weights and the detection thresholds (minimum
impressions, the near-page-one band edges, the rising/declining percentage
cutoffs, sample-size floors) are per-site configurable through
`PUT /sites/{id}/scoring-settings` and the Settings screen. Weights are
validated to sum to 1.0 on write; thresholds are validated against a known key
set so a typo in a threshold name is rejected rather than silently ignored.

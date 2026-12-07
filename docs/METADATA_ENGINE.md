# Metadata engine (Phase 4)

Source of truth: `apps/api/rankseo/optimisation/`. This document describes
what that code does and why; if the two disagree, the code is correct.

## Pipeline

```
Accepted opportunity (Phase 3)            Page-level trigger
(cluster, measured demand)                (missing/duplicate metadata)
            \                                       /
             \                                     /
              v                                   v
                    optimisation/profile.py
              (Page Intelligence Profile — a cache,
               not a new source of truth: rebuilt from
               Page, PageSnapshot, QueryCluster,
               SearchPageQueryDaily, BusinessProfile)
                            |
                            v
                  optimisation/generator.py
         (10 deterministic strategies -> 0-8 drafts ->
          priority-ordered dedupe -> 3-5 final candidates)
                            |
                            v
          optimisation/validation.py + scoring.py
   (hard validation per candidate; 0-100 quality score per
    candidate that passed; hard failures are never overridden
    by a high score)
                            |
                            v
               optimisation/recommendations.py
     (best passing candidate selected; OptimisationRecommendation
      created at 'under_review'; full state machine enforced
      server-side from here on)
```

Nothing in this pipeline makes a network call. Nothing requires an AI API.

## 1. Page Intelligence Profile

`profile.py::build_profile` assembles, for one page:

| Field | Source |
|---|---|
| `page_category` | Deterministic classifier (`classify_page_category`): matches the URL/title against served locations and services first, then a small set of path patterns (pricing, contact, guide, legal, home), falling back to `other`. |
| `primary_intent` / `secondary_intents` | The query clusters that actually brought impressions to *this exact URL* in the last 28 complete days (joined through `ClusterMember.query_hash` against `search_page_query_daily`), weighted by impression share. Falls back to classifying the page's own title/H1 (discounted 50%) when no search data yet attributes a cluster to this page. |
| `clicks_28d` / `impressions_28d` / `ctr_28d` / `avg_position_28d` | `search_page_daily`, falling back to `search_page_query_daily` grouped by URL — the identical grain-separation rule from Phase 3 applies. |
| `business_relevance` | Reuses `intelligence/relevance.py::score_relevance` directly — a candidate cannot be "more relevant" than the page it sits on. |
| served/excluded locations and services, brand terms | Copied straight from `BusinessProfile`. |
| `optimisation_status` | The status of the page's current active (non-terminal) `OptimisationRecommendation`, or `"none"`. |
| `evidence_through` / `evidence_sources` | The freshest underlying timestamp and which sources contributed, so staleness is visible rather than assumed. |

The result is cached in `page_intelligence_profiles` (`get_or_build_profile`,
default max age 6 hours) purely to avoid recomputing it for every list-view
request; any caller needing guaranteed-fresh data calls `build_profile`
directly.

## 2. Candidate generation — the ten strategies

No LLM. Every strategy is template + verified-fact substitution, run inside
`generator.py`. A strategy that has no evidence to work with returns `None`
and is recorded in the `skipped` list with the reason — never padded out
with an invented fact.

| # | Strategy | Fires when | Never fires without |
|---|---|---|---|
| 1 | `primary_keyword_alignment` | A query cluster or matched service exists | — |
| 2 | `commercial_intent_alignment` | Primary intent is `commercial` or `transactional` | A classified intent |
| 3 | `geographic_relevance` | The page matches a *served* city/country | A served-location match (never an excluded one — see §3) |
| 4 | `benefit_driven` | The page's category has a templated benefit phrase | — |
| 5 | `brand_led` | A business name is on file | — |
| 6 | `query_cluster_alignment` | A query cluster is attributed to the page | — |
| 7 | `seasonal_relevance` | The business category has a configured seasonal window **and** today falls inside it | A matching category + month (narrow by design; most categories have no mapping and the strategy is simply skipped) |
| 8 | `ctr_opportunity_optimisation` | The linked opportunity is a `high_impressions_low_ctr` type | A measured CTR gap |
| 9 | `verified_price_or_offer` | `business_profiles.scoring_settings['verified_offers']` has an entry | A configured offer — **never invents a price** |
| 10 | `search_intent_clarification` | Primary intent confidence is below 60% | A classified-but-uncertain intent |

### Diversity and the 3-5 cap

Drafts are evaluated in a fixed **priority order** (verified offer > CTR
opportunity > geographic > commercial intent > cluster alignment > primary
keyword > intent clarification > seasonal > benefit-driven > brand-led —
most-specific, most-evidenced first). Two passes over that same order:

1. **Dedupe**: a draft sharing an identical title with an already-kept draft
   is dropped (identical titles defeat diversity even when descriptions
   differ); a draft whose combined title+description is ≥80% lexically
   similar to an already-kept one is also dropped. Both checks reuse
   `intelligence/normalise.py::similarity` — no new similarity metric.
2. **Cap**: if more than 5 strategies still produced distinct drafts, the
   lowest-priority ones beyond the cap are cut — but still recorded in
   `skipped` with the reason `"would exceed the 5-candidate cap"`, so nothing
   ever disappears silently.

An optional `AiProvider` protocol exists in `generator.py` for a future
batch; nothing in Batch 1/2 implements or calls one, and
`generate_candidates(..., ai_provider=None)` is the only path this batch
exercises. Any future AI-generated draft is appended *after* the
deterministic ones, goes through the identical dedupe step, and — critically
— is never treated as validated until it passes `validate_candidate` exactly
like every other draft.

## 3. Hard validation (`validation.py::validate_candidate`)

A candidate failing any of these is **never** offered as a recommendation,
however high its score:

| Rule | Check |
|---|---|
| `unsupported_location_or_service` | Reuses `intelligence/relevance.py::check_exclusions` directly — the same function, the same hard block, as Phase 3's opportunity exclusions. **This is the mechanism behind the headline acceptance test**: a candidate naming London is rejected even though London has the highest observed demand on the site, because `check_exclusions` runs before any score is computed. |
| `fabricated_price_or_offer` | A price/offer-shaped pattern (currency symbol, "% off", "from £X") with no matching entry in the business's configured `verified_offers`. |
| `misleading_claim` | A short, curated list of absolute/unverifiable claim markers (`"100% guaranteed"`, `"best in the world"`, …). |
| `excessive_keyword_repetition` | Any significant word (>3 characters) appearing 4+ times in the combined title+description. |
| `invalid_html_or_executable_content` | Any markup-like or `javascript:`-like pattern — plain text only, ever. |
| `materially_duplicate_metadata` | ≥92% similarity to the page's own *current* title+description (recommending no real change). |
| `conflicts_with_business_restrictions` | A structured `"never mention X"` pattern parsed from the business profile's free-text `brand_constraints`; an unparseable free-text constraint is surfaced as an **info**-level note for manual review, never silently ignored and never hard-failed on a guess. |

Length (title 15-60 chars, description 70-160 chars) is a **warning only** —
per the build contract, "treat metadata length and pixel width as editorial
display heuristics, not fixed Google ranking rules."

## 4. Quality scoring (`scoring.py` + `validation.py::score_candidate`)

Exactly the weights specified in the build contract:

```
score = 0.25×business_relevance + 0.20×search_intent_alignment
      + 0.20×keyword_relevance  + 0.15×readability
      + 0.10×verified_factual_accuracy + 0.05×uniqueness
      + 0.05×search_display_suitability
```

Same two rules as Phase 3's opportunity scoring, deliberately reused as
*principles*, not as shared code (see the module docstring in `scoring.py`
for why they are kept as separate, parallel implementations):

- **A missing component is dropped, not scored as zero.** The remaining
  weights are renormalised, and the result is marked `is_provisional` when
  the covered weight falls below 75%. `business_relevance` is required — a
  candidate for a page with no relevance evidence at all gets
  `score = None`, `confidence = "insufficient_evidence"`, never a number.
- **Hard failures are not part of this arithmetic at all.** They are decided
  entirely in `validation.py` before scoring is ever called for a rejected
  candidate's selection — there is no "score 0 but still visible" branch the
  way Phase 3's opportunity exclusions have one, because a rejected metadata
  candidate is never surfaced as a recommendation in the first place (though
  it is still stored, with its hard-failure list, for transparency).

Component notes:
- **Keyword relevance**: token coverage of the target cluster's head terms
  inside the candidate text.
- **Readability**: a deterministic heuristic (penalises non-letter ratio,
  repeated words, all-caps, very long average word length) — not a real
  linguistic model.
- **Uniqueness**: 100 × (1 − max lexical similarity to any sibling candidate
  or any other page's live metadata on the same site).
- **Search display suitability**: how close the estimated pixel width sits
  to 85% of a 580px (title) / 920px (description) budget — the same
  deliberately-approximate heuristic noted in §3, reused for scoring.

## 5. The recommendation lifecycle

Enforced server-side in `recommendations.py::TRANSITIONS`, never only in the
UI:

```
detected ──► candidate_generated ──► validated ──► under_review
                                                        │
                        ┌───────────────┬──────────────┼──────────────┐
                        ▼               ▼              ▼              ▼
                    approved        rejected       cancelled      (dead end)
                        │               │
            ┌───────────┼──────┐        └──► under_review (reconsider)
            ▼           ▼      ▼
        scheduled   cancelled  rejected
            │
    ┌───────┼───────┐
    ▼       ▼       ▼
published cancelled failed ──► under_review (retry)
    │
┌───┼────────┐
▼   ▼        ▼
measuring  retained  failed
    │
┌───┼────┐
▼        ▼
retained rollback ──► superseded | under_review
```

Any attempted transition not in this table raises `TransitionError` and the
API returns `409 invalid_transition` — never silently coerced. Every
transition writes both a structured `OptimisationApproval` row (previous
status, new status, actor, note — queryable per-recommendation for the
Approval Queue) and a generic `audit_events` row (workspace-wide, consistent
with every other write in the system).

**Idempotent by construction**: `generate_for_page` checks for an existing
*active* (non-terminal) recommendation for the page first and returns it
unchanged rather than duplicating — `force_new=True` is required to
regenerate, and the caller is expected to explicitly cancel/supersede the
old one first.

**Revalidation before publishing**: `revalidate_before_publish` re-runs hard
validation against the *current* page and business data. The build contract
requires this because approval and actual publication (Phase 5) can be
separated by any amount of time, during which the business profile or the
page's own content might change. A candidate that was valid at approval time
but would now fail (e.g. its named location was subsequently excluded)
transitions the recommendation straight to `failed` with the specific
violated rule in `status_note`, rather than publishing something no longer
backed by current facts.

## 6. Bulk generation

`resolve_bulk_targets` (`recommendations.py`) maps every selection mode the
build contract lists down to `(page, opportunity | None)` pairs:

- individual/selected pages (`page_ids`)
- a page category (`page_category`, via the same classifier as §1)
- a geographic location (`geo`, matched against the page's own evidence —
  asking for pages in an excluded location like London correctly returns
  nothing, since the match is against *served* locations only)
- a specific query cluster (`cluster_id`)
- pages with missing or duplicate metadata (reuses the Phase 3 technical
  diagnoses directly — `TYPE_MISSING_METADATA` / `TYPE_DUPLICATE_METADATA`)
- high-priority accepted opportunities (score ≥ 70) or declining performance

The `metadata_generation` job (`tasks.py`) processes the resolved list
page-by-page inside a single bounded, cancellable, progress-reporting
background job (the same `JobContext` pattern as every Phase 2/3 job) —
never synchronously, and bounded at up to 2,000 pages per call via the API's
own limit validation.

## 7. Known limitations

- `verified_offers` and seasonal category mappings are both opt-in
  configuration (`business_profiles.scoring_settings`); without them, the
  verified-offer and seasonal strategies simply never fire for that
  business — by design, not a bug.
- The readability and pixel-width heuristics are explicitly approximate (see
  their docstrings); they are not substitutes for a real linguistic model or
  real font metrics, and are documented as such everywhere they are
  surfaced.
- `brand_constraints` is free text; only two structured patterns
  (`"never mention X"`, `"always write the brand as 'X'"`) are parsed into
  hard/warning checks. Anything else is surfaced as an info-level
  "review manually" note rather than guessed at.

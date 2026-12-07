# AI Search (GEO/AEO) Intelligence (Phase 9.8-9.11)

## The constraint that shapes everything here

CLAUDE.md is unusually explicit for this module: do not invent special
AI-ranking factors, do not treat `llms.txt` as a required mechanism, do
not pretend automated checks can reliably measure originality, trust,
or expertise, and do not conflate a readiness heuristic with actual AI
citation probability. `rankseo/aeo/readiness.py`'s module docstring
states the rule this code follows: **every component is computed from a
signal this codebase already has real evidence for.** Nothing below is
a new, unverified heuristic invented just to populate six boxes on a
dashboard.

## 9.11 — Readiness index, weights from CLAUDE.md, components reused from elsewhere

| Component | Weight | Where the evidence actually comes from |
|---|---:|---|
| Answer coverage | 25% | Phase 8's `ContentGapBrief.coverage_score` — the same lexical-containment evidence, aggregated, not recomputed |
| Factual completeness | 20% | The verified `BusinessProfile`'s own field completeness (identical check to `geo/local_seo.py`'s) |
| Entity consistency | 20% | The inverse of Phase 7's `duplicate_title` finding reach — a site whose page titles collide cannot present a consistent entity per page |
| Content accessibility | 15% | Fraction of active pages where `inferred_indexable is not False` (Phase 2 data, unchanged) |
| Originality & evidence | 10% | Fraction of active pages clearing the crawler's own 150-word thin-content threshold (`crawl/extract.py`) |
| Information architecture | 10% | Phase 7's own `links_architecture` health-score category, reused directly, not recomputed |

Any component with no evaluable data is dropped and the remaining
weights renormalised — the exact pattern Phase 3/4/7 scoring already
uses — so a brand-new site with zero crawled pages still gets an honest
`factual_completeness`-only score (clearly `is_provisional=True`), not a
fabricated zero or a null that hides real evidence
(`test_geo_aeo_readiness_insufficient_data_with_no_pages`).

## 9.9 — Answer coverage

CLAUDE.md's "Answer Coverage Engine" (map observed queries → headings →
questions → gaps) is, concretely, the same job Phase 8's content-gap
detector already does: `ContentGapBrief.missing_questions` already is a
structured question-to-content mapping, built from the same observed
queries, headings, and verified business facts 9.9 asks for. Rather than
building a second question-extraction pipeline that would disagree with
the first, `_answer_coverage` aggregates the existing briefs' coverage
scores directly. See `docs/CONTENT_INTELLIGENCE.md` for the full
mechanism.

## 9.10 — AI visibility observations: user-supplied only, by design

`AiVisibilityObservation` has no automated writer anywhere in this
codebase. CLAUDE.md is explicit: "do not automatically scrape restricted
consumer AI interfaces" and "if no observation data exists, show 'Not
measured' rather than zero visibility." Both are enforced structurally,
not just by convention:

- There is no scheduled job, crawler, or API integration that creates
  these rows — only the `POST /sites/{id}/aeo/observations` endpoint,
  which always attributes the row to the authenticated user who
  submitted it (`recorded_by_user_id`).
- The dashboard's empty state for this table literally reads **"Not
  measured"** when no rows exist, not a 0% or a blank chart.

An `AUTHORISED_API_SOURCES` adapter (for a future, credentialed,
legitimate AI-visibility data provider) is a documented extension point,
not implemented — there is no such provider integration in this batch.

## API and dashboard

`/sites/{id}/aeo/readiness` (latest snapshot), `/sites/{id}/aeo/observations`
(list/create/delete). Readiness is recomputed as part of the same
`geo_aeo_sync` job geographic intelligence uses (see
`docs/GEOGRAPHIC_INTELLIGENCE.md`), since several of its components read
the same site state. The **AI Search Intelligence** dashboard page shows
the readiness breakdown by component and a table of recorded
observations with a form to add new ones — genuinely stored and read
back, never a placeholder chart.

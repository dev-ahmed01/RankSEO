# Technical SEO Doctor (Phase 7)

A deterministic rule engine that audits the existing crawl inventory
(`Page`, `PageSnapshot`, `PageLink` — all Phase 2 data) for technical
problems, tracks them as real lifecycle-managed issues, and rolls them
up into an explainable health score. No new network calls: every rule in
`apps/api/rankseo/technical/rules.py` is a pure function over data the
crawler already stored.

## Rule registry

`rules.py` registers each rule with `@rule("rule_id")`. A rule is
`AuditContext -> list[RuleFinding]`; `engine.py` runs every registered
rule and never needs to know how many exist or what they check.

Implemented, by category (21 rules total):

- **Crawling/indexing**: `broken_page`, `redirect_loop`,
  `redirect_chain_long`, `orphan_page_candidate`,
  `excessive_crawl_depth`, `unexpected_noindex`.
- **Metadata/on-page**: `missing_title`, `missing_meta_description`,
  `missing_h1`, `multiple_h1`, `duplicate_title`,
  `duplicate_meta_description`.
- **Canonical/international**: `missing_canonical`,
  `canonical_to_unhealthy_target` (covers both "points to a non-200
  page" and "canonical cycle"), `hreflang_missing_reciprocal`.
- **Structured data**: `invalid_json_ld`.
- **Links/architecture**: `broken_internal_link`.
- **Performance/accessibility**: `slow_response_time`,
  `oversized_html_payload`, `missing_alt_text`, `mixed_content`.

Severity and confidence are set per rule, not uniformly — a missing meta
description is `low`, a redirect loop is `critical`. Grouped rules
(`duplicate_title`, `duplicate_meta_description`) produce **one** issue
covering every affected page, not one issue per page, by design (see
"health score" below for why this matters).

### Explicitly deferred (not silently skipped)

- **Core Web Vitals / Lighthouse lab or field data** — requires a real
  browser or an authorised PageSpeed Insights call. Response time is
  tracked (`slow_response_time`) but is explicitly *not* presented as a
  Core Web Vital; CLAUDE.md is specific that ordinary HTTP timing must
  never be conflated with CWV.
- **Google URL Inspection index status** — requires live GSC credentials,
  already tracked as an outstanding external dependency (see
  `docs/GSC_OAUTH_REVIEW.md`). `Page.google_index_status` exists and is
  ready to receive it once credentials exist.
- **Sitemap coverage gaps** ("important pages missing from sitemap",
  "invalid sitemap references") — the crawler discovers sitemaps
  (`crawl/sitemap.py`) but does not currently persist the discovered URL
  set separately from the page inventory, so there is nothing yet to
  diff against. Would need a small, additive crawler change (store
  `CrawlRun.sitemap_urls` or similar) before this can be a real rule
  rather than a guess.
- **Robots.txt restriction/conflict analysis** — the crawler already
  respects robots.txt (`crawl/robots.py`) and records `crawl_block_reason`
  per page, but a dedicated "robots.txt conflicts with sitemap" rule
  needs the raw parsed robots rules retained alongside the crawl run,
  which isn't stored today.

## Issue lifecycle

`TechnicalIssue.status` moves through `detected → reviewed →
fix_proposed → approved → applied → verified → resolved`, with
`false_positive`, `accepted_risk`, `deferred`, and `failed_remediation`
reachable from the open states (enforced server-side in
`api/technical.py`'s `_FORWARD` transition table — the same pattern
Phase 3's `Opportunity` transitions use). This is deliberately a
**separate, richer** state machine from `Opportunity`'s — conflating
"this technical issue is resolved" with "this caused a measured organic
improvement" is exactly the mistake CLAUDE.md calls out to avoid, so
Phase 7 has no code path that marks an `Experiment` decision from a
`TechnicalIssue` status change.

### Deduplication and reopening

Every finding has a `dedupe_suffix`; the engine's `_dedupe_key(rule_id,
suffix)` becomes `TechnicalIssue.dedupe_key`, unique per site. On each
audit run:

- A finding with no existing issue → a new `TechnicalIssue` row.
- A finding matching an existing issue → the issue's evidence/severity
  refresh in place; if it had been sitting in `resolved`, it flips back
  to `detected` and `reopen_count` increments.
- An existing open issue whose finding no longer appears → auto-resolved
  (`resolved`, `resolved_at` set, a note explaining why).

`test_technical_engine.py::test_resolved_issue_reopens_when_it_genuinely_recurs`
exercises the full cycle: detect → manually resolve → genuinely fixed
(stays resolved) → breaks again (reopens, `reopen_count == 1`).

## Health score

`scoring.py`, weights from CLAUDE.md: crawling/indexing 30%,
canonical/international 20%, on-page 15%, links/architecture 15%,
structured data 10%, performance/accessibility 10%.

The deduction model is the part worth reading carefully. Open issues are
grouped by `(category, rule_id)` **before** scoring, and each group's
deduction is:

```
deduction = severity_points[max_severity] * reach_fraction
reach_fraction = |union of affected pages for this rule| / total_pages
```

severity_points: critical 40, high 20, medium 8, low 3, info 0.

This is the direct implementation of CLAUDE.md's "avoid allowing
thousands of trivial issues to outweigh a critical site-wide indexing
problem": grouping by rule first means a thousand single-page occurrences
of the *same* narrow rule collapse into one reach-weighted deduction, not
a thousand independent ones. A rule that genuinely affects most of the
site (`reach_fraction` near 1.0) dominates the category score regardless
of severity label; a rule that touches one page out of thousands stays
small regardless of how "critical" its severity tag is, because its
actual blast radius is small. Deductions across different rules in the
same category still sum (two distinct real problems should both count),
capped at 100 so a category score never goes negative.

A category with zero crawled pages is marked not-evaluable and dropped
from the weighted average, with the remaining weights renormalised —
the same pattern Phase 3/4 scoring already uses, so a site with no crawl
data yet gets `overall_score: null`, never a misleading 100 or 0.
`is_provisional` is set below 10 crawled pages as a simple, documented
coverage signal.

Every health check is snapshotted (`TechnicalHealthSnapshot`) after each
audit run, giving a real trend line (`GET
/sites/{id}/technical/health`'s `history`), not a single always-current
number.

## API surface

`/sites/{id}/technical/issues` (list, filter by status/category/severity/
rule/page, search), `/sites/{id}/technical/issues/{id}` (detail),
`PATCH .../issues/{id}` and `POST .../issues/bulk` (lifecycle
transitions, server-enforced), `/sites/{id}/technical/audits` (history,
trigger via the existing job queue — `technical_audit`, idempotency-keyed
per site so a double-click can't queue two), `/sites/{id}/technical/health`.

## Dashboard

`apps/web/src/app/technical/page.tsx`: health score + per-category
breakdown, filterable/paginated issue table, a detail drawer with the
allowed-transition buttons for the current status, and a "Run audit"
button wired to the job queue. Added to the sidebar under "Analyse".

## Tests

`apps/api/tests/test_technical_engine.py`, 18 tests: one rule per
category exercised on a synthetic site (broken page, redirect loop,
missing title/description severity, duplicate-title grouping, canonical
to a broken target, unexpected noindex requiring review rather than
auto-fixing, invalid JSON-LD, broken internal link, mixed
content/missing alt/oversized payload, orphan page, excessive depth),
plus dedup-across-runs, reopen-on-recurrence, auto-resolve, the
reach-weighting claim itself (one wide-reach rule costs more than many
narrow ones), insufficient-data handling, and tenant isolation.

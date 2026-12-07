# Feature completeness register (Phases 1-9)

A transparent audit of CLAUDE.md's Phase 1-9 requirements against what
is actually implemented, as of PR #3. Compiled from every phase doc's
own "deferred"/"not implemented" sections — cross-check against those
docs if a line here seems to need more detail than fits in one row.
Status definitions: **Done** = implemented and tested; **Partial** =
implemented but with a known, real gap; **Deferred** = not built,
reasoned about explicitly, not silently skipped.

## Fully implemented

| Area | Phase | Notes |
|---|---|---|
| Multi-tenant auth, sessions, CSRF, roles, audit log | 1 | 55+42 tests (`test_auth_and_tenancy.py`, `test_api_journey.py`) |
| Onboarding, site verification (file/DNS/Google), business profiles | 1 | |
| SSRF-hardened crawler, sitemap/robots, issue detection | 2 | 42+17 tests (`test_netguard.py`, `test_crawler.py`) |
| GSC OAuth (PKCE, encrypted tokens, refresh) — contract only | 2 | See "External dependencies" below |
| CSV import, idempotent daily ingestion | 2 | |
| Query clustering, relevance/exclusion engine, opportunity scoring | 3 | 59+25 tests |
| Metadata generation, 7-component scoring, hard validation | 4 | |
| Signed-manifest publishing connector, 3-mode policy | 5 | |
| Experimentation engine (audited by a senior-statistical pass in Batch 2.1), continuous learning wired into generation | 6 | |
| Concurrent publishing safety (real PostgreSQL row locks) | Batch 2.1 | |
| Technical SEO: 21-rule registry, issue lifecycle, health score | 7 | 18 tests |
| Content gaps, content decay (cross-module, reads Phase 7), internal linking (perf-hardened, 70.9x) | 8 | 21+6 tests |
| Cannibalisation detection | 3 (reused by 8) | Not rebuilt for Batch 3 |
| Competitor monitoring (SSRF-safe reuse), competitive gaps | 9 | |
| Geographic entities, local SEO readiness | 9 | |
| GEO/AEO readiness (reuses Phase 7/8 evidence) | 9 | |
| AI visibility observations (user-supplied) | 9 | |

**700 backend tests, 3 PostgreSQL concurrency tests, 16 connector-SDK
tests, 22 web tests all pass** as of PR #3's last commit. See
`docs/BUILD_STATUS.md` for the exact command output.

## Partially implemented (real, working, with a specific known gap)

| Area | Gap | Priority if closing |
|---|---|---|
| GSC OAuth | Never exercised against a real Google account/property — mocked-contract tests only | **High** — blocks any live-data customer, not a code risk, a validation gap. See `docs/GOOGLE_OAUTH_SETUP.md` §6 |
| Technical SEO | No Core Web Vitals/Lighthouse data (needs a real browser or PageSpeed Insights API); no Google URL Inspection index status (needs live GSC creds); no sitemap-coverage-gap rule (crawler doesn't persist discovered sitemap URLs separately); no robots.txt conflict rule (raw parsed rules not retained per crawl) | Medium — each is a bounded, additive extension, not a rewrite |
| Content decay | No explicit seasonal-pattern comparison (would need ≥395 days of history to verify honestly; no fixture has that much yet) | Low until a real site accumulates enough history |
| Internal linking | Suggestion-only — no automatic publish path exists, because no typed, fingerprint-checked, rollback-capable content-block publisher exists yet on top of Phase 5's manifest protocol | **High** — this is the single biggest concrete gap blocking any Phase 8/9 recommendation from ever becoming "apply it for me," not just internal links |
| Internal linking performance | Fixed from 646.87s to 9.12s at 1,850 pages (70.9x), but still super-linear (~O(n^1.9)) on a low-vocabulary-diversity fixture; 10,000-page scale not measured this session | Medium — real sites likely scale better than the synthetic fixture, but unverified |
| Scheduled jobs | Only `experiment_sweep` has a cron-ready CLI command; Phase 7-9's own jobs (technical audit, content intelligence, geo/AEO sync, competitor monitoring) only run on manual/API trigger, no equivalent sweep command yet | Medium — straightforward to add, follows an existing exact pattern |
| Geographic/local SEO | No real Google Business Profile adapter (would need live GBP API credentials, which don't exist here) | Low until a customer specifically needs it |

## Deliberately deferred (reasoned about, not attempted)

| Area | Reason | Where documented |
|---|---|---|
| WordPress/Shopify/other CMS connector adapters | Manifest protocol is adapter-agnostic by design; only the Next.js/Node SSR example is wired up — CLAUDE.md's own "extensible adapters for future..." wording scoped this out of Batches 1-3 | `docs/PUBLISHING_SECURITY.md`, `docs/BATCH_4_ROADMAP.md` (Phase 11) |
| Automated AI-platform visibility scraping | CLAUDE.md explicitly forbids scraping restricted consumer AI interfaces; observations are user-supplied only by design, not a stopgap | `docs/AI_SEARCH_INTELLIGENCE.md` |
| Revenue/conversion attribution or forecasting | No conversion data exists anywhere in this system; CLAUDE.md forbids inventing revenue estimates without real conversion data | `docs/BATCH_4_ROADMAP.md` (Phase 10) |
| Agency accounts, billing/subscription management | Out of this product's current scope entirely — no multi-customer-account model, no payment processing anywhere in the codebase | `docs/BATCH_4_ROADMAP.md` (Phases 11-12) |
| Redis/Celery, a distributed rate limiter or lock service | Deliberate architecture deviation for a modest-VPS deployment — a DB-polling job queue (`jobs.py`) and `SELECT ... FOR UPDATE` row locks (PostgreSQL) do the same job without the extra infrastructure | `docs/architecture.md`, `docs/CONCURRENCY_HARDENING.md` |

## External dependencies (not fixable by writing more code)

- **Live Google Cloud project + Search Console property + consenting
  Google account** — the one dependency that blocks calling GSC OAuth
  fully "done" rather than "contract-tested." See
  `docs/GOOGLE_OAUTH_SETUP.md`.
- **Real competitor domains to monitor, and real customer websites**
  (Workspace by Emlen, Accom by Emlen, or any other real site) — every
  test so far runs against synthetic fixtures by design (CLAUDE.md
  requires this); real-world validation is `docs/CUSTOMER_ZERO.md`'s
  entire purpose.
- **A real Google Business Profile API credential**, if local SEO
  readiness is ever extended to read live GBP data instead of only this
  site's own verified profile + crawled pages.

## Production risks worth knowing before going live

- **No automatic content-block publishing anywhere.** Every Phase 8/9
  recommendation is suggestion-only. This is a safety property, not a
  missing feature in the sense of "forgot to build it" — but it does
  mean Customer Zero's actual SEO work (writing new headings, fixing
  internal links) stays manual until that publisher exists.
- **Phase 7-9 jobs need a human (or a future cron command) to trigger
  them.** Nothing currently re-audits a site's technical health,
  content gaps, or competitor pages on a schedule without someone
  clicking "Run" or a new CLI command being written (see the table
  above).
- **Internal linking's scaling behaviour on a real site is unverified**
  — only measured against a synthetic fixture with unusually repetitive
  vocabulary. Watch its timing on the first real site with several
  thousand pages; if it's slow, the fix (tighter candidate pruning, or
  genuinely sparse per-page sampling) is a bounded follow-up, not a
  rewrite — see `docs/INTERNAL_LINKING_ENGINE.md`.

## Scalability limitations, stated plainly

- Internal linking: see above — super-linear on a low-vocabulary-
  diversity corpus, not yet verified at 10,000+ pages.
- Content gap detection issues one DB query per evaluated query cluster
  (bounded at 500 clusters per run) — not a measured bottleneck this
  session, but worth watching if a site accumulates thousands of
  clusters.
- Competitor monitoring is capped at 20 URLs per competitor by design
  (`MAX_MONITORED_URLS`) — intentional, not a scale limitation to "fix."

## Known technical debt

- `rankseo/content/linking.py`'s token-index optimisation (Batch 2.1
  style lesson, documented in `docs/HANDOFF.md`) should be checked
  before any future module compares many pages/items pairwise — the
  same mistake (recomputing expensive per-item state inside an all-pairs
  loop) is exactly the kind of thing worth grepping for if Batch 4 adds
  another "compare many things to each other" feature.
- `docs/HANDOFF.md`'s composite-FK gotcha (`UniqueConstraint(id, workspace_id)`
  required on any table a later table composite-FKs into) bit this
  project twice across different batches before being caught by
  SQLite's own constraint enforcement both times — a linting rule or a
  model-definition helper that enforces this automatically would remove
  the recurring risk entirely; not built this batch.

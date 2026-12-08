# Feature completeness register (Phases 1-12)

A transparent audit of CLAUDE.md's Phase 1-12 requirements against what
is actually implemented. Originally compiled as of PR #3 (Phases 1-9);
updated for Batch 4 (Phases 10-12, `feat/batch-4-phases-10-12`) rather
than left to go stale, since several rows below were written when
revenue attribution, agency accounts, and CMS adapters were still
future work and are now real, tested code — see
`docs/BATCH_4_IMPLEMENTATION.md`. Compiled from every phase doc's own
"deferred"/"not implemented" sections — cross-check against those docs
if a line here seems to need more detail than fits in one row. Status
definitions: **Done** = implemented and tested; **Partial** =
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
| Revenue attribution (reuses Phase 6's experiment engine), GA4 integration (reuses Phase 2's OAuth stack), conversion-goal qualification mapping, forecasting with explicit confidence labelling | 10 | 52 tests across all Phase 10-12 files |
| Agency accounts (reuses Phase 1's membership model — no parallel tenancy), WordPress connector adapter (reuses Phase 5's manifest protocol), Shopify integration (documented push exception — see `docs/SHOPIFY_INTEGRATION.md`) | 11 | |
| Billing/subscriptions (plans as data, not code), Stripe webhook handling with idempotent processing, server-side usage metering, platform admin surface, privacy export/deletion-request | 12 | |

**769 backend tests, 3 PostgreSQL concurrency tests (re-run live this
session), 16 connector-SDK tests, 22 web tests all pass — 810 total**
as of the eleventh session's final runtime acceptance pass. See
`docs/BUILD_STATUS.md`'s eleventh session for the exact command output.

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
| Other CMS connector adapters beyond WordPress/Shopify (Wix, Squarespace, Webflow, etc.) | The manifest protocol is adapter-agnostic by design (proven twice now — once by the Node SDK, once by the WordPress plugin); a third adapter is additional, bounded work, not architecture work | `docs/WORDPRESS_CONNECTOR.md`, `docs/SHOPIFY_INTEGRATION.md` |
| Automated AI-platform visibility scraping | CLAUDE.md explicitly forbids scraping restricted consumer AI interfaces; observations are user-supplied only by design, not a stopgap | `docs/AI_SEARCH_INTELLIGENCE.md` |
| Conversion-data CSV import as a dedicated endpoint | GA4 sync and the authenticated webhook both feed `ConversionEvent` today; a CSV path mirroring Phase 2.5's GSC import rigor (schema, preview, rejection report) was not built this batch | `docs/REVENUE_INTELLIGENCE.md` §10.2 |
| Account-deletion purge execution | The request/14-day-grace-period/cancel mechanism and its audit trail exist and are tested; the scheduled job that actually reads due `AccountDeletionRequest` rows and deletes the workspace's data was not wired up this batch | `docs/BILLING.md` §12.6 |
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
- **A live Google Analytics 4 property** — GA4 sync reuses Phase 2's
  already-tested OAuth stack but has never itself connected to a real
  property. See `docs/REVENUE_INTELLIGENCE.md` §10.1.
- **A real Stripe account (test mode is enough)** — webhook handling and
  Checkout Session creation are contract-tested against Stripe's
  documented shapes, never against an actual Stripe sandbox. See
  `docs/BILLING.md`.
- **A real Shopify Partner account and development store** — the Admin
  API integration is contract-tested against a mocked transport only.
  See `docs/SHOPIFY_INTEGRATION.md`.
- ~~A real WordPress installation~~ — **done, including Yoast/Rank
  Math/pretty permalinks/rollback**: a genuine, disposable WordPress +
  PHP 8.2 + MySQL Docker environment was built and the connector plugin
  was runtime-tested against it for real — activation, real
  signed-manifest fetch/verify against the real Python backend, metadata
  application, native fallback, offline behaviour, credential
  revocation, pretty permalinks on a hierarchical page, and Yoast SEO
  29.0 and Rank Math 1.0.283 each installed fresh and tested
  independently. Three real bugs were found and fixed across sessions:
  two URL-matching bugs (tenth session) and, this session, a genuine
  Rank Math compatibility gap (its own frontend head pipeline never
  fires until its setup wizard is completed, which silently produced
  zero meta description tags under the plugin's old
  `defined('RANK_MATH_VERSION')`-based logic; fixed with an
  output-buffered fallback that checks actual rendered output instead).
  A full connector publish/rollback/replay-protection cycle was also run
  against a real demo page end to end this session. See
  `docs/WORDPRESS_CONNECTOR.md` and `docs/BUILD_STATUS.md`'s eleventh
  session.
- ~~A running Docker daemon and a live PostgreSQL instance~~ /
  ~~`infra/docker-compose.prod.yml` itself~~ — **done**: the dev-shaped
  `compose.yaml` stack was built and runtime-validated in the tenth
  session (3 real Docker/runtime bugs fixed — see `docs/BUILD_STATUS.md`
  tenth session), and this session separately built and ran the actual
  production-shaped `infra/docker-compose.prod.yml` in an isolated
  project, finding and permanently fixing a real internal web→api
  `TrustedHostMiddleware` host-header gap. All 11 migrations replayed
  against real Postgres with zero drift (re-confirmed again this
  session after a new migration), the 3 real-PostgreSQL concurrency
  tests passed for real, and `infra/backup.sh`/`infra/restore.sh` were
  both actually run against each compose file in their respective
  sessions — a real backup, restored into a separate disposable
  database, and verified matching the source.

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

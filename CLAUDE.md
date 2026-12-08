# RankSEO — Claude Code build contract

## Mission
Build RankSEO, a multi-tenant, evidence-driven SEO optimisation SaaS that connects to authorised websites, learns from search performance and eventually publishes approved, reversible changes. Product name is RankSEO. Repository: dev-ahmed01/RankSEO.

This is Batch 1 (Phases 1–3). Implement the actual runnable system in one execution sequence, not just plans, screenshots, or static dashboards. Inspect the repository first; preserve existing work. Use a feature branch, commit at each phase gate, run tests, and open a PR if available. Do not merge or deploy to production automatically. Do not ask for paid API keys. Missing live Google credentials are a configuration limitation, not an excuse to stop; use labelled fixtures and a real CSV import path, while implementing actual OAuth integration.

## Product constraints
- No paid AI, keyword data provider, or runtime LLM dependency in Batch 1. Deterministic logic first.
- Search Console impressions are observed site impressions, not total market search volume. Never conflate them. No invented search data, rankings, or guaranteed outcomes.
- Google chooses displayed titles/snippets. Never promise ranking improvements from meta descriptions. Do not rotate by visitor, search query, or crawler; no cloaking. No customer website changes in Batch 1.
- A page must be genuinely relevant to a query and the business must actually serve it. Excluded markets/services are hard blocks. Prioritise commercial fit, not raw traffic.
- Authorised properties only; verification before crawling or connecting data. Minimise stored user data, never log tokens, no secrets in git. No scraping Google search results.
- Keep deployment simple for a modest VPS. No microservice sprawl, Kubernetes, vector database, or paid services. All network calls are in workers; no AI or crawling on customer page requests.
- Explicitly distinguish demo and real workspaces; never mix fixture data into live analytics.

## Architecture (proposed baseline)
Monorepo: Next.js/TypeScript dashboard, Tailwind + shadcn/ui, FastAPI Python API, SQLAlchemy + Alembic, PostgreSQL, Redis + Celery worker/beat, HTTPX + BeautifulSoup; optional Playwright only when necessary and separately sandboxed. Docker Compose for local development, API and web health endpoints, env.example, pinned compatible dependencies and lockfiles. Use supported stable versions. Prefer a modular monolith; record any necessary deviations in docs/architecture.md. API at /api/v1 with OpenAPI contracts; same-origin proxy for browser requests; typed client and consistent error/pagination schema.

Suggested paths: apps/web, apps/api (rankseo modules auth, workspaces, sites, crawl, search_console, intelligence, jobs), docs, tests, infra, compose.yaml. Keep shared domain logic testable independently of UI and network.

## Phase 1 — Platform foundation and product design
### Build
1. Create monorepo, repeatable local setup, migrations, CI for lint/typecheck/build/unit/integration tests, health checks and an explicit development seed command. Make production config fail closed on insecure defaults.
2. Implement real authentication with a maintained library or established server-side session implementation; password hashing with Argon2id if password-based, secure HttpOnly SameSite cookies, CSRF protection for state-changing requests, session expiry/revocation, login rate limits. No hardcoded shared admin password. Document setup for first owner.
3. Implement multi-tenancy: workspaces, memberships (owner, editor, viewer), sites, site verification, business profiles, audit events, job runs, integration connections. Every tenant-owned row scoped by workspace; use tenant-consistent foreign keys and server-side resource checks. Viewer read-only, editor manages authorised site data, owner manages memberships/credentials. Add cross-tenant IDOR and role tests.
4. Onboarding: create workspace, register HTTPS domain or URL prefix, business name, category, locale, served countries/cities/services, excluded locations/services, brand constraints, optional conversion goals. Verification via DNS TXT or well-known token, or authenticated Google property permission combined with explicit authorisation. Require verified site for live crawl/import; demo uses a controlled fixture origin.
5. Build a premium, restrained enterprise UI: neutral canvas, one blue accent, clear typography, consistent 8px spacing rhythm, compact tables, sidebar and website switcher, useful empty/loading/error states, accessible keyboard navigation, responsive desktop/mobile, accessible charts. No gradients, generic marketing filler, excessive cards or fake growth indicators. Use real API data for all UI. Screens: Overview, Websites, Pages, Search Intelligence, Opportunities, Integrations, Activity, Settings. Future modules may be listed as planned only, not nonfunctional buttons. Overview charts must indicate data source and period.
### Gate
Fresh clone can boot with documented commands. Owner can sign in and register sites. Role and tenant tests pass. Data persists after restart. Demo and empty live workspace both work. Responsive screenshots or a recorded UI smoke test; list actual test outputs.

## Phase 2 — Search data and website intelligence
### Build
1. Site crawler: fetch robots.txt, discover sitemap indexes and URL sets, then internal links. Normalise URLs conservatively (preserve significant query params), resolve relative links, remove fragments, dedupe, track redirects and canonical separately. Enforce approved origin/host scope, robots rules, request budgets, crawl depth, concurrency and timeouts. Default 1,000 pages per crawl, 2 requests/sec per host, two concurrent requests per host; configurable lower bounds and caps. Use identifiable user agent. Recheck every redirect and connection target, block private/loopback/link-local/reserved IPs, IPv4-mapped IPv6, metadata endpoints, credentials in URL, non-HTTP(S), and DNS rebinding; pin validated resolution to the actual socket or use a controlled egress proxy. Bound response size, decompression, sitemap XML parsing (no external entities) and redirect count. Verification requests have the same protection. Local integration fixtures must not weaken production controls.
2. Extract status, response time, final URL, title, meta description, H1s, headings, canonical, robots meta and X-Robots-Tag, hreflang, JSON-LD presence/validity, content fingerprint, bounded visible text, word count, internal links and basic crawl issues. Distinguish crawl eligibility, inferred indexability and actual Google index status; never label a page indexed merely because it returned HTTP 200. Store crawl runs, immutable page snapshots and current page inventory; show changes over time.
3. Google Search Console: implement server-side OAuth with read-only webmasters scope, state bound to authenticated user/session and short expiry, PKCE where supported, encrypted refresh tokens with key from environment, token expiry/revocation, property selection and permission checks. Store exact property IDs (sc-domain or URL prefix) and validate membership/scope; do not invent credentials or mark connected unless successful. Handle token refresh, reconnect/disconnect and user access revocation. Document callback and Google Cloud configuration.
4. Daily Search Analytics ingestion with configurable initial 90-day backfill, idempotent per-date jobs, bounded pagination (rowLimit up to 25,000), quotas, retry with jitter/backoff, progress and error reporting, final-data watermark, Pacific date semantics, and reconciliation of recent days. Respect API row coverage limitations; no claim of complete query coverage. Store separate dataset grains (site totals, page daily, page+query daily, optional country/device breakdown). Never add incompatible grains or average CTRs/positions unweighted: CTR=sum(clicks)/sum(impressions); average position weighted by impressions within matching grain. Null when denominator unavailable. Query-level totals may differ from page totals; label missing/omitted data, distinguish incomplete recent days from zero.
5. Implement CSV import (downloadable schema, validated dates/URLs/counts/CTR/position, preview, explicit selected property, duplicate handling, rejection report, transaction or resumable safe batches, file size caps). Import GSC page and query exports as separate grains; clearly distinguish aggregate-period exports from daily records and do not fabricate daily observations. Persist source and coverage. Seed synthetic demo data with clear labels.
6. UI: crawl queue/status/cancel and last crawl; page inventory with search/filter/sort/pagination, detail snapshots; search trends, top pages, queries, clicks/impressions/CTR/position, date comparison and supported segmentation. Filter query vs page reports correctly. Provide CSV export, integration status, last sync/coverage/errors, and manual sync.
### Gate
Authorised test fixture crawls successfully; parser and security tests pass; repeated imports/syncs are idempotent; job retries and cancellation work. Dashboard numbers reconcile with known fixture totals. OAuth is functional when credentials supplied; mocked HTTP contract tests verify the path without live credentials. Never report live OAuth success unless tested live.

## Phase 3 — Keyword and opportunity intelligence
### Build
1. Query normalisation (Unicode, case, whitespace), deterministic lexical clustering with transparent similarity and intent rules; preserve original queries and locale. Allow manual overrides, business synonyms and explicit inclusion/exclusion. No paid embeddings or LLM. Detect branded/non-branded where configured, commercial/transactional/local/informational/navigational/unknown intent with confidence.
2. Match queries to relevant canonical/eligible pages using observed page-query data, page text/title/H1 and verified business facts; do not automatically target a page with no evidence. Hard-block explicitly excluded markets/services, unrelated or ineligible pages, and unsupported claims. Ambiguous relevance or intent goes to review.
3. Compute explainable opportunity types: high impressions/low CTR vs site-specific matched position/device/brand cohorts, near-page-one opportunities (e.g. avg position 8–20, clearly labelled heuristic), rising demand proxy, declining clicks/impressions, missing/duplicate metadata, potential cannibalisation (multiple URLs for same query, review required). Avoid comparing incomplete periods, low-sample queries, unrelated cohorts and zero denominators. Distinguish opportunity vs confirmed diagnosis. Separate technical issues without search data from data-driven scores.
4. Compare complete equal-length windows (default 28 vs prior 28 days); position bucket CTR baselines from sufficient site data, with explicit sample sizes and fallback 'insufficient evidence' if needed. Use smoothed rate estimates for small samples when justified and document formulas. Calculate conservative incremental-click estimate = impressions * max(0, baseline CTR - actual CTR), when valid, not a forecast guarantee. No revenue estimates without actual conversion data.
5. Default opportunity score (0–100): 20% observed demand, 30% business relevance, 25% commercial intent, 15% ranking/CTR opportunity, 10% trend. Version the weights; normalize using documented bounded transforms, enforce hard exclusions separately, avoid missing signals masquerading as zeros, report coverage and confidence. Provisional scores clearly marked if data sparse. Configurable thresholds, evidence and reason codes; unit test every input, boundary, and exclusion. Example: demand 80, relevance 95, intent 90, opportunity 75, trend 60 => 84.25 (display 84). Explicitly excluded geography overrides 100 score.
6. Persist opportunity runs, clusters/memberships, opportunities and evidence, score components, rule version, evaluation windows, state (new, reviewing, accepted for later optimisation, dismissed, deferred), notes, owner and timestamps. Dedupe by stable site/page/query cluster/type keys, avoid re-opening dismissed items without material evidence, preserve history. Recompute on new data and manual run; no external website writes.
7. UI: actionable Opportunities table with page, query cluster, type, impressions, CTR, position, score, confidence, reason, status, impact estimate when available. Filters/search/sort, bulk review, detail drawer with baseline comparison, score breakdown, source and dates, business eligibility and recommended action (metadata/content/technical review only). Keyword explorer, cluster details, intent and geo filters only when supported, excluded-query report, editable business profile/scoring settings. No chart without real/labelled data.
### Gate
Run full flow: onboard -> verified fixture crawl -> import/sync -> inspect page/query analytics -> run scoring -> review/dismiss/accept -> audit events. Include fixtures for an accommodation business excluding London and a virtual-office business serving Bangalore; both synthetic, no real site crawl. Show expected score 84, exclusion overrides, insufficient data handling, idempotent recomputation, weighted aggregation and isolation. Run end-to-end UI test and performance smoke for 1,000 pages and at least 50,000 synthetic query rows; document hardware, timings, limits and bottlenecks. Avoid unbounded queries and N+1.

## Data/API design minimum
Tables/entities: users, workspaces, memberships, sites, business_profiles, verification_challenges, integration_connections, job_runs, audit_events, crawl_runs, pages, page_snapshots, page_links, search_imports, search_site_daily, search_page_daily, search_page_query_daily, query_clusters, cluster_members, opportunity_runs, opportunities, opportunity_evidence. Add scoped uniqueness, indexes for site/date/page/score, foreign keys, timestamps, provenance and migration tests. Document retention and deletion. Never store refresh token plaintext. Use transactional job state transitions, unique idempotency keys and locks to avoid duplicate concurrent work.

Endpoints (names may be refined): /auth, /workspaces, /sites, /sites/{id}/verify, /sites/{id}/business-profile, /sites/{id}/crawls, /sites/{id}/pages, /integrations/google, /sites/{id}/search/sync, /sites/{id}/search/import, /sites/{id}/search/analytics, /sites/{id}/clusters, /sites/{id}/opportunities, /jobs/{id}, /audit. Auth/authorization on every route; callback verifies state. Cursor or bounded offset pagination; validated sort fields and query parameters.

## Operating rules and final deliverables
- Work sequentially through all three phases in one session. Plan briefly, implement, run gates, fix failures, then proceed; never claim a failed/unrun check passed. If a gate is blocked by external credentials, continue with labelled fixture mode and record the live validation gap. If limited by execution budget, prioritise vertical slice and preserve remaining work explicitly.
- Make commits for each completed phase. Maintain docs/BUILD_STATUS.md after each phase with done/partial/blocked status, commands/output, migrations, screenshots where possible, known issues and next steps. Include README (setup, env vars, seed, verification, OAuth setup, usage, troubleshooting), docs/architecture.md, docs/data-dictionary.md, docs/scoring.md (exact formulas/limits), docs/security.md and docs/HANDOFF.md for Codex.
- Final report: branch/commit SHAs, phase-by-phase actual status, tests actually run and results, how to start and use, remaining external dependencies and next batch plan. Do not fake deployments or integrations. No production publishing or auto-merge.
- Reserve Batch 2 for phases 4–6: adaptive metadata candidate generation, approved server-side publishing connector with cached version/rollback, controlled experimentation and learning. Batch 3 phases 7–9: technical SEO fixes, content/internal links, competitor/geographic/AI search intelligence. Batch 4 phases 10–12: conversion attribution/forecasting, agency/CMS connectors, billing/scaling. These are out of scope now.

## Official references
https://developers.google.com/webmaster-tools/v1/searchanalytics/query
https://developers.google.com/webmaster-tools/v1/how-tos/all-your-data
https://developers.google.com/webmaster-tools/limits
https://developers.google.com/webmaster-tools/v1/api_reference_index
https://developers.google.com/search/docs/crawling-indexing
https://developers.google.com/search/docs/crawling-indexing/ask-google-to-recrawl

Start implementation now. Do not stop after a plan or ask for routine architecture confirmation.

## Batch 2 completion record (Phases 4-6)

Added after Batch 2 was implemented, as a permanent record alongside the
original brief above — nothing above this section was changed or removed.

Branch `feat/batch-2-phases-4-6` (from `feat/batch-1-phases-1-3`, PR #1,
unmerged), three commits (`5b7ad69` Phase 4, `da19377` Phase 5, `5300c3c`
Phase 6). Full detail: `docs/BATCH_2_IMPLEMENTATION.md` (overview),
`docs/METADATA_ENGINE.md`, `docs/CONNECTOR_SDK.md`,
`docs/PUBLISHING_SECURITY.md`, `docs/EXPERIMENTATION_ENGINE.md`,
`docs/LEARNING_ENGINE.md`, `docs/BUILD_STATUS.md`, `docs/HANDOFF.md`.

Decisions worth recording here specifically, because they shape how any
future batch should extend this code:

- **Phase 4 and Phase 3 scoring are deliberately separate
  implementations** (`intelligence/scoring.py` vs
  `optimisation/scoring.py`) of the same renormalise-don't-zero pattern,
  not a shared module — the two domains have different hard-exclusion
  semantics (a rejected metadata candidate is never surfaced at all; an
  excluded opportunity is still stored, visibly, at score 0).
- **Phase 5 is a strict pull model.** RankSEO signs a manifest; the
  connector fetches, verifies, and applies it on its own schedule. No code
  path anywhere in `rankseo/publish/` sends a request that writes to a
  customer's server. The connector SDK (`packages/connector-sdk`) is a
  real, separately-testable npm package, not a stub.
- **"Automation" means exactly one thing everywhere.** Both Phase 5's
  deployment policy and Phase 6's adaptive actions gate automatic
  execution behind the identical double opt-in
  (`PublishingPolicy.mode == policy_based_automation` **and**
  `ConnectorInstallation.publishing_enabled`) — there is no second,
  looser definition of "automated" anywhere in this codebase.
- **The learning engine (Phase 6) is deliberately not wired into the
  Phase 4 generator yet.** The accessor exists and is tested
  (`experiments/learning.py::get_preference`); connecting it to the
  generator's strategy ordering was judged a real risk to already-tested,
  committed Phase 4 logic under this batch's time budget, not something
  the brief required this batch. Flagged as the first thing to pick up in
  Batch 3.
- **619 backend tests pass** (491 inherited from Batch 1 + 128 new),
  alongside 16 connector-SDK tests and 22 web-frontend tests, 0 Alembic
  migration drift across three new migrations, ruff/tsc clean, 0 npm audit
  vulnerabilities. See `docs/BUILD_STATUS.md` for the exact command output
  this was verified against.

## Batch 2.1 completion record (engineering hardening and validation)

Added after Batch 2.1 was implemented, as a permanent record alongside
the briefs above — nothing above this section was changed or removed.

Same branch as Batch 2 (`feat/batch-2-phases-4-6`), additional commits
on top. Full detail: `docs/CONCURRENCY_HARDENING.md`,
`docs/JOB_SCHEDULING.md`, `docs/GSC_OAUTH_REVIEW.md`,
`docs/PERFORMANCE_BENCHMARKS.md`, `docs/BUILD_STATUS.md`.

This batch closed out every open item the Batch 2 record above flagged:

- **The learning engine is now wired into the Phase 4 generator** —
  `experiments/learning.py::strategy_ranking_adjustment` feeds
  `optimisation/recommendations.py::rank_candidates_with_learning`, a
  bounded (±5/100), confidence-gated tie-breaker applied only *after*
  hard validation has already filtered the candidate pool, so a learned
  preference can never override a hard business exclusion or a failed
  factual check — structurally, not just by convention.
- **Concurrent publishing races are closed** with a real
  `SELECT ... FOR UPDATE` site-wide lock (PostgreSQL only; SQLite has no
  equivalent and the dev/test suite runs single-threaded against it),
  deterministic idempotency keys, and real unique constraints on
  version allocation — verified against a real `docker compose up -d db`
  with genuine multi-threaded concurrency tests, not mocks.
- **CI was actually broken** (never installed `pytest`, so the API job
  failed in ~19s before a single test ran) and is now fixed on every
  branch this project has open.
- **The statistical experimentation engine was audited** by a senior-
  statistical-engineering pass: pre-treatment balance checking,
  cluster-robust variance for multi-page control groups (never
  understating uncertainty from pooling alone), a cap on repeated
  significance testing, and explicit non-causal/suggestive-not-proof
  labelling on every result.
- **648 backend tests pass**, plus 3 real-PostgreSQL concurrency tests,
  16 SDK tests, 22 web tests. A connector-SDK rendering-overhead
  benchmark found and fixed a real O(n) lookup bug (~900x: 12.16µs to
  13.4ns/call).
- **Live Google OAuth remains explicitly, honestly unverified** — no
  real Google Cloud credentials exist in this environment. Recorded as
  an outstanding external dependency, never claimed as tested.

## Batch 3 completion record (Phases 7-9)

Added after Batch 3 was implemented, as a permanent record alongside the
briefs above — nothing above this section was changed or removed.

Branch `feat/batch-3-phases-7-9` (from `feat/batch-2-phases-4-6`, PR #2,
unmerged), PR #3. Full detail: `docs/BATCH_3_IMPLEMENTATION.md`
(overview), `docs/TECHNICAL_SEO_ENGINE.md`, `docs/CONTENT_INTELLIGENCE.md`,
`docs/INTERNAL_LINKING_ENGINE.md`, `docs/COMPETITOR_INTELLIGENCE.md`,
`docs/GEOGRAPHIC_INTELLIGENCE.md`, `docs/AI_SEARCH_INTELLIGENCE.md`,
`docs/PERFORMANCE_BENCHMARKS.md`, `docs/BUILD_STATUS.md`,
`docs/HANDOFF.md`.

Decisions worth recording here specifically, because they shape how any
future batch should extend this code:

- **All three phases are genuine, tested vertical slices, not the full
  hundred-plus-item brief verbatim.** Given the scope CLAUDE.md's Batch 3
  section describes (realistically weeks of work), every phase was built
  to cover each required category with real, working, tested code, reuse
  existing infrastructure aggressively, and document every deliberately
  deferred sub-item explicitly rather than fake or silently skip it. See
  each phase doc's own "explicitly deferred" section for the exact list.
- **Cross-module integration is real, not cosmetic.** Phase 8's content
  decay classifier reads a Phase 7 `TechnicalIssue` as evidence before
  classifying a decline's cause; Phase 9's GEO/AEO readiness index
  reuses Phase 7's health-score category and Phase 8's content-gap
  coverage directly rather than recomputing new heuristics.
- **The unified opportunity taxonomy already existed** (`Opportunity`'s
  free-form `type` field, from Phase 3) — Phase 8's `content_decay` and
  Phase 9's `competitive_gap` are new values of that field, not a new
  table. `TechnicalIssue` deliberately did **not** reuse `Opportunity`,
  because its required 11-state lifecycle is materially richer than
  `Opportunity`'s status enum.
- **A real, severe performance defect was found and fixed in this
  batch, not just measured.** Phase 8's internal-linking recommender
  took 646.87 seconds at 1,850 pages (an exhaustive all-pairs scan that
  re-tokenised each page's text on every comparison); fixed with an
  inverted token index proven lossless for the normal path by a direct
  brute-force comparison test, confirmed at **9.12 seconds (70.9x)** on
  a rerun at the identical scale. The fix's own candidate-set-as-a-`set`
  design introduced a second, independent non-determinism bug (tied
  scores breaking inconsistently), caught by the same test and fixed
  with an explicit secondary sort key. See
  `docs/INTERNAL_LINKING_ENGINE.md`.
- **Competitor monitoring reuses the crawler's SSRF-protected fetch path
  exactly** (`safe_fetch`/`fetch_robots`/`extract_page`) — there is no
  second, separate, potentially-weaker fetch implementation anywhere in
  `rankseo/competitive/`.
- **700 backend tests pass**, plus the 3 real-PostgreSQL concurrency
  tests (unchanged from Batch 2.1, not re-run live this session since no
  code they cover changed), 16 connector-SDK tests, 22 web tests. Three
  new migrations, each individually verified zero-drift and reconfirmed
  as part of a full from-scratch 7-migration chain replay. `ruff check`
  and `tsc --noEmit` both clean.
- **Live Google OAuth remains explicitly, honestly unverified** — no
  real Google Cloud credentials exist in this environment. Recorded as
  an outstanding external dependency, never claimed as tested. No new
  external credential dependency was added by this batch.

## Batch 4 completion record (Phases 10-12, final planned batch)

Added after Batch 4 was implemented, as a permanent record alongside
the briefs above — nothing above this section was changed or removed.
This is the last batch CLAUDE.md specifies (Phases 1-12); there is no
Batch 5 brief.

Branch `feat/batch-4-phases-10-12` (from `feat/batch-3-phases-7-9`, PR
#3, unmerged). Spanned two sessions: the first wrote
`docs/BATCH_4_ROADMAP.md` (specification only, per that session's own
brief), then a later session implemented Phase 10 (`b40bf9f`) and Phase
11 (`1a2bd4a`) and wrote Phase 12 in full before hitting a usage limit
with it uncommitted; this session verified that uncommitted work,
found it complete and correct, ran a full regression pass, and
committed it. Full detail: `docs/BATCH_4_IMPLEMENTATION.md` (overview),
`docs/REVENUE_INTELLIGENCE.md`, `docs/AGENCY_PLATFORM.md`,
`docs/WORDPRESS_CONNECTOR.md`, `docs/SHOPIFY_INTEGRATION.md`,
`docs/BILLING.md`, `docs/BUILD_STATUS.md`, `docs/HANDOFF.md`,
`docs/FEATURE_COMPLETENESS.md`.

Decisions worth recording here specifically, because they shape how any
future work should extend this code:

- **Billing never touches publishing.** `rankseo/billing/
  subscriptions.py` imports nothing from `rankseo.publish`, in either
  direction, and a passing test checks the import graph directly
  (`test_subscriptions_module_never_imports_publish_package`) rather
  than relying on convention. Activating a subscription is proven, by a
  second test that re-reads the database after a full webhook round
  trip, to never change a site's `PublishingPolicy.mode` — Monitor Only
  stays the default regardless of commercial state, the single
  guarantee this whole phase existed to prove.
- **Plans are data, never code.** `Plan.limits`/`Plan.features` are JSON
  columns seeded by `seed_default_plans()` (idempotent); there is no
  `if plan == "growth"` branch anywhere in the enforcement path. Usage
  enforcement (`rankseo/billing/usage.py`) always reads the workspace's
  live subscription, never a cached value, and treats a metric with no
  configured limit as unbounded by design, not a missing signal
  defaulting to zero.
- **Agency accounts add no parallel tenancy model.** `AgencyClientLink`
  is bookkeeping (which client workspaces an agency is linked to); it
  is never, by itself, an access grant. Every read in
  `rankseo/api/agency.py` re-derives the actually-visible client set by
  joining the link table against the requesting user's own real
  `Membership` row in each client workspace — proven directly by
  `test_different_agency_user_without_membership_sees_nothing`.
- **Shopify is a documented, narrow exception to Phase 5's pull model,
  not a weakening of it.** Every other connector (Next.js/Node,
  WordPress) works by the customer's own server polling a signed
  manifest; Shopify's platform does not allow that from inside a
  storefront theme, so `rankseo/integrations/shopify_publish.py` pushes
  through Shopify's own OAuth-granted Admin API token instead — and
  writes only the two documented SEO metafields, never product content
  or an arbitrary metafield. See `docs/SHOPIFY_INTEGRATION.md` for the
  full reasoning; this was a deliberate, scoped decision, not a silent
  departure from the strict-pull design the rest of the codebase keeps.
- **The WordPress connector mirrors `packages/connector-sdk` exactly**
  (same Ed25519-over-canonical-JSON scheme, same strictly-increasing-
  version replay protection, same poll-never-per-request model via
  WP-Cron) but has never been executed — no PHP interpreter existed in
  any session that wrote or reviewed it. Recorded honestly as
  reasoned-through-but-unverified, not tested, in
  `docs/WORDPRESS_CONNECTOR.md`.
- **752 backend tests pass** (700 inherited from Batch 3 + 52 new
  across `test_revenue_intelligence.py`, `test_agency_platform.py`,
  `test_shopify_integration.py`, `test_billing.py`,
  `test_admin_and_privacy.py`), alongside 16 connector-SDK tests and 22
  web-frontend tests, 0 Alembic migration drift across four new
  migrations (replayed from scratch as part of the full 11-migration
  chain), ruff clean, `tsc --noEmit` clean, `next build` clean for all
  23 routes. The 3 real-PostgreSQL concurrency tests from Batch 2.1
  were not re-run live this session (no code they cover changed).
- **Four things were validated only up to what this session's
  environment allowed, not claimed beyond that**: live Google OAuth
  (GSC and now GA4), a real Stripe/Shopify/WordPress credential or
  installation, and an actual (not just config-validated) Docker
  production stack boot with a real backup/restore rehearsal — the
  Docker daemon was not reachable and no PostgreSQL/PHP interpreter was
  available in this session's environment. `docker compose config`
  against a locally-generated, never-committed test `.env` did validate
  cleanly. See `docs/BUILD_STATUS.md`'s Batch 4 section for the exact
  breakdown of what was attempted and blocked versus never attempted.
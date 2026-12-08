# Handoff for the next coding agent

**If you are Codex (or any agent without access to this conversation),
start with `AGENTS.md` instead** — it's the condensed, command-oriented
version of everything below, written assuming zero prior context.

**Batch 4 (Phases 10-12: revenue intelligence, agency/CMS connectors,
billing) is now complete** — see `docs/BATCH_4_IMPLEMENTATION.md`. This
is the last batch CLAUDE.md specifies; there is no Batch 5 brief to pick
up.

**A tenth session, once Docker Desktop became available, closed the
two biggest remaining gaps for real**: the production stack was
actually built and run locally against real PostgreSQL (not just
config-validated), finding and fixing 5 real bugs no prior session
could have caught without a working Docker daemon (see
`docs/BUILD_STATUS.md`'s tenth session) — most importantly, **every
containerized deployment of this app before that session was silently
broken** (the web container's same-origin API proxy pointed at the
wrong host, and the api/worker containers couldn't import any
third-party package at all once running as their intended non-root
user). The WordPress connector was also genuinely runtime-tested for
the first time, against a real disposable WordPress+PHP+MySQL stack,
finding and fixing two real URL-matching bugs — see
`docs/WORDPRESS_CONNECTOR.md`.

**An eleventh session closed every one of those remaining runtime gaps
except live third-party credentials**: the real production Compose file
was built and run in isolation end to end (finding and permanently
fixing the internal web→api `TrustedHostMiddleware` host-header gap at
the code level, not just in docs), the full connector publish/rollback/
replay-protection cycle was run against a real demo page end to end, and
Yoast SEO and Rank Math were each installed fresh and tested
independently against a real WordPress instance — finding and fixing a
genuine Rank Math compatibility bug along the way (its own frontend head
pipeline never fires until its setup wizard is completed, so RankSEO's
old `defined('RANK_MATH_VERSION')`-based fallback-suppression logic
silently produced zero meta description tags; replaced with an
output-buffered fallback that checks what was *actually* rendered,
regardless of which SEO plugin is active or how far its setup has
progressed). See `docs/BUILD_STATUS.md`'s eleventh session for the full
detail, measured idle-vs-active resource figures, and PR #5's merge
status. **See this session's final chat report for the exact
branch/commit SHAs** rather than this file, to avoid staleness.

What remains, honestly: live Google OAuth (GSC and GA4), a real Stripe
test-mode account, and a real Shopify Partner/development store — none
of these have live credentials in any session's environment so far, and
none were tested. The WordPress plugin's PHP has still never run outside
this project's own temporary Docker test containers (no persistent PHP
environment exists in any session's environment).
`docs/FEATURE_COMPLETENESS.md` is the full register across every phase.

Read `docs/BUILD_STATUS.md` first — it has the verified test results and
the honest list of what's missing. This file is about *how the pieces fit
together*. Batch 3 (Phases 7-9: Technical SEO, Content/Internal Linking
Intelligence, Competitor/Geographic/AI Search Intelligence) is complete
— see `docs/BATCH_3_IMPLEMENTATION.md` for its own overview and the
"Batch 3 orientation" section below for what a later agent needs to know
before touching that code.

**Production readiness and Customer Zero handoff** (merge sequence,
Docker Compose + Caddy deployment, backups/restore/rollback, Google
OAuth setup walkthrough, Workspace-by-Emlen/Accom-by-Emlen onboarding,
the real-world experiment framework, and the full Phase 1-9 feature-
completeness register) is its own set of documents, not repeated here:
`docs/PRODUCTION_DEPLOYMENT.md`, `docs/GOOGLE_OAUTH_SETUP.md`,
`docs/CUSTOMER_ZERO.md`, `docs/FEATURE_COMPLETENESS.md`. None of PRs #1-3
has been merged or deployed as of this writing — see
`docs/PRODUCTION_DEPLOYMENT.md` §1 for the exact safe merge sequence
before that happens.

## Orientation: read these before touching anything

1. `apps/api/rankseo/models.py` — the whole data model is readable top to
   bottom in one file; `docs/data-dictionary.md` is the narrated version
   (Batch 1 scope; Phases 4-6's tables are documented inline in their own
   models.py sections and in their phase docs below).
2. `apps/api/rankseo/deps.py` — every tenancy and role rule goes through
   `resolve_site`/`resolve_workspace`, plus (new in Phase 5)
   `ConnectorPrincipal`/`_connector_credential_scope` for the
   bearer-token-authenticated connector routes, which deliberately resolve
   their site from the credential, never from a path parameter. If you add
   a new endpoint touching a site or workspace, use
   `SiteDep`/`SiteCsrfDep`/`SiteEditorDep` etc. — never load a resource by
   raw ID without going through these.
3. `apps/api/rankseo/jobs.py` + `tasks.py` — all background work and all
   outbound network access lives here. The queue is a DB-polled table, not
   Celery/Redis — a deliberate, documented Batch 1 decision
   (`docs/architecture.md`) that Phase 6 followed rather than overturned
   (`python -m rankseo.cli sweep-experiments`, driven by host cron, not an
   in-process beat scheduler).
4. `apps/api/rankseo/intelligence/scoring.py` (Phase 3) and
   `apps/api/rankseo/optimisation/scoring.py` (Phase 4) — two deliberately
   **separate** implementations of the same "drop missing components and
   renormalise, never score missing as zero" pattern. If you add a third
   scoring domain, keep following the pattern rather than trying to unify
   the two existing ones under time pressure — see Phase 4's own module
   docstring for why that unification was explicitly rejected.
5. `apps/web/src/lib/api.ts` + `types.ts` — the frontend's only point of
   contact with the API. Add new types here before building a new screen.
6. `apps/api/rankseo/publish/` (Phase 5) and `apps/api/rankseo/experiments/`
   (Phase 6) — both are small, single-purpose packages; read their own
   module docstrings first (`publish/__init__.py`, `experiments/__init__.py`)
   for the one-paragraph version of docs/CONNECTOR_SDK.md,
   docs/PUBLISHING_SECURITY.md, docs/EXPERIMENTATION_ENGINE.md and
   docs/LEARNING_ENGINE.md.

## What Batch 2 actually built (so you don't rebuild it)

- **Phase 4**: `rankseo/optimisation/` — profile/generator/validation/
  scoring/recommendations. The approval lifecycle's `TRANSITIONS` dict in
  `recommendations.py` is the single source of truth for every valid state
  change; it is mirrored (intentionally duplicated, not imported) on the
  frontend in `recommendation-drawer.tsx` so the UI can only ever offer a
  backend-valid action.
- **Phase 5**: `rankseo/publish/` — signing/manifests/policy/deployment/
  verification, plus `packages/connector-sdk` (a real, separately
  `npm install`-able TypeScript package with its own test suite, including
  two tests that verify fixtures *signed by the real Python backend* —
  genuine cross-language interop proof, not a self-consistency check).
  `evaluate_policy()` in `policy.py` is the single gate every publish path
  calls; don't add a second way to decide "can this publish."
- **Phase 6**: `rankseo/experiments/` — metrics/statistics/contamination/
  engine/actions/learning. `decide_action()` in `actions.py` is the single
  place a statistical decision becomes a next step; the churn guard
  (`CHURN_LIMIT` in `scheduling.py`) lives there too.

## Integration points closed since Batch 2 (now history)

- **The learning engine *is now* consulted by the generator (closed in
  Batch 2.1).** `rankseo/experiments/learning.py::strategy_ranking_adjustment`
  feeds `rankseo/optimisation/recommendations.py::rank_candidates_with_learning`,
  a bounded (±5/100), confidence-gated tie-breaker applied only after hard
  validation has already filtered the candidate pool — see
  `docs/LEARNING_ENGINE.md` and `test_learning_feedback_loop.py`. This item
  from the original Batch 2 handoff is done; no longer open.
- **Row-level locking on publish is now in place (closed in Batch 2.1).**
  `publish/deployment.py::lock_site_for_publishing` takes a real
  `SELECT ... FOR UPDATE` on PostgreSQL before every publish/rollback/
  freeze-toggle, with deterministic idempotency keys and real unique
  constraints backing atomic version allocation. Verified against a real
  `docker compose up -d db` with threaded concurrency tests
  (`test_concurrency_postgres.py`, all 3 scenarios passing). See
  `docs/CONCURRENCY_HARDENING.md`. The one residual limitation — the lock
  is site-wide, not page-wide, during a manifest rebuild — is a throughput
  trade-off, not a correctness gap, and is documented there.
- **WordPress/Shopify connector adapters.** The manifest protocol
  (plain HTTP + Ed25519, no framework assumption baked in) was designed to
  support them; only the Next.js/Node SSR example exists. If Batch 3 or a
  later batch needs a CMS connector, start from `packages/connector-sdk`'s
  existing `ConnectorClient` and write a new adapter around it — don't fork
  the SDK.
- **Phase 7-9 are now done (Batch 3).** See the "Batch 3 orientation"
  section below for what actually got built and the one real gotcha it
  surfaced.

## Batch 3 orientation (Phases 7-9, for whoever picks up Batch 4)

Read `docs/BATCH_3_IMPLEMENTATION.md` first — it has the cross-module
integration map (Phase 8 reads Phase 7, Phase 9 reads both) and the
reuse decisions (why `TechnicalIssue` is its own table but
`content_decay`/`competitive_gap` reuse `Opportunity`). The three
per-phase docs (`docs/TECHNICAL_SEO_ENGINE.md`,
`docs/CONTENT_INTELLIGENCE.md` + `docs/INTERNAL_LINKING_ENGINE.md`,
`docs/COMPETITOR_INTELLIGENCE.md` + `docs/GEOGRAPHIC_INTELLIGENCE.md` +
`docs/AI_SEARCH_INTELLIGENCE.md`) have the rest.

**The one gotcha worth knowing before writing a fourth all-pairs
comparison in this codebase**: `rankseo/content/linking.py` originally
called `topic_similarity(page_a, page_b)` inside an exhaustive loop over
every (weakly-linked destination, eligible page) pair — fine-looking
code, catastrophic at scale, because that function rebuilds both pages'
token sets from raw text (a regex tokeniser call) on every single
invocation. A 1,850-page benchmark run took 646.87 seconds because of
exactly this. The fix, `content/graph.py::build_token_index`/
`TokenIndex`, computes each page's tokens once and retrieves candidates
through a real inverted index — proven lossless for the normal path,
not approximate, by `test_linking_performance.py`'s direct brute-force
comparison. **Any future module that scores many pages/items against
each other must compute reusable features once per item and look up
candidates through an index, never call a "compare two things" function
inside a loop over all pairs without first checking whether that
function recomputes expensive state internally.** See
`docs/INTERNAL_LINKING_ENGINE.md`'s "Performance" section for the full
mechanism, the measured 70.9x speedup, and the one approximate fallback
path's measured (not assumed) precision/recall.

## Things that will bite you if you don't know them

- **pydantic-settings list fields read from the environment are
  comma-separated strings, not JSON** — see the `CsvList`/`NoDecode`
  pattern in `config.py`.
- **The job queue's `SELECT ... FOR UPDATE SKIP LOCKED` only locks on
  PostgreSQL** — on SQLite (dev/test) it falls back to a plain claim. Don't
  assume SQLite's behaviour under concurrent workers matches production.
- **A composite FK to `(id, workspace_id)` requires the parent table to
  declare its own `UniqueConstraint("id", "workspace_id")`** — SQLite
  enforces this strictly at migration time (a plain primary key on `id`
  alone is not enough once a second table references the pair). This bit
  Phase 5's `MetadataVersion` once in this session; every table any later
  phase composite-FKs into must declare this constraint itself.
- **A `datetime` column compared against a plain `date` object needs an
  explicit UTC-aware conversion first** (`datetime.combine(d, time.min,
  tzinfo=timezone.utc)`) — this exact bug class was hit and fixed twice
  across Phases 4 and 6 (`optimisation/profile.py`,
  `experiments/contamination.py`). If you're comparing anything against
  `MetadataVersion.deployed_at` or another `UTCDateTime` column, check this
  first.
- **The state machine must support a path from every "live" status back to
  `rollback`, not only from `measuring`.** Phase 6 needed `published ->
  rollback` directly (an immediate manual/policy rollback, with no Phase
  6 experiment ever having run) in addition to `measuring -> rollback` —
  caught by Phase 5's own test suite, fixed in
  `recommendations.py::TRANSITIONS`. If a later batch adds a new terminal
  state reachable from multiple "live" statuses, check every status that
  should be able to reach it, not just the one your current feature
  happens to exercise.
- **`BulkFilter`/`resolve_bulk_targets()` returns nothing if no selection
  mode is set** — `min_score=0` (not `None`) is required to mean "every
  accepted opportunity," since `bulk_filter.min_score is not None` is the
  actual activation check. Caught while writing the Batch 2 scale
  benchmark (`scripts/benchmark_batch2.py`).
- **The demo fixtures (`fixtures/demo.py`) run the real extractor and the
  real ingestion functions** — they are not hand-written rows. If you
  change `extract_page` or the ingestion functions, re-run `seed-demo` and
  check the opportunity output still excludes London before assuming your
  change is safe.
- **The web app's charts are hand-written SVG, not a library** — follow the
  existing pattern in `components/charts.tsx` rather than reaching for a
  charting dependency.
- **`enqueue()` only deduplicates a job if you pass an `idempotency_key` —
  it is silent, not an error, if you forget.** Two Batch 2 call sites
  (`POST /optimisation/bulk`, `sweep-experiments`) shipped with no key at
  all, so a double-click or an overlapping cron run could queue a
  duplicate job, and the `except DuplicateJobError` handler already
  sitting right next to the call was dead code the whole time. Fixed in
  Batch 2.1 (`docs/JOB_SCHEDULING.md`) — but if you add a new job-enqueueing
  call site, grep the existing ones (`crawl:`, `gsc_sync:`, `verify:`,
  `opportunity_run:`, `import:`, `metadata_generation:`,
  `experiment_sweep:`) for the pattern and use it; don't assume `enqueue()`
  protects you by default.
- **A per-render lookup in a connector/SDK-style client must be O(1), and
  nothing checks that for you.** `packages/connector-sdk`'s
  `ConnectorClient.lookup()` did a linear `Array.find()` over every
  manifest entry — invisible in the 16-test unit suite (small fixtures),
  but a real, size-dependent cost on every single page render once a site
  has thousands of pages. Caught only by writing an actual rendering-
  overhead benchmark (`packages/connector-sdk/scripts/render-overhead-benchmark.mjs`),
  fixed with a `Map` index rebuilt only when the cache changes
  (900x faster: 12.16us -> 13.4ns/call). If you add a second lookup-style
  method to the SDK, benchmark it the same way before assuming it's cheap.

## Gaps to close before/during Batch 4, in priority order

See `docs/BUILD_STATUS.md` for the full status table. In order of impact:

1. **Live Google OAuth has never been exercised** (carried over from
   Batch 1 — still true, reviewed again in Batch 2.1 and Batch 3 with no
   code change needed; see `docs/GSC_OAUTH_REVIEW.md`). If Batch 4 needs
   a live recrawl signal rather than the CSV/fixture path, this needs
   doing first.
2. ~~The learning-engine-to-generator wiring~~ — **done in Batch 2.1.**
3. ~~The publish-time row lock~~ — **done in Batch 2.1.**
4. **CI** — fixed in Batch 2.1 (it was never installing `pytest`); now
   runs the full 700-test backend suite (as of Batch 3) plus the SDK and
   web suites, confirmed green via `gh run watch` on every open PR
   through Batch 3. Keep it that way as Batch 4 adds more tests.
5. ~~Phases 7-9 (Technical SEO, Content/Internal Linking, Competitor/
   Geo/AI Search Intelligence)~~ — **done in Batch 3.** See the "Batch 3
   orientation" section above.
6. **A typed, fingerprint-checked, rollback-capable content-block
   publisher** does not exist yet. This is the one concrete thing Batch 3
   identified as *required* (not merely nice-to-have) before internal
   link recommendations, content refresh briefs, or any other
   body-content change could ever move past suggestion-only — see
   `docs/INTERNAL_LINKING_ENGINE.md`'s "not implemented" note. Natural
   next step if Batch 4 wants to close this gap: extend Phase 5's
   manifest protocol with a second, narrowly-scoped manifest entry type
   for a single named content block (not arbitrary HTML), with the same
   fingerprint-check-before-apply discipline the SDK already uses for
   manifest versions.

## A note on scope discipline

The build contract is explicit that Batch 1 never touches a customer
website, and Batch 2's Phase 5 only ever does so through a connector the
customer installs, pulling a signed manifest it independently verifies —
RankSEO itself never sends a request that writes to a customer's server.
Every new package in Batch 2 kept this boundary auditable at a glance:
`rankseo/crawl/` and `rankseo/gsc/` still only read; `rankseo/publish/` is
the one place a "this could change what a real site serves" decision gets
made, and it is small, reviewed, and heavily tested (33 dedicated tests) for
exactly that reason. If Batch 3 adds a new capability that writes anywhere
external (a CMS connector, a competitor-data fetch, anything), give it the
same treatment: its own clearly-named package, its own policy gate if it
can take an action with real-world effect, and a security-review doc
alongside it — don't blend a new write path into an existing read-only
module.

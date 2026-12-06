# Handoff for the next coding agent

Read `docs/BUILD_STATUS.md` first — it has the verified test results and the
honest list of what's missing. This file is about *how the pieces fit
together*, for whoever picks up Batch 2 (Phases 4-6) or finishes the Batch 1
gaps.

## Orientation: five files to read before touching anything

1. `apps/api/rankseo/models.py` — the whole data model is readable top to
   bottom in one file; `docs/data-dictionary.md` is the narrated version.
2. `apps/api/rankseo/deps.py` — every tenancy and role rule goes through
   `resolve_site`/`resolve_workspace`. If you add a new endpoint touching a
   site or workspace, use `SiteDep`/`SiteCsrfDep`/`SiteEditorDep` etc. — never
   load a resource by raw ID without going through these.
3. `apps/api/rankseo/jobs.py` + `tasks.py` — all background work and all
   outbound network access lives here. If Batch 2 needs new network calls
   (metadata deployment verification, for instance), add a new job kind, not
   a synchronous API call.
4. `apps/api/rankseo/intelligence/scoring.py` — read the module docstring and
   `docs/scoring.md` together. The "missing signal ≠ zero" and "exclusion
   overrides the score" rules are load-bearing; Phase 4's metadata quality
   score should follow the same shape (`ComponentScore`, `compute_score`-style
   combination) for consistency.
5. `apps/web/src/lib/api.ts` + `types.ts` — the frontend's only point of
   contact with the API. Add new types here before building a new screen.

## Where Batch 2 (Phases 4-6) plugs in

The Phase 4-6 brief was received during this session but **not started** —
see `docs/BUILD_STATUS.md`. The integration points it will need:

- **`Opportunity.status = "accepted"`** is the hand-off signal from Phase 3.
  An accepted opportunity currently just sits there; Phase 4's metadata
  candidate generation should read accepted opportunities (and their
  `cluster_id`/`page_id`) as its primary input queue.
- **`BusinessProfile`** (served/excluded services and locations, brand terms,
  `brand_constraints` free-text field) is the source of truth for what
  generated metadata is and isn't allowed to claim. Any Phase 4 validation
  rule rejecting "unsupported locations" or "unsupported services" should
  reuse `intelligence/relevance.py::check_exclusions`, not reimplement it.
- **`Page`** holds the current title/meta description/H1 that a metadata
  candidate would propose to replace, plus `inferred_indexable` and
  `crawl_eligible`, which a publishing connector (Phase 5) must check before
  ever proposing to touch a page.
- **The job queue (`jobs.py`)** is already the right shape for "bulk
  candidate generation" (Phase 4.5) and "deployment verification" (Phase
  5.7) — both are background jobs with progress reporting and cancellation,
  exactly like `site_crawl` and `opportunity_run` already are.
- **`safe_fetch` / `netguard.py`** is explicitly reusable for Phase 5.7's
  "verify the intended URL serves the expected server-rendered metadata" —
  the brief says as much, and the function was written generically (any
  caller, any URL) rather than crawler-specific.
- **Audit scrubbing (`audit.py::_scrub`)** already redacts anything
  credential-shaped recursively; Phase 5's signing keys and connector
  credentials should go through the same helper before any audit write.

## Things that will bite you if you don't know them

- **pydantic-settings list fields read from the environment are
  comma-separated strings, not JSON** — see the `CsvList`/`NoDecode` pattern
  in `config.py`. If you add a new list-typed setting, use the same
  annotation or it will crash at import time with a `JSONDecodeError` that
  looks nothing like the real cause. This bit me once already in this
  session; it's now covered by two tests.
- **The job queue's `SELECT ... FOR UPDATE SKIP LOCKED` only locks on
  PostgreSQL** — on SQLite (dev/test) it falls back to a plain claim. Don't
  assume SQLite's behaviour under concurrent workers matches production;
  test concurrency-sensitive job logic against PostgreSQL.
- **`search_page_query_daily.query_hash`/`page_url_hash` are stable
  non-keyed hashes** (`security.py::stable_hash`), not secrets — they exist
  purely to keep unique-index keys short for long URLs/queries. Don't
  confuse them with the keyed `hash_token`/`hash_ip` used for actual
  security purposes.
- **The demo fixtures (`fixtures/demo.py`) run the real extractor and the
  real ingestion functions** — they are not hand-written rows. If you change
  `extract_page` or the ingestion functions, re-run `seed-demo` and check the
  opportunity output still excludes London before assuming your change is
  safe; `test_opportunities.py` will also catch it.
- **The web app's charts are hand-written SVG, not a library** — if you need
  a new chart type, follow the existing pattern in `components/charts.tsx`
  (an accessible `<table class="sr-only">` alongside every visual chart, a
  caption naming the data source) rather than reaching for a charting
  dependency.

## Gaps to close before Batch 2, in priority order

See `docs/BUILD_STATUS.md` "Next steps" for the full list. The two that most
affect Batch 2 specifically:

1. **Live Google OAuth has never been exercised.** If Phase 6's experiment
   evaluation needs real Search Console data to validate against, this needs
   doing first — the CSV path alone won't give you a live recrawl signal.
2. **No CI yet.** Adding Phase 4-6 without a CI gate means 491 tests become
   491 tests someone has to remember to run by hand. Set up the workflow
   (`.github/workflows/ci.yml`, now present) to actually run before merging
   anything further.

## A note on scope discipline

The build contract is explicit that Batch 1 never touches a customer
website. Every piece of Phase 1-3 code was written with that boundary in
mind — `safe_fetch` reads, never writes; there is no code path anywhere in
this codebase that sends a request with a body intended to change the state
of an external site. When building Phase 5 (the publishing connector), keep
that boundary visible: it should be possible to point at any function in
`rankseo/crawl/` or `rankseo/gsc/` today and confirm "this reads" at a
glance. Don't blur that by adding a write capability into an existing
read-only module — give Phase 5 its own clearly-named package
(`rankseo/publish/`, say) so the boundary stays auditable.

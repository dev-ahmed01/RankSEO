# Handoff for the next coding agent

Read `docs/BUILD_STATUS.md` first — it has the verified test results and
the honest list of what's missing. This file is about *how the pieces fit
together*, for whoever picks up Batch 3 (Phases 7-9) or finishes a Batch
1/2 gap first.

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

## Integration points still open for Batch 3

- **The learning engine is not yet consulted by the generator.**
  `rankseo/experiments/learning.py::get_preference()` is built, tested, and
  returns a neutral default when there's no history — but nothing calls it
  from `rankseo/optimisation/generator.py`'s `_STRATEGY_PRIORITY` ordering
  yet. This was a deliberate scope cut under Batch 2's time budget (see
  `docs/LEARNING_ENGINE.md`'s "why not" section), not an oversight, and is
  the most natural first thing to pick up in Batch 3 before starting the
  larger new phases.
- **No row-level lock on publish.** `docs/PUBLISHING_SECURITY.md`'s "known
  limitation" — a `SELECT ... FOR UPDATE`-style lock inside
  `publish_recommendation` would close a theoretical sub-second
  concurrent-publish race on the same page. Not exploited by anything in
  this codebase today, but worth doing before Batch 3 adds more automated
  publish paths.
- **WordPress/Shopify connector adapters.** The manifest protocol
  (plain HTTP + Ed25519, no framework assumption baked in) was designed to
  support them; only the Next.js/Node SSR example exists. If Batch 3 or a
  later batch needs a CMS connector, start from `packages/connector-sdk`'s
  existing `ConnectorClient` and write a new adapter around it — don't fork
  the SDK.
- **Phase 7-9 (technical SEO fixes, content/internal links, competitor/
  geo/AI search intelligence)** haven't started. The crawler's existing
  issue detection (`Page.crawl issues`, Phase 2) is the natural data source
  for "technical SEO fixes"; `QueryCluster`/`ClusterMember` (Phase 3) and
  the page-category classifier (`optimisation/profile.py::
  classify_page_category`, Phase 4) are the natural starting points for
  "content/internal links." Competitor/geo/AI-search intelligence has no
  existing scaffolding yet — expect to design its data model from scratch,
  following the same tenant-scoped, provenance-tracked pattern every
  existing table uses.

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

## Gaps to close before/during Batch 3, in priority order

See `docs/BUILD_STATUS.md` for the full status table. In order of impact:

1. **Live Google OAuth has never been exercised** (carried over from
   Batch 1 — still true). If anything in Batch 3 needs a live recrawl
   signal rather than the CSV/fixture path, this needs doing first.
2. **The learning-engine-to-generator wiring** described above.
3. **The publish-time row lock** described above.
4. **CI** (`.github/workflows/ci.yml` exists from Batch 1) — confirm it
   actually runs the full 619-test backend suite plus the SDK and web
   suites before Batch 3 adds more tests on top of it.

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

# Architecture

## Overview

RankSEO is a modular monolith: one FastAPI process serves the API, one worker
process (same codebase, `python -m rankseo.worker`) drains a database-backed
job queue, and one Next.js process serves the UI. All outbound network access
(crawling, Google API calls) happens inside a job handler, never during a
customer-facing page or API request.

```
┌─────────────┐      same-origin rewrite       ┌──────────────┐
│  Next.js UI │ ───────────────────────────────▶│  FastAPI API  │
│  (apps/web) │◀─────────────────────────────── │  (apps/api)   │
└─────────────┘        /api/v1/* proxy          └──────┬───────┘
                                                        │ SQLAlchemy
                                                        ▼
                                                ┌──────────────┐
                                                │  PostgreSQL   │
                                                │  (or SQLite   │
                                                │   for dev)    │
                                                └──────┬───────┘
                                                        │ claims jobs
                                                        ▼
                                                ┌──────────────┐
                                                │ rankseo.worker│
                                                │ (same image)  │
                                                └──────┬───────┘
                                                        │ safe_fetch (SSRF-guarded)
                                                        ▼
                                           customer websites / Google APIs
```

## Monorepo layout

```
apps/
  api/                 FastAPI + SQLAlchemy + Alembic + the job worker
    rankseo/
      api/             HTTP routers (one file per resource area)
      crawl/           URL handling, SSRF-safe fetch, robots, sitemap, extraction
      gsc/             Google OAuth, Search Analytics client, ingestion, CSV import
      intelligence/    Normalisation, clustering, intent, relevance, scoring
      optimisation/    Phase 4: page profile, candidate generation, validation, scoring, approval lifecycle
      publish/         Phase 5: Ed25519 signing, manifests, deployment policy, publish/rollback, verification
      experiments/     Phase 6: metrics, statistics, contamination, evaluation engine, actions, learning
      services/        Verification, analytics aggregation
      fixtures/        The two labelled demo businesses
      config.py, db.py, models.py, security.py, deps.py, jobs.py, tasks.py
    alembic/           One linear migration history
    tests/             17 modules, 619 tests
    scripts/           benchmark.py, benchmark_batch2.py (scalability smoke tests)
  web/                 Next.js 16 / React 19 / Tailwind 4
    src/app/           One route per screen
    src/components/    Shell, charts, provenance banner, shared UI primitives
    src/lib/           Typed API client, shared types, formatting helpers
packages/
  connector-sdk/       @rankseo/connector-sdk: the Phase 5 TypeScript connector SDK, its own test suite, and an example Next.js integration
docs/                  This file and its siblings
```

## Why a modular monolith, not microservices

The build contract explicitly asks for a VPS-deployable, lightweight system
with no microservice sprawl. A single FastAPI app with clearly separated
Python packages (`crawl/`, `gsc/`, `intelligence/`) gives the same internal
boundaries a service split would, without the operational cost of multiple
deployables, service discovery, or distributed tracing for a system this size.
The intelligence engine in particular is pure, dependency-injected Python
(`intelligence/scoring.py` takes plain values in, returns plain values out) —
it could be extracted into its own service later without a rewrite, if growth
ever justified it.

## Deviation from the suggested baseline: no Celery/Redis

The build contract's proposed baseline lists Redis + Celery for the worker.
This implementation uses a **PostgreSQL/SQLite-backed job queue**
(`rankseo/jobs.py`) instead:

- `JobRun` rows are claimed with `SELECT ... FOR UPDATE SKIP LOCKED` on
  PostgreSQL (a plain claim-and-commit on SQLite, which has no row locking).
- Idempotency keys prevent duplicate concurrent work for the same logical job
  (e.g. only one crawl of a given site can be queued at a time).
- Failures retry with exponential backoff plus jitter, up to a configurable
  attempt cap.
- A stale `running` job (crashed worker) is reclaimed after a heartbeat
  timeout.
- Cancellation is cooperative: a handler calls `context.raise_if_cancelled()`
  between units of work, which re-reads the job's `cancel_requested_at` from
  the database.

This removes an entire piece of infrastructure (Redis) from a small-VPS
deployment, at the cost of not scaling to very high job throughput — which
this product does not need in Batch 1. If job volume ever becomes a genuine
bottleneck, swapping in Celery means replacing `jobs.py`'s claim/execute loop;
the job handlers themselves (`tasks.py`) are already plain functions taking a
context object and are migration-friendly.

## Request flow: a crawl

1. `POST /sites/{id}/crawls` (API process) validates the caller's role and the
   site's verification status, creates a `CrawlRun` row and a `JobRun` row
   with an idempotency key of `crawl:{site_id}` (so a second click queues
   nothing new), and returns immediately with the job id.
2. The UI polls `GET /jobs/{id}` (or the caller does) until the job reaches a
   terminal state.
3. The worker process claims the job, calls `tasks.site_crawl`, which calls
   `crawl.crawler.run_crawl` — this is where every `safe_fetch` call happens.
4. Pages, snapshots and links are persisted in batches of 50
   (`PERSIST_BATCH`), not one row per HTTP commit.
5. On completion, pages are linked to existing search data by URL
   (`link_pages_to_search_rows`), an audit event is written, and the job
   result is stored on the `JobRun` row for the caller to read.

No step in this flow touches the network from the API process — only the
worker does, and only inside a job.

## Request flow: opportunity detection

`intelligence/opportunities.py::run_opportunity_detection` is a pure
read-compute-write pipeline against the database: load two complete
equal-length windows of page+query search rows → build the site's own CTR
baselines → cluster the queries deterministically → for each cluster, check
hard exclusions, score relevance/intent/demand/opportunity/trend → write
opportunities keyed by a stable dedupe key so re-runs update rather than
duplicate. It makes **zero** outbound network calls and can be run as often as
the business profile or data changes without talking to any external service.

## API conventions

- All routes under `/api/v1`. OpenAPI docs at `/api/docs` (disabled in
  production).
- One error envelope everywhere: `{"error": {"code", "message", "field?",
  "hint?"}, "request_id"}`. A validation error, a permission failure and an
  unhandled exception all produce this same shape (`app.py` exception
  handlers), so the frontend has exactly one error-rendering path
  (`components/ui/states.tsx::ErrorState`).
- Pagination is offset/limit with a consistent envelope
  (`{"items", "meta": {"total", "limit", "offset", "has_more", "sort",
  "order"}}`); sort fields are validated against an explicit allow-list per
  endpoint, so an unrecognised `?sort=` is a 422, not a silently-ignored
  parameter or — worse — a raw column name reaching the ORM.
- Every analytics response carries a `provenance` block
  (`source, is_demo_data, grain, period_start/end, final_through, rows,
  caveats`) that the UI renders directly (`components/provenance.tsx`) rather
  than re-deriving on the client — the backend is the single source of truth
  for what a number means and what its limitations are.

## Frontend conventions

- Server state via SWR, keyed by the exact API path including query string;
  no separate client-side cache layer duplicating backend logic.
- One typed API client (`lib/api.ts`) wrapping `fetch`, reading the CSRF
  token from the readable cookie, throwing a typed `ApiError` that every
  error-rendering component understands.
- Design tokens in `globals.css` as CSS custom properties, redefined for dark
  mode; Tailwind utilities read from those tokens rather than hard-coded
  colours, so there is exactly one place to adjust the palette.
- Charts are hand-written inline SVG (`components/charts.tsx`), not a charting
  library — deliberately, to keep the one-accent-colour, no-gradient design
  language exact, and because every chart needed a specific labelled
  "incomplete day" treatment that a general-purpose library doesn't have a
  first-class concept for.

## Data model summary

See `docs/data-dictionary.md` for the full table-by-table reference. The
short version: every tenant-owned table carries `workspace_id`; every table
that belongs to a specific site carries `site_id` **and** has a composite
foreign key `(site_id, workspace_id) → sites(id, workspace_id)`, which makes
cross-tenant re-parenting a constraint violation, not just an application bug
waiting to happen.

## What was explicitly out of scope for Batch 1, and how Batch 2 picked it up

Batch 1 made no customer website changes, no publishing, and ran no
experiments; `opportunities.status = "accepted"` only recorded intent.
Batch 2 (Phases 4-6) built directly on that: an accepted opportunity now
flows into Phase 4's candidate generation, an approved Phase 4
recommendation flows into Phase 5's signed-manifest publishing, and a
published Phase 5 change flows into Phase 6's experiment measurement and
learning. The pull-model, no-direct-write boundary Batch 1 established
(`crawl/` and `gsc/` only ever read) is preserved: Phase 5's `publish/`
package is the one place a decision with real-world effect gets made, and
it still never sends a request that writes to a customer's server — the
customer's own connector pulls a signed manifest instead. See
`docs/BATCH_2_IMPLEMENTATION.md` for the full picture and `docs/HANDOFF.md`
for what Batch 3 (Phases 7-9) should build on top of this.

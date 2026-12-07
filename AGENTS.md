# AGENTS.md — operational reference for a coding agent (Codex or otherwise)

Read this first for how to actually work in this repo; read `CLAUDE.md`
for the full product build contract and its phase-by-phase completion
records (what was built, why, and the decisions worth knowing before
touching that code); read `docs/HANDOFF.md` for the narrative "what you
need to know before you break something" brief, especially its
"Batch 3 orientation" and "Things that will bite you" sections.

## What this is

RankSEO: a multi-tenant, evidence-driven SEO SaaS. Monorepo:
`apps/api` (FastAPI/SQLAlchemy/Alembic/PostgreSQL), `apps/web`
(Next.js/TypeScript), `packages/connector-sdk` (a real, independently
published npm package customer sites install). Phases 1-9 are complete
(three stacked, unmerged PRs — see `docs/PRODUCTION_DEPLOYMENT.md` §1
for the exact merge sequence). Nothing in this repo has been merged to
`main`, deployed, or published to a real customer website.

## Architecture, in one paragraph

A modular monolith, deliberately **not** microservices: one FastAPI
process (`api`), one long-lived worker process running the *same image*
with a different command (`worker`, polls a Postgres-backed job queue —
no Redis/Celery, a documented deviation from an earlier suggested
baseline, see `docs/architecture.md`), one Next.js server (`web`, same-
origin reverse-proxies `/api/v1/*` to the API via `next.config.ts`'s
`rewrites()` — the browser never calls the API cross-origin). PostgreSQL
is required in production; SQLite is development/test-only and the app
refuses to start on it when `RANKSEO_ENV=production`. Cron (host
crontab or a systemd timer), not an in-process scheduler, drives
recurring jobs — see `docs/JOB_SCHEDULING.md`.

Nine phases, each in its own `rankseo/<domain>/` package:
`auth`/`workspaces` (Phase 1 tenancy), `crawl` (Phase 2), `intelligence`
(Phase 3 clustering/relevance/opportunities), `optimisation` (Phase 4
metadata generation/scoring), `publish` (Phase 5 manifest signing/
deployment), `experiments` (Phase 6 statistics/learning), `technical`
(Phase 7 audit rules/scoring), `content` (Phase 8 gaps/decay/linking),
`competitive` + `geo` + `aeo` (Phase 9). Every table is tenant-scoped
(`workspace_id` on every row; composite `(site_id, workspace_id)`
foreign keys to `sites` wherever a table hangs off a site) and every
query goes through `deps.py`'s `resolve_site`/`resolve_workspace`
server-side checks — there is no code path that trusts a client-supplied
tenant ID without re-verifying membership.

## Development commands

```bash
# Backend — from apps/api, with a venv already created and requirements.lock installed
export RANKSEO_ENV=test RANKSEO_DATABASE_URL="sqlite+pysqlite:///./rankseo_dev.db" RANKSEO_SECRET_KEY="<32+ random chars>"
.venv/Scripts/python -m rankseo.cli init-db                 # run migrations
.venv/Scripts/python -m pytest -q --ignore=tests/test_concurrency_postgres.py
.venv/Scripts/python -m ruff check rankseo tests scripts     # the exact CI invocation — lint the whole tree, not just changed files
.venv/Scripts/python -m uvicorn rankseo.app:app --reload     # dev server
.venv/Scripts/python -m rankseo.worker                       # job worker — required for crawls/syncs/audits to ever run

# The 3 PostgreSQL concurrency tests (test_concurrency_postgres.py) are
# skipped without a real Postgres - run them against docker compose up -d db
# (see docs/CONCURRENCY_HARDENING.md) before claiming a publish/rollback/
# freeze change is safe.

# Frontend — from apps/web
npm run dev          # dev server, proxies to RANKSEO_API_ORIGIN (default http://127.0.0.1:8000)
npx tsc --noEmit
npx vitest run
npx next build        # production build check — always run this, not just tsc/vitest, before calling a frontend change done

# Connector SDK — from packages/connector-sdk
npx tsc --noEmit
npx vitest run
npm run build
```

## Migration procedure

Alembic, one linear chain, no branches. After changing `rankseo/models.py`:

```bash
cd apps/api
export RANKSEO_DATABASE_URL="sqlite+pysqlite:///./migration_check.db"
.venv/Scripts/python -m alembic upgrade head
.venv/Scripts/python -m alembic revision --autogenerate -m "describe the change"
```

**Always inspect the generated migration file before committing it** —
autogenerate is a good first draft, not a guarantee. Then verify zero
further drift (CI enforces this exactly):

```bash
.venv/Scripts/python -m alembic upgrade head
.venv/Scripts/python -m alembic revision --autogenerate -m "drift check"
# the new file must contain zero op.* calls (an empty migration) - delete it either way
```

**The recurring gotcha** (hit twice across different batches, both
caught by SQLite's own constraint enforcement, not by review): a table
that a later table composite-FKs into via `(id, workspace_id)` must
declare its own `UniqueConstraint("id", "workspace_id")` — a plain
primary key on `id` alone is not enough. If you add a new table that any
other table will reference, add this constraint up front.

## Security constraints (non-negotiable, not style preferences)

- **Every outbound fetch to a customer- or competitor-controlled URL**
  goes through `rankseo/crawl/netguard.py::safe_fetch` — DNS-rebinding-
  safe (resolve once, validate every address, pin the socket), blocks
  private/loopback/link-local/metadata-endpoint addresses, bounds
  response size/redirects/time. There is no second, "just this once"
  fetch path anywhere in this codebase, including Phase 9's competitor
  monitoring — it reuses this exact function. If you ever write a new
  module that fetches an external URL, it goes through `safe_fetch`, not
  a bare `httpx.get`.
- **Refresh tokens are encrypted at rest** (`RANKSEO_TOKEN_ENCRYPTION_KEY`,
  Fernet), never logged, never stored plaintext.
- **CSRF protection on every state-changing request**, same-origin
  cookies, session expiry/revocation, login rate limiting — all Phase 1,
  all still load-bearing; don't bypass in a new endpoint.
- **Hard business exclusions are applied before any score is computed**,
  never as a post-hoc filter on a positive score. `excluded_locations`/
  `excluded_services` on `BusinessProfile` must override every
  relevance/opportunity/content-gap/competitive-gap/geographic
  computation — this is tested directly (the London-exclusion fixture)
  in every phase that touches relevance, and any new relevance-adjacent
  feature should get the same test.
- **No automatic write to a customer's website, ever.** Phase 5's
  publishing is a strict pull model — RankSEO signs a manifest; the
  customer's own installed connector fetches, verifies, and applies it
  on its own schedule. No code path in `rankseo/publish/` sends a
  request that writes to a customer's server.
- **`RANKSEO_ENV=production` fails closed** on insecure defaults
  (`rankseo.cli check-config` reports every failing check at once) —
  don't weaken this to make a deployment "just work."

## Design conventions

- **Reuse existing entities before adding a new table.** `Opportunity`'s
  free-form `type` field already carries Phase 8's `content_decay` and
  Phase 9's `competitive_gap` — new tables exist only where the shape is
  genuinely different (e.g. `TechnicalIssue`'s richer 11-state
  lifecycle, which `Opportunity`'s simpler status enum can't express
  without weakening it for every other consumer).
- **Renormalise, don't zero, when a signal is missing.** Every scoring
  module in this codebase (Phase 3/4/7/9) drops an unevaluable
  component and renormalises the remaining weights rather than scoring
  it as zero — missing data must never masquerade as a confirmed bad
  signal.
- **"Insufficient evidence" is a first-class, honest outcome**, not an
  error state to engineer away — the experimentation engine, content
  decay classifier, and geo/AEO readiness index all return it explicitly
  rather than fabricating a confident answer from thin data.
- **Compute expensive per-item state once, never inside an all-pairs
  loop.** `content/linking.py`'s `TokenIndex` exists because the
  original implementation called a token-rebuilding comparison function
  inside an O(n²) scan and took 646.87 seconds at 1,850 pages — fixed to
  9.12s with an inverted index. Before writing a "compare every X against
  every Y" loop, check whether X's own features can be precomputed once.
- **No paid AI/embeddings/vector DB anywhere.** Every "similarity" or
  "relevance" computation in this codebase is deterministic lexical
  processing (`intelligence/normalise.py`'s tokeniser/Jaccard/
  containment) — this is a hard product constraint, not a cost-saving
  shortcut to remove later.
- **Never fabricate a measurement.** If a benchmark, a test, or a live
  integration hasn't actually been run, say so explicitly rather than
  estimate or imply it. This project's own documentation style
  (`docs/PERFORMANCE_BENCHMARKS.md`, `docs/BUILD_STATUS.md`) models this
  throughout — follow it.

## Implementation status (summary — `docs/FEATURE_COMPLETENESS.md` has the full register)

Phases 1-9 done and tested (700 backend + 3 PostgreSQL concurrency + 16
SDK + 22 web tests). Live Google OAuth untested against real
credentials (contract-tested only). No automatic content-block
publishing exists yet (internal linking, content refresh briefs are
suggestion-only). Batch 4 (Phases 10-12: revenue attribution, agency/
CMS connectors, billing) is specified in `docs/BATCH_4_ROADMAP.md` but
not implemented — do not start it without being asked to.

## Where to look for anything else

| Need | Read |
|---|---|
| Full build contract + all completion records | `CLAUDE.md` |
| Narrative handoff, gotchas, what bites you | `docs/HANDOFF.md` |
| Data model | `docs/data-dictionary.md`, or just `rankseo/models.py` — it's readable top to bottom |
| Scoring formulas, exact weights | `docs/scoring.md` |
| Security model in full | `docs/security.md` |
| Per-phase deep dives | `docs/TECHNICAL_SEO_ENGINE.md`, `docs/CONTENT_INTELLIGENCE.md`, `docs/INTERNAL_LINKING_ENGINE.md`, `docs/COMPETITOR_INTELLIGENCE.md`, `docs/GEOGRAPHIC_INTELLIGENCE.md`, `docs/AI_SEARCH_INTELLIGENCE.md`, and the earlier Batch 1/2 equivalents |
| Deploying for real | `docs/PRODUCTION_DEPLOYMENT.md` |
| Onboarding a real customer | `docs/CUSTOMER_ZERO.md` |
| Google OAuth setup | `docs/GOOGLE_OAUTH_SETUP.md` |
| Exact test results, CI status, what's actually verified | `docs/BUILD_STATUS.md` |
| Batch 4 spec (not implemented) | `docs/BATCH_4_ROADMAP.md` |

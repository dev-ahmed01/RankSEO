# RankSEO — build status

Last updated: 2026-12-06 (second session). Branch: `feat/batch-1-phases-1-3`.

This file is the resume point for the next coding agent. It records what is
**actually built and verified**, what is partial, and what has not been started.
Nothing below is claimed as working unless it was executed and its output
observed in this session.

---

## Executive summary

| Batch | Phase | Status |
|---|---|---|
| 1 | Phase 1 — Platform foundation | **Done** (backend + UI), see gaps below |
| 1 | Phase 2 — Crawling & search data | **Done** (backend + UI), live OAuth untested |
| 1 | Phase 3 — Keyword & opportunity intelligence | **Done** (backend + UI) |
| 2 | Phase 4 — Adaptive metadata engine | **Not started** |
| 2 | Phase 5 — Publishing connector | **Not started** |
| 2 | Phase 6 — Experimentation & learning | **Not started** |

A Batch 2 brief (Phases 4–6) was received mid-session. It was **not** started:
its own Step 0 requires a working, committed Batch 1, which is what this branch
delivers. See "Batch 2 handoff" at the end.

---

## Verified test results

Run on 2026-12-06, Windows 11, Python 3.15.2, Node 26.13.0. The CI workflow
added this session pins Python 3.12 and Node 20 instead (broader
compatibility for a VPS); those exact versions have not yet been exercised
locally — first CI run on the pushed branch is the actual verification of
that combination.

```
apps/api $ python -m pytest -q
491 passed

apps/api $ python -m ruff check rankseo tests
All checks passed!

apps/api $ python -m alembic revision --autogenerate -m "drift check"
(no changes detected — the migration matches the models exactly)

apps/web $ npx tsc --noEmit
(clean)

apps/web $ npx next build
✓ Compiled successfully — 11 routes prerendered
```

### What the 491 tests cover

| File | Tests | What it pins down |
|---|---|---|
| `test_netguard.py` | 56 (with primitives) | SSRF: private/loopback/link-local/CGNAT/IPv4-mapped-IPv6/metadata blocking, DNS rebinding, socket pinning to the validated IP with the real Host/SNI, redirect re-validation, bounded body |
| `test_security_primitives.py` | — | Argon2id salting, password policy, keyed token hashing, Fernet round-trip, PKCE S256 |
| `test_urls_and_parsers.py` | 51 | URL normalisation (tracking params dropped, significant params kept), robots.txt longest-match + fail-closed on 5xx, sitemap XXE and billion-laughs refusal, HTML extraction, "HTTP 200 ≠ indexed" |
| `test_metrics.py` | — | CTR never averaged, position impression-weighted, `None` vs `0`, complete equal-length windows, grain mismatch refusal |
| `test_scoring.py` | — | **The contract's worked example: 80/95/90/75/60 → 84.25, displayed 84.** Exclusion overrides a perfect 100. Missing component renormalises instead of scoring zero |
| `test_intelligence_rules.py` | 59 | Clustering determinism, geo separation, intent classification, hard exclusions for both demo businesses, relevance evidence |
| `test_jobs_and_config.py` | 30 | Idempotency keys, retry with backoff, cancellation, stale-worker reclaim, **fail-closed production config** |
| `test_ingest_and_import.py` | 34 | Re-ingest replaces rather than accumulates, grain separation, CSV shapes, aggregate-period never expanded to daily |
| `test_crawler.py` | 17 | Full crawl against an in-memory fixture site through the real `safe_fetch`: robots obeyed, scope enforced, budgets, snapshots, cancellation |
| `test_google_contract.py` | 32 | OAuth state single-use and session-bound, scope verification, token encryption at rest, Search Analytics request/response contract, 429/5xx retry |
| `test_opportunities.py` | 25 | Both demo businesses end to end, **London produces zero opportunities**, idempotent recomputation |
| `test_auth_and_tenancy.py` | 55 | CSRF, rate limiting, roles, and **cross-tenant IDOR returning 404 not 403** across 16 read and 6 write routes |
| `test_api_journey.py` | 42 | Full HTTP journey: onboard → verify → import → analytics → score → review → audit |

### Acceptance criterion verified in the running app

The UK accommodation fixture deliberately gives **London the highest observed
demand on the site** (771 cluster impressions, vs Manchester 621). In the
running application:

- London clusters: `is_excluded=True`, reason `excluded_location`
- London opportunities produced: **0**
- Manchester scores 85, Leeds 80
- The excluded-query report lists London with the matched term `london`

Screenshots: `docs/screenshots/01-sign-in.png`, `02-overview.png`,
`03-opportunities.png` (captured from the running app against the dev database).

---

## What exists

### Backend (`apps/api`)

```
rankseo/
  config.py         Settings; fails closed in production
  db.py             Engine, session, UTC datetime type
  models.py         23 tables, tenant-consistent composite FKs
  security.py       Argon2id, keyed hashes, Fernet, PKCE
  deps.py           Auth, CSRF, role and tenancy dependencies
  audit.py          Append-only audit with credential scrubbing
  jobs.py           DB-backed queue + worker (deviation: no Celery/Redis)
  tasks.py          crawl / verify / gsc_sync / csv_import / opportunity_run
  metrics.py        CTR, weighted position, comparison windows
  schemas.py        Request/response models, one error envelope
  app.py            FastAPI factory, security headers
  cli.py            init-db, create-owner, seed-demo, seed-scale, run-jobs…
  crawl/            urls, netguard (SSRF), robots, sitemap, extract, crawler
  gsc/              oauth, client, ingest, csv_import
  intelligence/     normalise, cluster, intent, relevance, baselines,
                    scoring, opportunities
  services/         verification, analytics
  fixtures/demo.py  The two labelled demonstration businesses
  api/              auth, workspaces, sites, crawls, search,
                    integrations, intelligence, system
alembic/versions/074d6422ae1f_initial_schema.py
tests/              13 modules, 491 tests
```

### Frontend (`apps/web`)

Next.js 16 / React 19 / Tailwind 4. 11 routes, all building:
`/sign-in`, `/setup`, `/` (Overview), `/websites`, `/pages`, `/search`,
`/opportunities`, `/integrations`, `/activity`, `/settings`.

Design system in `src/app/globals.css`: neutral canvas, one blue accent
(`--accent: #1f5fd6`), light and dark tokens, 4/8px rhythm, no gradients.
Charts are hand-drawn inline SVG with a screen-reader data table and a caption
naming the source and period.

Optimisation / Experiments / Learning Intelligence appear in the sidebar marked
**Planned** and are deliberately non-clickable, not fake screens.

---

## Update (second session)

Everything in "Not done in this session" below from the first pass has now
been addressed, in this order:

1. **Scalability smoke test executed.** `apps/api/scripts/benchmark.py`
   (new) seeds 1,012 pages and **57,810 page+query search rows** — over the
   contract's 50,000-row requirement — then measures wall-clock time, SQL
   statement count and peak process RSS for ingestion, the overview
   dashboard, paginated reads, and a full opportunity-detection run. Full
   results and interpretation in `docs/PERFORMANCE_BENCHMARKS.md`; raw JSON
   in `docs/benchmark-results.json`. Headline: opportunity detection over
   that scale completed in 0.9s using 276 SQL statements (not scaling with
   page count), peak RSS 218.7 MB.
2. **All five missing docs written**: `README.md`, `docs/architecture.md`,
   `docs/data-dictionary.md` (all 24 tables), `docs/scoring.md` (every
   formula, cross-checked line-by-line against the actual code, including the
   near-page-one heuristic's exact breakpoints), `docs/security.md`,
   `docs/HANDOFF.md`.
3. **Docker and compose added**: `apps/api/Dockerfile` (multi-stage, non-root,
   healthcheck), `apps/web/Dockerfile` (Next.js standalone output — required
   adding `output: "standalone"` and `outputFileTracingRoot` to
   `next.config.ts`, verified by a real `next build` that `.next/standalone/
   server.js` is produced), `compose.yaml` (Postgres + api + worker + web +
   a one-shot migrate service), `apps/api/.env.example` (every setting,
   cross-checked against `Settings` field names).
4. **CI workflow added** (`.github/workflows/ci.yml`): ruff, a migration
   drift check (verified locally to actually catch a real schema change
   before trusting it in CI), pytest, and on the web side tsc, vitest, and
   `next build`.
5. **Web unit tests run**: `npx vitest run` → 22/22 pass
   (`apps/web/src/lib/format.test.ts`, the null-vs-zero and change-tone
   rules).
6. **Responsive layouts**: a live browser check at 390px/768px was not
   possible this session — restarting the dev servers was explicitly deferred
   per the harness's low-memory reap of the previous session's servers (see
   below). Verified instead by static audit: 16px gutter via `px-4` at the
   base breakpoint, sidebar replaced by a drawer below `lg`, table columns
   marked `hideOnMobile` throughout, every table wrapped in
   `overflow-x-auto`. This is weaker evidence than a rendered screenshot;
   re-verify live when memory allows.
7. **No scripted end-to-end UI test was added** — still a gap. Interactive
   Playwright verification (screenshots in `docs/screenshots/`) remains the
   only UI-level check; it is not repeatable in CI as currently written.

### A note on the environment this session ran in

The desktop this ran on was critically low on memory (as little as 0.2 GB
free at one point); the harness killed both previously-started dev servers
(API on :8000, web on :3000) while idle between turns. This is an environment
constraint, not a RankSEO defect — the benchmark script itself measured
RankSEO's own process using under 220 MB at 1,000-page scale. Restarting
those servers was deliberately deferred per the harness's own instruction not
to restart a reaped background process without being asked.

### Not done (original list, now mostly resolved — see above)

1. ~~Documentation~~ — done, see above.
2. ~~Docker / compose~~ — done, see above.
3. ~~CI~~ — done, see above.
4. ~~Scalability smoke test~~ — done, see above.
5. ~~Web unit tests~~ — done, see above.
6. **No end-to-end UI test** (Playwright was used interactively, not
   scripted) — still open.
7. **Responsive layouts** — code-audited this session; not live-verified at
   390px/768px. Do this first when a browser session is available.

### Deliberate deviations

- **No Celery/Redis.** `rankseo/jobs.py` is a PostgreSQL/SQLite-backed queue
  using `SELECT … FOR UPDATE SKIP LOCKED`. It needs no broker on a small VPS and
  keeps job state transactional with the data the jobs write. Record this in
  `docs/architecture.md`.
- **CSV staging on local disk** (`%TEMP%/rankseo-imports`). Fine for a single
  VPS; needs shared storage if the API is ever run multi-node.

### External configuration required

- **Google OAuth is unconfigured and live OAuth has never been exercised.**
  The full server-side flow is implemented (PKCE, session-bound single-use
  state, read-only scope verification, Fernet-encrypted refresh tokens) and is
  covered by 32 mocked contract tests, but **no live Google connection has been
  made**. Set `RANKSEO_GOOGLE_CLIENT_ID`, `RANKSEO_GOOGLE_CLIENT_SECRET`,
  `RANKSEO_GOOGLE_REDIRECT_URI` and `RANKSEO_TOKEN_ENCRYPTION_KEY` (a Fernet
  key) to test it for real. Until then the CSV import path is the working route
  and the Integrations screen says so plainly.
- **DNS TXT verification needs `dnspython`**, which is not installed. The code
  returns a clear "install dnspython or use the .well-known method" message
  rather than failing silently.

### One bug found and fixed in this session

`RANKSEO_ALLOWED_ORIGINS` as a comma-separated environment variable crashed the
API at startup: pydantic-settings JSON-decodes list fields before validators
run. Fixed with a `NoDecode` annotation and covered by two new tests. This only
appeared when the server was actually started with env vars, which is why the
manual smoke run mattered.

---

## How to run what exists

```bash
# API
cd apps/api
python -m venv .venv && .venv/Scripts/pip install -r requirements.lock
export RANKSEO_DATABASE_URL="sqlite+pysqlite:///./rankseo_dev.db"
export RANKSEO_SECRET_KEY="<48+ random chars>"
.venv/Scripts/python -m rankseo.cli init-db
.venv/Scripts/python -m rankseo.cli create-owner --email you@example.com --workspace "Acme"
.venv/Scripts/python -m rankseo.cli seed-demo --run-intelligence
.venv/Scripts/python -m uvicorn rankseo.app:app --port 8000
.venv/Scripts/python -m rankseo.worker        # separate terminal

# Web
cd apps/web && npm install
RANKSEO_API_ORIGIN=http://127.0.0.1:8000 npm run dev   # http://localhost:3000
```

---

## Next steps, in order

1. Verify responsive layouts live at 390px and 768px (code-audited only so
   far — see above).
2. Add a scripted end-to-end UI test (the interactive Playwright session from
   the first pass is not repeatable in CI as-is).
3. Set up a live Google OAuth client and exercise the real connection once
   (never done — see "External configuration required" below).
4. Re-run the benchmark against PostgreSQL, not SQLite, for realistic
   capacity-planning numbers.
5. Only then start Batch 2 Phase 4.

## Batch 2 handoff

The Phase 4–6 brief is in the conversation history, not yet in the repo. Before
starting it, add it to `CLAUDE.md` under a Batch 2 heading without deleting the
Phase 1–3 contract. Phase 4 depends on: `Page`, `PageSnapshot`, `QueryCluster`,
`Opportunity` (status `accepted` is the hand-off point), and `BusinessProfile`
(the source of the hard exclusions that any generated metadata must also
respect).

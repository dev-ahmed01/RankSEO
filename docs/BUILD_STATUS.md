# RankSEO — build status

Last updated: 2026-12-06. Branch: `feat/batch-1-phases-1-3`.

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

Run on 2026-12-06, Windows 11, Python 3.15.2, Node 26.13.0.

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

## Known gaps and limitations

### Not done in this session (ran out of budget)

1. **Documentation.** `README.md`, `docs/architecture.md`,
   `docs/data-dictionary.md`, `docs/scoring.md`, `docs/security.md` and
   `docs/HANDOFF.md` are **not written**. The scoring formulas are fully
   documented in docstrings in `rankseo/intelligence/scoring.py` and
   `baselines.py`; they need extracting into `docs/scoring.md`.
2. **Docker / compose.** `compose.yaml`, Dockerfiles and `.env.example` are
   **not written**. The app currently runs from a venv + `npm run dev`.
3. **CI.** No GitHub Actions workflow yet.
4. **Scalability smoke test not executed.** `rankseo.cli seed-scale --pages 1000
   --queries 500` exists and is wired, but the 1,000-page / 50,000-row run was
   **not** performed, so there are no measured timings. Do this first.
5. **Web unit tests not run.** `apps/web/src/lib/format.test.ts` is written but
   `npx vitest run` has not been executed.
6. **No end-to-end UI test** (Playwright was used interactively, not scripted).
7. **Responsive layouts** were built mobile-first but only verified at 1440px.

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

1. Run `seed-scale` and record real timings → `docs/PERFORMANCE_BENCHMARKS.md`.
2. Write the missing docs (scoring formulas already exist as docstrings).
3. Add `compose.yaml`, Dockerfiles, `.env.example`, CI workflow.
4. Run `npx vitest run` in `apps/web`; add a scripted Playwright journey.
5. Verify responsive layouts at 390px and 768px.
6. Only then start Batch 2 Phase 4.

## Batch 2 handoff

The Phase 4–6 brief is in the conversation history, not yet in the repo. Before
starting it, add it to `CLAUDE.md` under a Batch 2 heading without deleting the
Phase 1–3 contract. Phase 4 depends on: `Page`, `PageSnapshot`, `QueryCluster`,
`Opportunity` (status `accepted` is the hand-off point), and `BusinessProfile`
(the source of the hard exclusions that any generated metadata must also
respect).

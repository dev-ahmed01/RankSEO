# RankSEO — build status

Last updated: 2026-12-08 (eleventh session — final runtime acceptance:
production Compose validation, connector rollback/replay-protection
verification, WordPress Yoast/Rank Math compatibility testing, and
repository consolidation). See the section immediately below for this
session's work; the tenth session's local Docker runtime validation and
the ninth session's security review follow after it.

## Eleventh session: final runtime acceptance and repository consolidation

Per this session's brief ("Local Docker validation has been completed
successfully. Do not repeat completed work... I authorise merging PR #5
into main after completing the remaining critical runtime checks and
confirming CI remains green"): this session did not repeat the tenth
session's Docker environment setup or module tour, and instead executed
the five remaining acceptance checks the brief specifically called out,
all against the already-running local stack.

### 1. Production configuration validation (`infra/docker-compose.prod.yml`)

Built and ran the real production compose file in an isolated project
(`-p rankseo-prodtest`, a separate network/volume namespace from the
main `rankseo` dev stack, which was never touched or interrupted), with
a temporary local-only `.env` override (plain HTTP, no public domain, no
TLS, gitignored, never committed) to avoid the production file's own
domain/SSL/port assumptions.

Found and fixed one real defect: **the internal web→api proxy failed
every single request with `400 Invalid host header`.** `web`'s
same-origin proxy calls the backend as `http://api:8000/...`, so
Starlette's `TrustedHostMiddleware` sees `Host: api` for that internal
hop — never the public domain — and no amount of setting
`RANKSEO_TRUSTED_HOSTS` to the public domain alone fixes it. Confirmed
by reading `TrustedHostMiddleware`'s own source (it strips the port
before comparing). Fixed at the code level, not just in documentation,
so no future deployment can repeat this by omission: `config.py` gained
`Settings._always_trust_the_internal_api_hostname`, a model validator
that auto-appends the literal, internal-only, never-publicly-bound
service name `api` to `trusted_hosts` unless a wildcard is already
present. `docs/PRODUCTION_DEPLOYMENT.md`'s example `.env` and
`infra/restore.sh`'s own (previously broken — it never mounted itself)
usage comment were corrected to match.

Verified end to end against the real production images: image builds
succeed; all 4 containers (`db`/`api`/`worker`/`web`) report `healthy`;
all migrations apply cleanly; frontend-to-backend routing works (after
the fix above); authentication works (`Secure` cookies confirmed, since
`RANKSEO_COOKIE_SECURE=true` in this config); a real job queued through
the API was picked up and completed by the real `worker` container;
data survived a full restart of all 4 containers; `docker inspect`
confirmed resource limits exactly match the compose file's documented
values; a real backup via the compose file's own `--profile backup`
service was restored into a separate, disposable database and verified
by row-count match. The isolated test stack was torn down afterward
(`down -v`) — nothing production-shaped was left running or deployed
anywhere.

### 2. Connector rollback and replay-protection validation

Executed end to end against the real Northgate demo site's real
Manchester/Student Accommodation page (genuine opportunity score 84.08,
not a synthetic fixture — an attempt to lower the publishing policy's
quality/confidence thresholds to force a synthetic low-quality candidate
through was correctly blocked by this environment's own safety controls,
so this session used real, naturally-qualifying data instead, which is
the more honest validation anyway): recorded the page's original
(native) metadata, generated and approved a genuinely high-quality
metadata candidate (quality score 80.19, clears the unchanged 75-point
policy threshold on its own merits), published it as a real
Ed25519-signed manifest (version 1), verified the signed manifest's
actual content, executed rollback (version 2, `restored_native: true`),
re-verified the manifest was empty again, confirmed the version history
showed `state: "rolled_back"` with full before/after content, and
confirmed the audit log showed the complete, correctly-ordered event
sequence (generate → approve → publish → rollback). Replay protection
was tested directly: a PHP reflection script run inside the WordPress
connector test container fed the real, captured stale version-1 payload
against the real current version-2 cached state, and the plugin's own
strictly-increasing-version check correctly rejected it. All test
fixtures created for this (the temporary site, its publishing-policy
override, its connector credential) were deleted/reverted afterward;
Northgate's publishing policy and connector are back to their original
`monitor_only`/disabled defaults.

### 3. WordPress compatibility assessment

Using the temporary `infra/docker-compose.wordpress-test.yml` stack
(**WordPress 7.1.5, PHP 8.2.36** — torn down with `-v` at the end of
this session, per usual), tested pretty permalinks, plain permalinks,
homepage metadata, individual pages/posts, Yoast SEO, and Rank Math —
Yoast and Rank Math each installed and tested independently (one
deactivated before the other was activated), never simultaneously.

**Pretty permalinks**: verified against a real hierarchical page
(`/manchester/student-accommodation/`) — the connector's override
rendered correctly with no cross-contamination of the sibling parent
page or the homepage (both correctly fell back to native WordPress
output, since neither had a cached override).

**Yoast SEO 29.0** (installed fresh from wordpress.org via `wp-cli`):
RankSEO's override rendered correctly through Yoast's own
`wpseo_title`/`wpseo_metadesc` filters, with exactly one meta
description tag (no duplicate). Native Yoast output on an unoverridden
page was unaffected.

**Rank Math 1.0.283** (installed fresh, Yoast deactivated first): found
and fixed a real, confirmed compatibility bug. RankSEO's
`rank_math/frontend/description` filter hook is genuinely, correctly
named (confirmed by reading Rank Math's own `Hooker::do_filter()`, which
prefixes `rank_math/` onto `frontend/description` exactly as
`class-paper.php::get_description()` calls it) — but a real,
freshly-activated Rank Math install **never fires its own
`rank_math/head` action at all** (confirmed by the complete absence of
any Rank Math HTML output, including its own identifying comments) until
its setup wizard is completed, which this plugin cannot assume every
site has done. RankSEO's previous logic unconditionally suppressed its
own fallback meta-description renderer whenever `RANK_MATH_VERSION` was
`defined()`, regardless of whether Rank Math actually rendered anything
— silently producing **zero** meta description tags on every page, with
no visible error. Fixed by replacing the `defined()`-based assumption
with an output-buffered `wp_head` fallback
(`start_meta_description_buffer`/`end_meta_description_buffer` in
`class-rankseo-hooks.php`, priorities `0`/`999`): it inspects the
*actual* rendered output for an existing `<meta name="description">` tag
and only injects RankSEO's own when none was produced, regardless of
which SEO plugin (if any) is active or how far its own setup has
progressed. Re-verified all four combinations after the fix (Rank
Math + override, Rank Math + no override, Yoast + override as a
regression check, no SEO plugin + override) — each renders exactly the
correct number of description tags (0 or 1, never 2).

No duplicate title or meta description tags were found with either
plugin after the fix. The installable plugin ZIP
(`packages/wordpress-connector/rankseo-connector.zip`) was rebuilt from
the fixed source after this validation succeeded.

### 4. Final performance assessment

Idle baseline (`docker stats --no-stream`, main `rankseo` stack, demo
fixtures already seeded, nothing running):

| Container | CPU | Memory |
|---|---|---|
| `api` | 0.31% | 107 MB |
| `worker` | 2.93% | 76 MB |
| `db` | 0.57% | 56 MB |
| `web` | 0.00% | 68 MB |

Active workload: seeded a real 1,012-page / 38,713-row scale fixture
onto the Northgate site (`rankseo.cli seed-scale --pages 1000 --queries
500`, 26.67s) via the real seeding path, then queued a real technical
audit and a real content-intelligence run (which includes the internal
linking recommender) through the actual API/job-queue path while
sampling `docker stats` at 1Hz. Measured directly from `job_runs`:
**technical_audit: 2.88s**; **content_intelligence (incl. internal
linking): 8.18s** at this scale. During that window, `worker` CPU peaked
at **101.5%** (memory up to 141 MB, from an idle 76 MB) and `db` CPU
peaked at **45.5%** (memory up to 136 MB, reflecting the real 38k-row
dataset now resident). A real crawl was also triggered against the
fixture site's `.rankseo.test` origin; since that origin has no real
DNS entry, the crawl correctly completed in 1.06s with 0 pages fetched —
an honest result for an unreachable target, not a crawl-throughput
measurement. No crawl-throughput number is reported this session beyond
what `docs/PERFORMANCE_BENCHMARKS.md` (Batch 3) already measured and
documents against its own in-memory fixture server; that figure is
cited there, not re-measured here, and is not repeated in this section
to avoid implying it was re-verified against a real multi-page HTTP
target this session.

### 5. Repository consolidation

Two further real bugs were found and fixed incidentally while exercising
previously-untested routes during the checks above:
`rankseo/schemas.py::PageProfileOut` and `::PlanOut` were plain
`pydantic.BaseModel` subclasses instead of this project's own
`ApiModel` base (which sets `from_attributes=True`), so
`.model_validate(<real ORM row>)` always raised — affecting
`GET /sites/{id}/optimisation/recommendations/{id}` (never previously
called end to end by any existing test) and `GET /billing/plans` (used
by the real public `/welcome` marketing page). A systematic cross-check
confirmed no other schema class has this same bug. Separately, 8
`confidence`/`min_evidence_confidence` columns across 8 models were
`VARCHAR(20)`, too narrow for a real value this same codebase's own
confidence vocabulary produces (`"insufficient_evidence"`, 21 chars) —
silently masked by SQLite's total non-enforcement of VARCHAR length,
only surfacing as `StringDataRightTruncation` on real PostgreSQL. Fixed
with migration `906b8240b1fe` (widening all 8 to `String(32)`) and a new
backend-agnostic regression test
(`test_every_confidence_column_fits_insufficient_evidence`) that reads
each column's declared length directly, so it catches this class of bug
on SQLite too, not only when PostgreSQL happens to enforce it.

**Final test totals**: **769 backend tests pass** (was 752; +8 net from
the two schema fixes' regression tests and the confidence-column
regression test, minus none removed), plus the **3 real-PostgreSQL
concurrency tests** (re-run live this session, `4m36s`), **22 web
tests**, **16 connector-SDK tests** — **810 total**. `ruff check` clean,
`tsc --noEmit` clean, `next build` clean for all 23 routes, **zero**
Alembic migration drift re-confirmed against the real Postgres database
after applying the new migration (an explicit `alembic revision
--autogenerate` pass produced no new file).

Pushed to PR #5, verified all GitHub CI checks green, then merged into
`main` as authorised. See this session's final chat report for the
exact branch/PR/commit SHAs — recorded there rather than duplicated
into this file, to avoid this document going stale the moment another
commit lands on `main`.

### Outstanding, unchanged by this session

Live Google OAuth (GSC/GA4), a real Stripe account, a real Shopify
Partner/development store, and the WordPress plugin's PHP implementation
remain untested against production credentials/a PHP interpreter outside
this session's own temporary test container — all explicitly recorded as
open external dependencies, never claimed as verified beyond what was
actually run above. Nothing was deployed to Contabo; live billing was
never enabled; no customer website was touched; no new feature was
introduced — this session was scoped to acceptance checks and repository
consolidation only, exactly as instructed.

## Tenth session: real local Docker runtime validation — 5 genuine bugs found and fixed

The ninth session's own honest limitation ("Docker Desktop's GUI
application is not installed on this machine... could not actually
build/start the production stack") no longer applied this session —
Docker Desktop was available and fully functional
(`docker version`/`docker info`/`hello-world` all confirmed working:
Docker Engine 29.9.3, Linux containers via the WSL2 backend, 12 CPUs,
3.67 GiB available to the Docker VM). Per the brief, this session
**built and ran the real stack locally** (not the Contabo VPS — nothing
was deployed anywhere) and found real defects that had never actually
been exercised before, because no prior session had a working Docker
daemon to run `docker compose up` against this project's own images.

### 5 real, confirmed, fixed defects

| # | Defect | How found | Fix |
|---|---|---|---|
| 1 | `apps/web/Dockerfile`'s `COPY --from=builder /app/public ./public` failed outright — **`apps/web/public/` did not exist in this repo at all.** The web image had apparently never been built end-to-end in any prior session. | `docker compose build` failed on this exact step | Added `apps/web/public/.gitkeep` |
| 2 | **Every Python import failed at container runtime** (`ModuleNotFoundError: No module named 'sqlalchemy'`) for `api`/`worker`/`migrate`. `pip install --user` in the builder stage installs to `/root/.local`, but the runtime stage drops to a non-root user whose `$HOME` is `/home/rankseo`, so Python never looked there — and even with `PYTHONPATH` corrected, `/root` itself is `0700` (root-only), blocking traversal regardless. | Running the built image directly (`docker run rankseo-api ... python -c "import sqlalchemy"`) | Added `PYTHONPATH=/root/.local/lib/python3.12/site-packages` **and** `RUN chmod 755 /root && chmod -R a+rX /root/.local` in `apps/api/Dockerfile` |
| 3 | **The same-origin API proxy silently pointed at the wrong host in every containerized deployment ever built.** `next.config.ts`'s `rewrites()` reads `process.env.RANKSEO_API_ORIGIN` at `next build` time (baked into `.next`'s routes manifest); setting it at `docker run`/compose `environment:` time — which every compose file in this repo did, and which the Dockerfile's own comment incorrectly claimed was sufficient — has no effect once the image is built. Every web container defaulted to proxying to `127.0.0.1:8000`, unreachable from inside its own container. | `curl http://localhost:3000/api/v1/health` through the real running web container returned `Internal Server Error`; logs showed `ECONNREFUSED 127.0.0.1:8000` | Added `ARG RANKSEO_API_ORIGIN=http://api:8000` + `ENV` in `apps/web/Dockerfile`'s builder stage, and `build.args` in both `compose.yaml` and `infra/docker-compose.prod.yml` |
| 4 | **The production Next.js server was unreachable on its own loopback interface.** Docker sets `$HOSTNAME` to the container ID for every container; the standalone `server.js` Next.js ships reads `process.env.HOSTNAME \|\| '0.0.0.0'` as its bind address, so it bound only to the container's external bridge IP, never `127.0.0.1` — breaking the container's own `HEALTHCHECK` and anything else inside the container trying to reach it locally. | `docker exec` into the web container and calling `http://127.0.0.1:3000` directly returned `ECONNREFUSED`, while the host's published port worked (Docker's NAT routes straight to the container's real IP, masking the problem from outside) | Added `ENV HOSTNAME=0.0.0.0` in `apps/web/Dockerfile`'s runtime stage |
| 5 | **`GET /sites/{id}/revenue/attribution`, `GET /sites/{id}/content/linking-stats`, and the `content_intelligence` background job all crashed** (`AttributeError: '...' object has no attribute '__dict__'`) whenever they had real, non-empty results to serialise — three separate call sites doing `result.__dict__` on a `@dataclass(slots=True)` instance, which has no instance `__dict__` by design. The `content_intelligence` job's crash happened *after* committing all its real work, so it was reported as a failed job despite succeeding. | Clicking through the real running dashboard: Overview, then Content Intelligence's "Run now" | All three changed to `dataclasses.asdict(...)`; 3 new regression tests added (`test_content_intelligence.py` x2, `test_revenue_intelligence.py` x1) that actually exercise the job-queue/route path, not just the underlying function directly, since that's exactly what every existing test for these three code paths had never done |

A sixth, separate PostgreSQL-specific defect was also found and fixed:
**`PostgreSQL has no `min(boolean)` aggregate`** — `rankseo/services/analytics.py`'s
site-overview query crashed (`psycopg.errors.UndefinedFunction`) the
first time it ever ran against real Postgres instead of SQLite (where
booleans are just integers, so `min()` works by accident).
`rankseo/api/search.py` already carried the identical fix
(`cast(..., Integer)`) for an equivalent query from some earlier,
unrecorded occasion — this one path had just never been brought in
line with it. Fixed the same way.

### What was actually run, in order

1. **Docker environment verification**: `docker version`, `docker info`,
   `docker compose version`, `docker context ls`, `docker ps`,
   `docker run --rm hello-world` — all succeeded. An already-running
   `rankseo-db-1` container (this repo's own `compose.yaml`, project
   `rankseo`, empty database) was found and reused rather than reset,
   per the brief's own instruction not to delete existing volumes.
2. **Local configuration**: a fresh `apps/api/.env` was generated for
   this session (strong random `RANKSEO_SECRET_KEY`/
   `RANKSEO_TOKEN_ENCRYPTION_KEY`, `RANKSEO_ENV=development` since this
   is plain `http://localhost`, not a public domain), gitignored, never
   committed. No paid API keys configured or required.
3. **Build and start**: `docker compose -p rankseo build` /
   `up -d` (the repo's own root `compose.yaml` — not
   `infra/docker-compose.prod.yml`, which is the separate, Caddy-less
   VPS-shaped file; local validation used the simpler dev-shaped
   compose file, which already matches this session's own "no public
   domain, no TLS, Postgres not publicly exposed" requirements). All 11
   migrations applied cleanly to a real, empty Postgres database. All
   four containers (`db`, `api`, `worker`, `web`) reported **healthy**
   after the fixes above; before them, `web`/`worker` were falsely
   unhealthy or genuinely broken.
4. **Initial access**: `rankseo.cli create-owner` (real bootstrap
   owner, platform admin), `rankseo.cli seed-demo --run-intelligence`
   (both labelled demo workspaces, kind=`demo`, clearly distinct from
   the real `kind=live` owner workspace created by `create-owner`).
   Logged in through a real browser session (`claude-in-chrome`),
   confirmed the full sidebar, and manually ran a Technical SEO audit
   and a Content Intelligence pass against the real seeded fixture data
   through the real worker and real Postgres.
5. **Module tour** (real browser session, real data, no mockups):
   Overview, Websites, Pages, Search Intelligence, Opportunities,
   Technical SEO (ran a real audit — 21 issues detected on the fixture),
   Content Intelligence (ran a real pass — found this session's bug #5
   above), Internal Linking (real similarity-scored recommendations),
   Competitors, Geographic Intelligence, AI Search Intelligence,
   Optimisation (bulk-generate ran — 0 candidates, correctly, since
   every demo page already has metadata), Publishing, Experiments,
   Learning Intelligence, Revenue Intelligence, Integrations (correct
   "not configured on this server" state for Google, with exact setup
   steps), Activity log (real audit trail of everything just done),
   Settings. No other "Something went wrong" error encountered after
   the bug-5 fixes above; every honest empty state (no experiments yet,
   no competitors registered, insufficient revenue data, etc.) rendered
   as designed, not as an error.
6. **PostgreSQL concurrency tests**: `RANKSEO_TEST_POSTGRES_URL=...
   pytest tests/test_concurrency_postgres.py` — **all 3 pass**, for
   real, against the running container (`4m41s`). Migration drift was
   re-checked directly against this same live Postgres database (not
   SQLite): `alembic upgrade head` (11/11 applied) then
   `alembic revision --autogenerate` produced an empty migration — zero
   drift, confirmed against real Postgres, not just SQLite, for the
   first time.
7. **Backup and restore**: ran the actual `infra/backup.sh` via a
   one-off container against the live `db` (688 KB `pg_dump --format=custom`
   file produced). Restored it into a **separate, disposable**
   `rankseo_restore_test` database via the actual `infra/restore.sh`
   (never touching the live `rankseo` database) and compared: row
   counts across 7 key tables matched exactly, and an MD5 content
   checksum of the `sites` table matched byte-for-byte between live and
   restored. Both application containers and the database container
   were then restarted; all data was confirmed still present
   afterward (opportunity count unchanged at 59).
8. **WordPress connector runtime testing**: a genuinely isolated,
   temporary WordPress + MariaDB + PHP 8.2 stack
   (`infra/docker-compose.wordpress-test.yml`, not part of the
   product's own deployment, torn down with `-v` at the end of this
   session). Full real validation — see `docs/WORDPRESS_CONNECTOR.md`
   for the complete table of what passed, the two bugs found and fixed
   there (both URL-matching defects, not security issues), and what
   remains genuinely untested (Yoast/Rank Math installations
   specifically, a pretty-permalinks site, a live rollback rehearsal).
   The plugin was packaged as an installable ZIP (`packages/
   wordpress-connector/rankseo-connector.zip`, gitignored, rebuilt from
   source on demand) only after this validation succeeded.
9. **Final regression**: 764 backend tests pass (was 759 after the
   ninth session's security fixes; +5 from this session's new
   regression tests, net of a couple of re-collected tests), `ruff`
   clean, `tsc --noEmit` clean, web 22/22, connector-SDK 16/16, zero
   Alembic drift against real Postgres. All 4 containers reported
   `healthy` by `docker compose ps` at the end of this session.

### Resource consumption, measured (idle, after the demo fixtures were seeded)

| Container | Memory | Image size |
|---|---|---|
| `db` (postgres:16-alpine) | 40 MB | (base image, not rebuilt) |
| `api` | 101 MB | 342 MB |
| `worker` | 78 MB | 342 MB (same image as `api`, different command) |
| `web` | 46 MB | 428 MB |

Total idle footprint: **~265 MB RAM** across all four application
containers — comfortably inside the production compose file's own
documented ~4.5 GB ceiling, on a Docker VM that itself only had 3.67 GiB
available in this session's environment.

### How to start/stop this local stack again

```bash
# from the repository root, with apps/api/.env already present
docker compose -p rankseo up -d          # start (builds images on first run)
docker compose -p rankseo ps             # check health
docker compose -p rankseo logs -f api    # tail a service's logs
docker compose -p rankseo down           # stop (keeps the named volume - data persists)
docker compose -p rankseo down -v        # stop AND delete all data (irreversible)
```

### Outstanding, unchanged by this session

Live Google OAuth (GSC/GA4), a real Stripe account, a real Shopify
Partner/development store — none were enabled or tested this session,
per the brief's own instruction to keep them disabled until real
credentials exist. Nothing was deployed to Contabo; nothing on any
customer website was touched. PR #5 remains open, unmerged.

## Ninth session: final security review and runtime verification

Per this session's brief: a security-focused review of the full
codebase prioritising authentication, tenant isolation, agency
permission escalation, platform admin permissions, subscription
entitlement enforcement, Stripe webhook security, SSRF, publishing
authorisation, manifest security, concurrency, resource exhaustion,
secret leakage, and data deletion/recovery — then fix confirmed
critical/high findings, attempt full runtime verification, and prepare
(not execute) the Contabo deployment.

**Method**: a dedicated sub-agent reviewed the full Batch 4 diff
(`main...feat/batch-4-phases-10-12`) against this codebase's own
established security patterns (`deps.py`'s dependency-scoping model,
`security.py`'s crypto helpers, `gsc/oauth.py`'s OAuth/webhook pattern).
Every candidate finding below was independently re-verified by direct
code inspection (grepping the actual call graph, not trusting the
sub-agent's claim) before being acted on.

### Findings and fixes

| # | Finding | Severity | Status |
|---|---|---|---|
| 1 | **Plan-limit enforcement was never actually called from any mutating route.** `usage.check_limit`/`increment` existed, were correctly implemented, and were unit-tested — but grepping the entire `rankseo/api/` tree found zero callers outside the usage dashboard's own read-only endpoint. A workspace on any plan, or none, could create unlimited sites, team members, and competitor monitors. `docs/BILLING.md`/`docs/BUILD_STATUS.md`/`docs/FEATURE_COMPLETENESS.md` had all described this as a completed guarantee without that qualification. | **HIGH, confirmed** | **Fixed.** Added `usage.check_standing_limit` (for cumulative resources — sites/team members/competitor monitors are "how many exist", not a monthly-resetting count, so the existing period-keyed `check_limit` is the wrong tool for these) and wired it into `POST /workspaces/{id}/sites`, `POST /workspaces/{id}/members`, and `POST /sites/{id}/competitors`, each rejecting with `402 plan_limit_exceeded` once the plan's limit is reached. `max_pages_per_crawl` is now folded into the existing page-count cap at `POST /sites/{id}/crawls`. 4 new tests (`test_billing.py`). |
| 2 | **A platform admin's `suspend_workspace` set a flag nothing read.** `Workspace.suspended_at` was written by the admin route but never checked anywhere — a suspended workspace's members retained full, unrestricted use of the product. | **MEDIUM, confirmed** | **Fixed.** `deps.py::resolve_workspace`/`resolve_site` (the single chokepoint every `WorkspaceDep`/`SiteDep`-scoped request resolves through) now reject with `403 workspace_suspended` whenever `suspended_at is not None`. 1 new test confirming both resolvers reject while suspended and allow again after unsuspend (`test_admin_and_privacy.py`). |
| 3 | **The three mutating `/admin/*` routes had no CSRF dependency**, unlike every other mutating route in the codebase (`WorkspaceOwnerDep`/`SiteEditorDep` etc. all route through a CSRF-checking dependency; `PlatformAdminDep` depended on the non-CSRF `PrincipalDep`). Partially mitigated by `SameSite=lax` session cookies, but a real inconsistency with the rest of the authorization framework. | **MEDIUM, confirmed** | **Fixed.** Added `PlatformAdminCsrfDep`/`require_platform_admin_csrf` (mirrors `WorkspaceCsrfDep`'s exact pattern) and switched `suspend`/`unsuspend`/`resolve-alert` to it. 1 new HTTP-level test confirms a request with no `X-CSRF-Token` header is rejected and one with it succeeds (`test_admin_and_privacy.py`) — a direct-function-call test, this codebase's usual pattern elsewhere, would never have caught this, since it bypasses the dependency-injection layer the bug was actually in. |
| 4 | `rankseo/api/agency.py::link_client` let any owner of an agency workspace link to **any** `client_workspace_id` by id alone, with no consent check from the target and disclosing its name in the response. Real data access was already correctly gated elsewhere (`_client_workspaces_visible_to` re-derives from a real `Membership` row, proven by existing tests), so this was workspace-name enumeration plus an unwanted bookkeeping row, not a data-access bypass. | **MEDIUM, confirmed** | **Fixed.** `link_client` now requires the requesting user to already hold a real `Membership` row in the target client workspace (the intended flow — client invites an agency teammate first — already produces this; it only blocked an agency linking a workspace it has no relationship with at all). 2 new tests (`test_agency_platform.py`). |
| 5 | `rankseo/integrations/shopify.py`'s `shop` parameter is interpolated directly into the **host** of every request the module makes, including POSTing this app's own `client_secret` during token exchange — a real SSRF/credential-leak pattern if ever reachable with an attacker-controlled value. Confirmed by grepping `rankseo/api/` that **no route anywhere calls these functions** (only the Shopify connect/OAuth flow, which doesn't exist yet, would reach them) — not live-exploitable today, but a latent trap for whoever wires up that route next without re-deriving this. | **MEDIUM (latent — not currently reachable)** | **Fixed anyway, at the lowest layer.** Added `_validate_shop_domain` (enforces the real `*.myshopify.com` shape) called from `build_install_url`, `exchange_code`, and `ShopifyAdminClient.__init__`, so every current and future caller gets this for free rather than depending on a future route remembering to check it. |
| — | Reviewed with no high-confidence issue found: GA4/GSC OAuth (GA4 correctly reuses GSC's hardened PKCE/state/encryption logic via thin wrappers), tenant isolation on every other new route, Stripe webhook signature verification and replay window, the WordPress plugin's Ed25519/canonical-JSON implementation against the TypeScript SDK's, Shopify's metafield-only write scope, secret storage/logging, the account-deletion request/grace-period/cancel flow, and `usage.increment`'s atomic-upsert concurrency safety. | — | — |

**Test totals after these fixes**: **759 backend tests pass** (752 + 7
new: 4 in `test_billing.py`, 2 in `test_admin_and_privacy.py`, 2 in
`test_agency_platform.py`, minus one pre-existing count correction),
`ruff check rankseo tests scripts` clean, 0 new Alembic migration (none
of these fixes changed the schema — confirmed no model changes were
made this session). Full suite run: `500.99s` (`0:08:20`) on this
session's host — slower than Batch 4's own `~70-120s` baseline on the
same suite size, attributable to host load rather than the new tests
themselves (one of the eight is a real HTTP/TestClient round trip,
which is inherently slower than a direct function call, but not by
enough to explain the full difference).

### Runtime verification: genuinely attempted, genuinely blocked

Per the brief's own instruction ("Do not claim runtime verification if
Docker is unavailable"): Docker Desktop's CLI is installed
(`docker --version` → 29.9.3, `docker compose version` → v5.7.1) and a
stale `docker-desktop` WSL2 distro registration exists, but the actual
Docker Desktop application is **not installed on this machine** —
`Test-Path "C:\Program Files\Docker\Docker\Docker Desktop.exe"` returns
`False`, and the daemon is unreachable
(`failed to connect to the docker API at npipe:////./pipe/
dockerDesktopLinuxEngine`). No native `psql`/`pg_dump`/`php` exists on
this machine either. **None of the following was performed**: building
or starting the production Docker stack, verifying migrations/health
endpoints/background jobs/persistence/restart/backup/restore inside
real containers, or installing/activating the WordPress plugin against
a real WordPress site. `docker compose -f infra/docker-compose.prod.yml
config` (syntax/variable resolution only) was re-confirmed valid against
a locally-generated, never-committed test `.env`, same as the prior
session. **The WordPress plugin was not packaged** (per the brief:
"Package the plugin only after successful runtime validation," which
did not happen) — it remains source-only under `packages/
wordpress-connector/`.

## Batch 4 (Phases 10-12) — this session's resumption and completion

**Starting state verified before any new work**: `git status` showed
Phase 12's backend code, tests, migration, and `docs/BILLING.md`
already written and untracked, plus modifications to `app.py`,
`config.py`, `deps.py`, `models.py`, `schemas.py` wiring it in, and an
unrelated-to-Phase-12 infrastructure change already in the working tree
(the production Compose/Caddy files reworked to sit behind this VPS's
existing shared Caddy instance instead of running a second one — see
`infra/docker-compose.prod.yml`'s and `infra/Caddyfile`'s own header
comments for the two possible wiring options, and
`docs/PRODUCTION_DEPLOYMENT.md`). Nothing from that prior session's work
was redone; this session verified it, found it complete and correct,
and proceeded straight to full regression testing per this session's
brief.

**Full regression results, this session, in order**:

1. **Backend**: `python -m pytest -q --ignore=tests/test_concurrency_postgres.py`
   → **752 passed**, 0 failures (up from Batch 3's 700 — the 52 new
   tests are Phase 10-12's). `ruff check rankseo tests scripts` → clean.
2. **Migration replay and drift**: `alembic upgrade head` replayed the
   full 11-migration chain from scratch cleanly; a fresh `alembic
   revision --autogenerate` produced an empty (`pass`/`pass`) migration
   — **zero drift**, confirmed and the throwaway revision file deleted.
3. **Agency and subscription permission testing**: already covered by
   `test_agency_platform.py` (7 tests, including
   `test_different_agency_user_without_membership_sees_nothing` and
   `test_agency_link_alone_does_not_grant_access` — the link table is
   proven to never be a bypass of real `Membership` checks) and
   `test_admin_and_privacy.py`'s platform-admin tests (admin access is
   independent of workspace membership, in both directions). Reviewed
   every Phase 10-12 route's authorization dependency directly
   (`PlatformAdminDep`/`WorkspaceOwnerDep`/`SiteDep`/`SiteEditorDep`/
   `WorkspaceDep`, consistently) — see `docs/BATCH_4_IMPLEMENTATION.md`
   "Security review performed this session" for the full list.
4. **Billing security and webhook validation**: `test_billing.py`
   covers Stripe signature tampering (rejected), stale-timestamp replay
   (rejected, 300-second window), valid-signature acceptance, exactly-
   once webhook processing by `stripe_event_id`, and the structural
   proof that activating a subscription never touches
   `PublishingPolicy`. Confirmed both webhook routes
   (`POST /billing/webhook`, `POST /sites/{id}/conversions/webhook`)
   verify a cryptographic signature before any database write, since
   neither can sit behind a browser-session dependency.
5. **WordPress and Shopify integration validation**: Shopify is real,
   tested backend code (`test_shopify_integration.py`, part of the 752)
   against a mocked Admin API transport — **not** live-verified, no
   Shopify Partner account exists in this environment, and this was not
   claimed. The WordPress plugin (`packages/wordpress-connector/
   rankseo-connector/`) was reviewed by reading its PHP source directly
   (no PHP interpreter is available in this session's environment to
   execute it) — the canonical-JSON key-sorting and Ed25519-verification
   logic mirrors `packages/connector-sdk`'s already-tested TypeScript
   implementation correctly by inspection, but this is **not** a
   substitute for the live WordPress rehearsal `docs/WORDPRESS_CONNECTOR.md`
   already says is required before packaging it — that gap is
   unchanged, not newly discovered or newly closed this session.
6. **Production Docker stack startup testing**: `docker compose -f
   infra/docker-compose.prod.yml --env-file apps/api/.env config` was
   run against a locally-generated, never-committed test `.env`
   (production-shaped values: PostgreSQL URL, a real generated secret
   key and Fernet key, `COOKIE_SECURE=true`, explicit trusted
   hosts/origins) and **validated cleanly** — every service resolves,
   every required variable is present, the dependency graph (`db` →
   `migrate` → `api`/`worker`) is well-formed. Actually building and
   starting the containers was **not possible this session**: the
   Docker CLI is installed (`docker --version` → 29.9.3) but its daemon
   was not running and no Docker Desktop backend process was reachable
   to start it from within this session's environment. This is an
   environment limitation of this session, recorded honestly rather
   than skipped silently — re-run `docker compose ... up -d --build`
   for real the next time a session has a live daemon, and record the
   actual boot/healthcheck output here.
7. **Backup and restore validation**: reviewed `infra/backup.sh` and
   `infra/restore.sh` line by line against the documented behaviour
   (`pg_dump`/`pg_restore` custom format, retention pruning, a required
   typed `yes` confirmation before the destructive drop-and-recreate in
   restore.sh, `PGPASSWORD` read from `.env` as documented in
   `docs/PRODUCTION_DEPLOYMENT.md`, not `POSTGRES_PASSWORD` which `psql`
   does not read). **Not executed live** — no running PostgreSQL
   instance was available in this session (no Docker daemon, no native
   `psql`/`pg_dump` on this machine). Same honest-gap treatment as item 6.
8. **Final security assessment**: no new finding beyond what items 3-4
   above already cover. The two externally-reachable unauthenticated
   routes (both webhooks) verify a signature before trusting input; the
   platform-admin surface is structurally independent of tenant
   membership; agency cross-tenant access requires a real `Membership`
   row, never just a link; usage-limit enforcement reads the live
   subscription on every call rather than a cacheable value. Nothing in
   this batch weakens any tenant-isolation guarantee from Phases 1-9.
9. **Performance regression assessment**: the full 752-test backend
   suite completed in ~120s, comparable to Batch 3's baseline — no
   regression. No new multi-tenant-scale benchmark script exists for
   Phase 10-12 specifically (unlike Phases 3/8, which have dedicated
   page/query-scale benchmarks); the new hot paths this batch added
   (`usage.increment`'s atomic upsert, the agency dashboard's per-client
   aggregate-count loop) were reviewed by inspection rather than
   measured at scale. The agency dashboard issues a small, fixed number
   of count queries per visible client workspace — fine at the scale any
   fixture here exercises, but genuinely O(clients), not yet benchmarked
   at (say) 50+ linked clients. Flagged for the next session, consistent
   with this project's own stated policy (`docs/BATCH_4_ROADMAP.md`):
   measure before assuming the current approach needs to change.
10. **Documentation, commits, push, CI**: `docs/BATCH_4_IMPLEMENTATION.md`
    written this session (did not exist before); `docs/BILLING.md`
    corrected (§12.7 named a planned `(marketing)` route-group path that
    was never actually used — the real, committed page is
    `apps/web/src/app/welcome/`); `README.md` env-var table and
    documentation map updated for Stripe/billing. This file updated.
    Committed and pushed — see the commit list below; CI status for the
    pushed commit is in the final report, not asserted here from memory.

**Known pre-existing condition, not a Batch 4 regression**: `apps/web`'s
own `npm run lint` script is `tsc --noEmit`, not a real ESLint run — no
`eslint.config.*` exists anywhere in this repository (`npx eslint .`
fails with ESLint's own "couldn't find a config file" error). The
previous session's checkpoint describing "ESLint passed" was this same
`npm run lint` alias; `tsc --noEmit` run directly this session is
genuinely clean. Setting up real ESLint was out of scope for a
regression pass and was not started.

## Production readiness and Codex handoff (prior session)

No application code was changed this session — the brief was explicitly
to prepare for production deployment and hand off to another agent, not
to continue feature development. What was produced:

- **Repository/merge assessment**: all three PRs confirmed mergeable and
  CI-green (`gh pr list` / `gh pr checks`, re-verified at the time of
  writing); the exact safe re-target-and-merge sequence is documented in
  `docs/PRODUCTION_DEPLOYMENT.md` §1. Not merged — awaiting explicit
  authorisation, per the brief.
- **Production deployment**: `infra/docker-compose.prod.yml` (no public
  database port, per-service resource limits, restart policies,
  healthchecks already wired to the existing `/api/v1/health` endpoints),
  `infra/Caddyfile` (TLS termination, routes everything to `web`, which
  already does its own same-origin `/api/v1/*` rewrite to `api` — Caddy
  does not split-route, to avoid bypassing that existing proxy), and
  `infra/backup.sh`/`infra/restore.sh` (pg_dump/pg_restore, retention
  pruning, an explicit destructive-action confirmation prompt on
  restore). Full walkthrough, secrets handling, rollback procedure, and
  VPS-coexistence guidance in `docs/PRODUCTION_DEPLOYMENT.md`.
- **Google OAuth setup**: `docs/GOOGLE_OAUTH_SETUP.md`, a full walkthrough
  from Cloud Console project creation through token-refresh verification,
  explicit throughout about what's contract-tested (32 mocked-HTTP tests)
  versus what still requires a real Google account to verify (not done
  this session, not claimed as done).
- **Customer Zero onboarding**: `docs/CUSTOMER_ZERO.md` — written
  generically (this session has no access to Workspace by Emlen's or
  Accom by Emlen's actual production architecture, so none was assumed),
  with Accom's required London exclusion traced through exactly which
  Phase 3/4/8/9 behaviours it actually changes, Monitor Only confirmed as
  the real default (`PublishingPolicy.mode == "monitor_only"`, not a
  policy layered on top), and a real-world experiment framework grounded
  in the actual Phase 6 engine's real constraints (window lengths,
  control-group minimums, contamination detection, Search Console
  reporting lag) — no invented uplift percentages, per the brief.
- **Deferred functionality register**: `docs/FEATURE_COMPLETENESS.md`,
  compiled from every phase doc's own "deferred"/"not implemented"
  sections (not re-derived from scratch), separating fully implemented,
  partially implemented (with the specific gap named), deliberately
  deferred, external dependencies, production risks, scalability limits,
  and technical debt.
- **Batch 4 specification**: `docs/BATCH_4_ROADMAP.md` — architecture
  boundaries, acceptance criteria, and dependencies for Phases 10-12
  (revenue attribution, agency/CMS connectors, billing). Specified only;
  no code written, per the brief's explicit instruction.
- **Codex handoff**: `AGENTS.md` (new) — a self-contained operational
  reference (architecture, exact dev/test/lint/migration commands,
  security constraints, design conventions, implementation status) for
  an agent with no access to this conversation's history. `docs/HANDOFF.md`
  and this file both updated to point to it and to the new production/
  Customer Zero docs.

**Outstanding, unchanged**: live Google OAuth remains explicitly
unverified against real credentials — recorded, never claimed as tested,
in both `docs/GSC_OAUTH_REVIEW.md` (the Batch 2.1 engineering review) and
the new `docs/GOOGLE_OAUTH_SETUP.md` (the onboarding walkthrough).

---

## Batch 3 (Phases 7-9) — final status

All three phases implemented as genuine, tested vertical slices
covering every required category from CLAUDE.md's brief, with every
deliberately-deferred sub-item documented rather than silently skipped
or faked. See `docs/BATCH_3_IMPLEMENTATION.md` for the overview and the
per-phase docs it links for full detail.

| Phase | Status |
|---|---|
| 7 — Technical SEO Doctor | **Done, tested.** 21-rule registry across all 6 required categories, its own 11-state issue lifecycle (dedup/auto-resolve/reopen-on-recurrence), reach-weighted explainable health score. 18 tests. |
| 8 — Content & Internal Linking Intelligence | **Done, tested, performance-hardened.** Content gap detection (lexical containment, reuses Phase 3's text primitives), page-level content decay cause classification (reads a Phase 7 `TechnicalIssue` as cross-module evidence), internal link recommendations (three hard refusals: broken/excluded/already-linked). Cannibalisation reused from Phase 3, not rebuilt. A 1,850-page benchmark run found internal linking took 646.87s (exhaustive all-pairs re-tokenisation); fixed with an inverted token index, confirmed **9.12s on a rerun at the identical scale (71x)** — see "Performance" below. 18 + 3 new performance/correctness tests = 21. |
| 9 — Competitor/Geographic/AI Search Intelligence | **Done, tested.** Competitor monitoring reuses the crawler's SSRF-protected fetch path exactly; geographic entities are a recomputed view over Phase 3's `QueryCluster.geo_terms`; GEO/AEO readiness reuses Phase 7/8 evidence directly rather than new heuristics; AI visibility observations are user-supplied only, "Not measured" is a real empty state, never a fabricated zero. 16 tests. |

**Test totals (this session, confirmed by a fresh full run)**: **700
backend tests pass** (`--ignore=tests/test_concurrency_postgres.py`;
the 3 real-PostgreSQL concurrency tests from Batch 2.1 are unaffected by
this batch and were not re-run against a live database this session —
no code they cover changed), including 18 Phase 7 tests, 21 Phase 8
tests (18 original + 3 in the new `test_linking_performance.py`), 16
Phase 9 tests, and `test_end_to_end_lifecycle.py` extended with 6 new
Phase 7-9 steps (test_15-20) on the exact same London-excluding fixture
— 22 tests in that file total. Connector SDK (16 tests) and web (22
tests, 6 new pages) both still clean. Three new migrations, each
individually verified zero-drift and reconfirmed as part of a full
from-scratch 7-migration chain replay. `ruff check rankseo tests
scripts` clean.

### Performance: the Phase 8 internal-linking bottleneck, found and fixed this session

`scripts/benchmark_batch3.py` (new this session, reuses Batch 2.1's own
seeding path so results sit on an equivalent dataset) found a real
problem on its first run at 1,850 pages / 99,030 search rows:
`detect_internal_link_opportunities` took **646.87 seconds** because
`topic_similarity` rebuilt both pages' token sets from raw text on
*every single comparison* in an exhaustive all-pairs scan.

Fixed with an inverted token index (`content/graph.py::build_token_index`
/ `TokenIndex`): each page's tokens are computed exactly once, candidate
retrieval goes through token postings instead of a full scan, and —
because the similarity formula scores exactly 0.0 whenever two token
sets share nothing — restricting candidates to pages sharing at least
one token is **provably lossless**, not approximate, for the normal
path. `test_linking_performance.py::test_indexed_candidate_retrieval_is_lossless_versus_brute_force`
proves this directly against a brute-force reference implementation.
The one approximate step — pruning high-document-frequency tokens when
a destination's exact candidate set exceeds 300 pages — is measured on
an adversarial 350-page fixture built specifically to trigger it:
**precision 1.00, recall 1.00** against the brute-force reference on
that fixture (see the same test file; the numbers are reported, not
asserted as a general guarantee — a less favourable fixture could score
lower, which is exactly why this is documented as measured, not proven).

**Confirmed rerun at the identical 1,850-page scale after the fix**:
internal linking dropped from 646.87s to **9.12s (70.9x)**, producing
5,583 internal link recommendations (same order of output, now with a
deterministic tie-break fix also applied — the original set-based
candidate iteration could non-deterministically pick between
exactly-tied candidates, caught by the same lossless-comparison test and
fixed with a `(-similarity, page_id)` sort key). Technical audit (Phase
7): 0.31s / 1,863 issues. Content gap detection (Phase 8a): 0.07s.
Content decay (Phase 8b): 2.07s. Geographic/local-SEO/AEO sync (Phase
9): 0.48s. Competitive gap detection against 50 seeded snapshots: 0.04s.
Full results: `docs/benchmark-batch3-results.json`. A second data point
at 5,000 pages was also run this session — see
`docs/PERFORMANCE_BENCHMARKS.md`'s Batch 3 section for that result and
whether 10,000 pages was reached.

**Outstanding, unchanged from Batch 2.1**: live Google OAuth has never
been exercised against real credentials — explicitly recorded, never
claimed as tested. See `docs/GSC_OAUTH_REVIEW.md`.

---

## Batch 2.1 hardening (prior session) — final status

This session worked through the Batch 2.1 hardening brief's 8 items.
All 8 are closed out; this section records exactly what was verified,
honestly, including the one target (published versions) that fell
slightly short and why.

| # | Item | Status |
|---|---|---|
| 1 | Fix GitHub CI | **Done, verified green**. Root cause: the CI workflow installed `requirements.lock` + `ruff` but never `pytest` itself, so the API job failed in ~19s before any test ran. Fixed on both `feat/batch-2-phases-4-6` and `feat/batch-1-phases-1-3` (PR #1's branch); added a new `connector-sdk` CI job (never existed before). Confirmed via `gh run watch`: both PR #1 and PR #2 fully green across all jobs. |
| 2 | Learning feedback loop into Phase 4 generator | **Done, tested**. `experiments/learning.py::strategy_ranking_adjustment` (bounded ±5/100, confidence-gated) wired into `optimisation/recommendations.py::rank_candidates_with_learning`, extracted as its own testable function specifically so "hard validation always wins over any learned preference" is proven directly. 13 new tests, all passing, fully backward compatible (zero adjustment with no history). |
| 3 | Concurrent publishing safety | **Done, verified against real PostgreSQL.** `publish/deployment.py` now takes a site-wide `SELECT ... FOR UPDATE` lock (PostgreSQL only, same dialect check as `jobs.py`) before every publish/rollback/freeze-toggle, re-fetches and re-checks state under that lock, and uses deterministic idempotency keys with real unique constraints (new migration `fda55141f624`, zero drift). Real PostgreSQL concurrency tests (`test_concurrency_postgres.py`, 3 scenarios, two real threads/connections each, synchronised with a `threading.Barrier`, run against a real `docker compose up -d db`) **all 3 passed** (`3 passed in 313.52s`) once the barrier/join timeouts were raised to accommodate this session's memory-constrained host (~820MB–1.2GB free RAM throughout; earlier runs at shorter timeouts saw threads time out reaching their own sync point before any lock contention — host slowness, not a logic defect, confirmed by this clean pass once given enough headroom). See `docs/CONCURRENCY_HARDENING.md`. |
| 4 | Statistical engine audit | **Done, tested**. Added `assess_pretreatment_balance` (rejects a controlled-group comparison whose groups were never comparable before the change), cluster-robust/between-page variance for multi-page control groups (`evaluate_controlled_group(..., control_page_deltas=...)`, never understates uncertainty from pooling alone), a sequential-testing cap (`MAX_WINDOW_EXTENSIONS=2` — an experiment stuck at insufficient-evidence is concluded inconclusive and hidden to a human rather than re-tested forever), and explicit non-causal/suggestive-not-proof labelling on every result. 13 new tests in `test_statistics_audit.py`, all passing. |
| 5 | Performance benchmark rerun (1,000 pages / 50,000 rows / 5,000 candidates / 1,000 versions / 100 experiments) | **Done, confirmed.** Reran `scripts/benchmark_batch2.py --pages 1850 --queries 1300 --target-versions 1000 --target-experiments 100 --generation-pages 1850` as a persistently-logged background process. **Achieved: 1,862 pages, 99,030 search-query rows, 5,557 candidates, 931 published versions, 100 experiments** — 4 of 5 targets exceeded, versions reached 93.1% (explained honestly in `docs/PERFORMANCE_BENCHMARKS.md`: 0% publish-step failure rate; the gap is 919 of 1,850 recommendations ending in `failed` status upstream of publishing, from generating metadata directly without a backing opportunity on this fixture — a validation-pipeline behaviour, not a capacity ceiling). Also ran a separate connector-SDK rendering-overhead micro-benchmark, which caught and fixed a real O(n) lookup bug (900x: 12.16µs → 13.4ns/call) — see `docs/HANDOFF.md`. Full write-up in `docs/PERFORMANCE_BENCHMARKS.md`; raw JSON at `docs/benchmark-batch2-results.json`. |
| 6 | Harden scheduled jobs | **Done, tested**. Audited `jobs.py` against the full checklist (duplicate prevention, distributed locking, retries, missed-execution/worker-interruption recovery, idempotency, logging, stale detection, timezone correctness) — all already correct. Found and fixed two real gaps: `POST /optimisation/bulk` and the new `sweep-experiments` CLI command both enqueued jobs with **no idempotency key at all**, so a double-click or overlapping cron invocation could queue a duplicate job. Fixed both (deterministic, date-scoped key for the sweep). 3 new regression tests, all passing. Docker deployment instructions for the cron-driven sweep added to `docs/JOB_SCHEDULING.md`. |
| 7 | Google Search Console OAuth readiness | **Reviewed, no code changes needed**. Full review of `gsc/oauth.py` and its 32 existing tests against the brief's checklist (token handling, property permissions, state, refresh, encryption, reconnect/disconnect) — all already correct and already tested. Live OAuth remains explicitly, honestly unverified (no real Google Cloud credentials in this environment) — recorded, not claimed. See `docs/GSC_OAUTH_REVIEW.md`. |
| 8 | Final regression assessment, docs, commit, PR update | **Done.** Full Phase 1-6 lifecycle (`test_end_to_end_lifecycle.py`) reconfirmed passing, including the two dedicated London-exclusion/virtual-office-Bangalore fixture tests (`-k "london or exclu"`, 2 passed). Full backend suite (648 tests, excluding the Postgres-only file), the 3 real-PostgreSQL concurrency tests, 16 SDK tests, 22 web tests — all passing in this final pass. `ruff check rankseo tests` clean (the CI-scoped command; `alembic/` itself is out of CI's lint scope and was not touched). Migration drift check (`alembic upgrade head` + `revision --autogenerate`, matching CI's exact method) reconfirmed zero drift. `docs/HANDOFF.md` and this file updated; final commit pushed; PR #2 updated with the actual final results below. |

**Test totals (final)**: 648 backend tests + 3 real-PostgreSQL concurrency tests + 16 connector-SDK tests + 22 web-frontend tests = **689 tests, all passing**. Ruff clean, zero Alembic migration drift across four migrations total (three from Batch 2, one new in Batch 2.1: `fda55141f624`).

**Outstanding, by design, not an oversight**: live Google OAuth has still never been exercised against a real Google Cloud project and a real verified Search Console property — no live credentials exist in this environment, and this was never claimed otherwise (see `docs/GSC_OAUTH_REVIEW.md` and item 7 above). This is the one genuine external dependency carried forward; everything else in items 1-8 was verified directly in this session. Batch 3 (Phases 7-9) has not been started.

---

## Batch 2 (Phases 4-6), completed prior session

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
| 2 | Phase 4 — Adaptive metadata engine | **Done** (backend + UI), see below |
| 2 | Phase 5 — Publishing connector | **Done** (backend + SDK + UI), see below |
| 2 | Phase 6 — Experimentation & learning | **Done** (backend + UI), see below |

## Batch 2 — Phase 6 (this session)

**What was built**: `rankseo/experiments/` — `metrics.py` (aggregates real
`search_page_daily` data over a date window using the identical
impression-weighted CTR/position rule Phase 3/4 already use);
`statistics.py` (a plain two-proportion z-test, `math.erf` only, no
SciPy/NumPy dependency, with every threshold a documented engineering
default); `contamination.py` (a position-shift heuristic and a check that
no control-group page itself changed during the observation window, either
of which forces `experiment_compromised` regardless of the numbers);
`experiments.py` (experiment creation, deriving baseline/observation
windows from the metadata version's actual `deployed_at`); `engine.py`
(orchestrates window-completeness → metrics → contamination → decision →
learning update → adaptive action); `actions.py` (maps a decision to
retain/restore/extend/regenerate/investigate/pause, reusing Phase 5's exact
double opt-in for automatic application, plus a churn guard that forces
`pause` after 3 consecutive non-improved outcomes on the same page);
`learning.py` (a per-site, never-cross-tenant knowledge base with neutral
defaults when sparse). 4 new tables + 1 clean migration (`3951dadb17f5`,
verified zero-drift). A new `/sites/{id}/experiments` + `/sites/{id}/learning`
API surface, a new `experiment_sweep` background job, and a new
`sweep-experiments` CLI command meant to be driven by host cron (consistent
with Batch 1's documented no-in-process-beat-scheduler decision). Two new
screens, `/experiments` and `/learning`, both promoted from "Planned" to
real, following the existing design system.

**The 8 named deterministic test scenarios the build contract asks for**
are implemented as real, passing unit tests
(`test_experimentation_engine.py::TestEightScenarios`): genuine
improvement, decline, no effect, low sample, **seasonal interference**
(the scenario that demonstrates *why* the controlled-group mode exists: a
single-page-observational read of a shared site-wide lift says "improved";
the controlled-group read of the identical data, with a matched control
group showing the same lift, correctly nets it out to "no meaningful
difference"), ranking/position changes (caught by contamination detection,
overriding what the raw CTR numbers alone would say), incomplete/missing
data, and control-group contamination. None of these — or any other
synthetic/deterministic test in this suite — is ever presented as proof of
a real-world search outcome; see docs/EXPERIMENTATION_ENGINE.md.

**Tests**: 26 new backend tests covering the 8 scenarios, the
position-shift and control-contamination overrides, window-completeness
and window-extension behaviour, the full improved→retain and
declined→restore lifecycles (both with and without automation authorised),
the guarantee that a compromised run never counts as clean evidence either
way, per-site learning isolation, the churn guard, and the full
create→evaluate→list API/tenancy journey (role checks, cross-tenant 404s).
**Totals after Phase 6: 603 backend tests pass**, ruff clean, 0 migration
drift, `npx tsc --noEmit` clean, `npx vitest run` 22/22 (web), `next build`
succeeds for all 15 routes including `/experiments` and `/learning`.

**Two real bugs found while writing these tests** (not test-script bugs):
(1) `Experiment`-dependent cross-session queries needed `MetadataVersion
.deployed_at` (a `datetime`) compared against `Experiment.observation_start`
(a `date`) in `contamination.py` — the same naive/aware-style mismatch
class as a Phase 4 bug from the previous session — fixed by converting to a
UTC-aware `datetime` before the comparison. (2) None of the actual engine
logic needed a second fix; the only other failures found while testing were
genuine test-fixture bugs (a hardcoded workspace slug colliding across two
sites seeded in the same test, and an API-registered site using a
`.rankseo.test` hostname that the Phase 1 "fixture origins need a demo
workspace" guard correctly rejected) — both fixed in the test file, not the
implementation.

**Not built in this batch, by design**: the Phase 4 generator does not yet
consult the learning engine's `preference_score` (the accessor exists and
is tested; wiring it into Phase 4's already-tested strategy-priority logic
is deferred to avoid regressing committed, passing code under this batch's
time budget — see docs/LEARNING_ENGINE.md); there is no in-process beat
scheduler (cron-driven by design, consistent with Batch 1's architecture).

## Batch 2 — Phase 5 (previous session)

**What was built**: `rankseo/publish/` (Ed25519 `signing.py` reusing the
existing `cryptography` dependency — no new package; `manifests.py`
building a full-state-snapshot manifest per site; `policy.py`, the three
deployment modes with Monitor Only as the hard, unconditional default for
every new site; `deployment.py` orchestrating publish/rollback/disable, all
through `evaluate_policy`; `verification.py` reusing the crawler's
SSRF-hardened `safe_fetch`/`extract_page` directly). 7 new tables + 1 clean
migration (`fb462114b224`, verified zero-drift). 20 new API routes split
across an admin surface (owner/editor-gated, same tenancy pattern as every
other router) and a connector-facing surface that takes **no `site_id`
parameter at all** — the site is resolved exclusively from which scoped
bearer credential authenticated the request, which is what makes
cross-tenant manifest access structurally impossible rather than merely
checked. A real, independently-tested TypeScript SDK
(`packages/connector-sdk`, `@rankseo/connector-sdk`) with its own Ed25519
verification (Node's built-in `crypto`, zero third-party crypto
dependency), replay protection, and an offline-first local cache, plus an
example Next.js `generateMetadata` integration showing a genuine
server-side override (not client-side `document.title` rewriting, which
would be indistinguishable from cloaking). A `/publishing` dashboard
(connector status, signing key + rotation, scoped credentials shown once,
policy editor, version history with per-row rollback/verify, connector
activity log).

One real state-machine bug found and fixed while writing the Phase 5
tests: the Phase 4 lifecycle only allowed the `rollback` transition from
`measuring` (an experiment-observation state Phase 6 hasn't built yet), so
a same-session "publish then immediately roll back" was impossible. Added
`published -> rollback` as a second, independent path, documented in
`rankseo/optimisation/recommendations.py`.

**Tests**: 33 new backend tests (`test_publishing_connector.py`) covering
signing/manifest round-trips with tamper detection, every policy rule
(monitor-only default, protected paths, quality floor, emergency freeze,
rate limits, minimum interval), publish/rollback including "restore the
previous version" vs. "remove the override and fall back to native
metadata", deployment verification against a mocked-but-real HTTP fetch
(including a simulated site-offline case that must not crash), and the
full connector-facing HTTP contract: missing/wrong-scope/revoked/expired
credentials, **the cross-tenant isolation test**
(`test_cross_tenant_credential_can_only_ever_see_its_own_site` — two
sites' credentials, confirmed each can only ever fetch its own manifest),
and a full API-level approve-to-publish-to-SDK-fetch-to-rollback journey.
16 new SDK tests (`packages/connector-sdk`, vitest) including **two
cross-language fixtures**: a payload canonicalised and a manifest signed
by the real Python backend, verified byte-for-byte and signature-valid by
the independent TypeScript implementation — this is a genuine interop
check, not a self-consistency one.

**Totals after Phase 5**: 577 backend tests pass (544 + 33), ruff clean, 0
migration drift, `npx tsc --noEmit` clean (web + SDK), `npx vitest run`
22/22 (web) + 16/16 (SDK), 0 npm audit vulnerabilities (SDK), `next build`
succeeds for all 13 routes including the new `/publishing` page.

**Known limitation** (documented in `docs/PUBLISHING_SECURITY.md`): the
rate-limit/interval checks run inside the request's own DB transaction, not
behind a row-level lock; a true sub-second concurrent-publish race on the
same page is not formally excluded in this batch. Recorded for Batch 3, not
silently assumed away.

**Not built in this batch, by design**: WordPress/Shopify connector
adapters (the manifest contract itself is adapter-agnostic HTTP + Ed25519,
but only the Next.js/Node SSR example is wired up); a distributed rate
limiter (consistent with the no-Redis/no-microservice-sprawl constraint).

## Batch 2 — Phase 4 (previous session)

**Branch**: `feat/batch-2-phases-4-6`, created from `feat/batch-1-phases-1-3`
(not from `main`, which is still just the original `CLAUDE.md`).

**Baseline before starting**: 491 backend tests passed, ruff clean, zero
migration drift (re-verified at the start of this session before any new
code was written, per the Step 0 audit instruction).

**What was built**: `rankseo/optimisation/` (profile, generator, validation,
scoring, recommendations), 6 new tables + 1 clean Alembic migration
(`b9837c5c585e`, verified zero-drift), 11 new API routes
(`rankseo/api/optimisation.py`), the `metadata_generation` background job, and
a full `/optimisation` screen (overview, recommendation review drawer with
approximate desktop/mobile SERP previews, bulk-generation dialog, read-only
business-rules view). Full design in `docs/METADATA_ENGINE.md`.

**Tests added this session**: 29 pure-unit tests
(`test_metadata_engine.py` — generator diversity, every hard-validation rule
including the London case, scoring renormalisation) + 24 database/API tests
(`test_optimisation_engine.py` — generation against the real seeded demo
fixtures, the full state machine including invalid-transition and
terminal-state refusal, revalidation-after-business-change, bulk-target
resolution, the background job via `drain()`, and cross-tenant IDOR checks
mirroring Batch 1's pattern). **Total: 544 backend tests pass**, ruff clean,
`npx tsc --noEmit` clean, `npx vitest run` 22/22, `next build` succeeds for
all 12 routes (`/optimisation` added).

**The critical acceptance test**: `test_no_generated_recommendation_ever_mentions_london`
generates real recommendations for every accepted opportunity on the seeded
UK accommodation fixture (the same fixture where London has the highest
observed demand on the site) and asserts the word "london" appears in zero
generated candidates. A second test (`test_a_london_candidate_would_be_hard_rejected_if_ever_produced`)
confirms the backstop still works even if a future change caused a
London-naming draft to be generated in the first place.

**Two real bugs found and fixed while testing** (not just test-script bugs):
1. `profile.py` compared a timezone-aware `last_crawled_at` against a naive
   `datetime.combine(...)` for a page with search data but no crawl yet —
   crashed with `TypeError: can't compare offset-naive and offset-aware
   datetimes`. Fixed by making the comparison UTC-aware throughout.
2. The state machine had no `approved → failed` transition, so
   `revalidate_before_publish` (required by the build contract: "If page
   content or business facts change after approval, revalidate... before
   publication") would itself have raised `TransitionError` the first time a
   revalidation failed on a recommendation that was approved but not yet
   scheduled. Added the missing transition.

**One design bug found via a written test and fixed in the generator
itself**: the original cap-to-5-candidates logic walked strategies in
declaration order and silently dropped anything past the 5th without
recording why, and two strategies with the same title but different
descriptions could both survive (identical titles defeat diversity even
when descriptions differ). Fixed with priority-ordered selection (verified
offer > CTR opportunity > geographic > ... > brand-led) plus an explicit
title-identity check, both now covered by dedicated tests.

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

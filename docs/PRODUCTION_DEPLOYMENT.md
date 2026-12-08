# Production deployment

For a single, modest Ubuntu VPS running RankSEO alongside other
applications — this VPS already hosts **Workspace by Emlen**, **Accom
by Emlen**, the **Sponsor a Salah CRM**, and the accommodation listing
website — using Docker and Caddy. This is the operational counterpart
to `docs/architecture.md`; read that first if you need the system
design rationale rather than the deployment steps.

**Do not run any command in this document against the real server
until its own resource assessment (§0) has actually been run there and
reviewed, and until deployment has been explicitly authorised.** Every
command below is a prepared, exact command for someone with real SSH
access to run deliberately — this document does not execute any of
them itself.

**Update, local validation session**: `apps/api/Dockerfile` and
`apps/web/Dockerfile` — the exact two Dockerfiles this production
compose file builds — were genuinely built and run end-to-end for the
first time this session, locally, against a real PostgreSQL container
(not this VPS; nothing here was deployed anywhere). Three real defects
were found and fixed (a missing `apps/web/public/` directory breaking
the web image build entirely; every Python import failing at runtime
because `pip install --user`'s files under `/root/.local` were
unreadable by the non-root runtime user; and the same-origin API proxy
silently pointing at the wrong host in every container because
`RANKSEO_API_ORIGIN` must be set at **build** time, not just container
`environment:`, for `next.config.ts`'s `rewrites()` to pick it up).
`compose.yaml`'s `web` service now passes `build.args:
RANKSEO_API_ORIGIN` for exactly this reason — this production file's
own `web` service already does too. See `docs/BUILD_STATUS.md`'s tenth
session for the full list and exactly how each was found.

**Update, eleventh session**: this production compose file's own
container builds *were* actually run this session, end to end, in an
isolated local project (`-p rankseo-prodtest`, a temporary local-only
`.env` override to avoid the real domain/SSL/port requirements — never
run against the real VPS). Found and fixed one further real defect:
the internal `web`→`api` proxy call's `Host` header is always `api`
(the literal Docker Compose service name, port stripped by Starlette's
`TrustedHostMiddleware`), never the public domain, so
`RANKSEO_TRUSTED_HOSTS` set to the public domain alone breaks every
dashboard page load with `400 Invalid host header`. Fixed at the code
level (`Settings._always_trust_the_internal_api_hostname` in
`apps/api/rankseo/config.py` auto-appends `api` unless a wildcard is
already present), so this is no longer operator-dependent — the
`RANKSEO_TRUSTED_HOSTS` example below works either way. All 4
containers reported healthy; migrations, authentication (`Secure`
cookies), worker job execution, persistence across a full restart,
documented resource limits, and backup/restore (via this file's own
`--profile backup` service) were all verified against the real images.
See `docs/BUILD_STATUS.md`'s eleventh session for the complete list.

## 0. Server resource assessment (run this on the real VPS first)

Before touching anything, confirm the server actually has headroom for
RankSEO's roughly 4.5 vCPU-equivalent / 4.5GB memory ceiling (§8) on
top of whatever Workspace, Accom, Sponsor a Salah, and the listing site
are already using. This is a read-only reconnaissance step — nothing
here starts, stops, or changes any existing container or service:

```bash
# Overall CPU/memory headroom
nproc --all
free -h
uptime                       # load average, for a feel of current pressure

# Disk: RankSEO's own volumes (Postgres data + backups) need real,
# monitored headroom - a modest VPS running out of disk is the single
# most common way a database silently corrupts or a backup job fails
df -h /
df -h /var/lib/docker        # if Docker's data-root lives in a separate mount

# What Docker itself already knows is running, and what it's using
# right now - compare against the limits in infra/docker-compose.prod.yml
# before assuming there's room for four more containers plus Postgres
docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}'
docker stats --no-stream
docker system df             # images/volumes/build-cache disk usage

# Existing Postgres instances (if Workspace/Accom/Sponsor a Salah CRM
# run their own) - confirms RankSEO's own `db` container won't collide
# on a host port, and that a second Postgres instance's memory isn't
# already accounted for in `free -h` above
docker ps --filter "ancestor=postgres" --format '{{.Names}}: {{.Ports}}'

# Which process/container (if any) already holds 80/443 - confirms the
# "existing shared Caddy" assumption in §3a before relying on it
sudo ss -tlnp | grep -E ':80|:443'
docker ps --filter "publish=80" --filter "publish=443"
```

Review the actual numbers against RankSEO's documented ceiling (§8)
before proceeding to §1. If the VPS is already tight on CPU/memory/disk,
reduce the `deploy.resources.limits` values in
`infra/docker-compose.prod.yml` accordingly rather than deploying at the
defaults and hoping — those defaults were sized for "a modest VPS with
nothing else on it," which this VPS explicitly is not.

## 1. Repository state

PRs #1-4 (Phases 1-3, Phases 4-6 + Batch 2.1 hardening, Phases 7-9, and
the production-readiness/handoff branch) are all merged into `main` as
of the Batch 4 session. `main` is the deploy branch. Phases 10-12
(revenue intelligence, agency platform + WordPress/Shopify connectors,
billing/admin/privacy) were developed afterward on
`feat/batch-4-phases-10-12`, stacked on `main` at the point of merge —
**check its own PR's status before assuming it is merged too**; this
document describes deploying whichever of `main` or that branch is
actually current when you read this, not a fixed historical state.
Every Alembic migration from Phase 1 through Phase 12 forms one single
linear chain with zero autogenerate drift, verified by a full
from-scratch replay at each phase gate (see `docs/BUILD_STATUS.md`).

## 2. What actually needs to run

Inspect-before-you-deploy, not assume: this project does **not** use
Celery or Redis (a deliberate, documented deviation from CLAUDE.md's
suggested baseline — see `docs/architecture.md`'s "Deviation from the
suggested baseline" section). The real runtime is:

- **PostgreSQL** (required in production; the app refuses to start
  against SQLite when `RANKSEO_ENV=production`).
- **`api`** — the FastAPI app (`uvicorn rankseo.app:app`).
- **`worker`** — the exact same image, different command
  (`python -m rankseo.worker`), a long-lived process that polls the
  `job_runs` table and executes queued crawls/syncs/opportunity runs/
  metadata generation/technical audits/content intelligence/geo-AEO
  syncs/competitor monitoring.
- **`web`** — the Next.js dashboard, server-rendered, same-origin
  proxy to the API (see `apps/web/next.config.ts`'s `rewrites()`).
- **No Caddy container in this stack.** This VPS already runs a shared
  Caddy instance in front of other production applications; RankSEO
  does not start a second one. See §3a, "Reusing the existing shared
  Caddy ingress," before going live.
- Two **cron-triggered one-shot jobs** (`experiment-sweep`, `backup`),
  never long-running services — see §4 and §5.

No Redis, no message broker, no vector database, no Kubernetes. This is
intentionally a small number of containers for a modest VPS, per
CLAUDE.md's own constraint.

## 3. First deployment

```bash
# On the VPS, as a non-root user with docker permission:
sudo mkdir -p /opt/rankseo && sudo chown "$USER" /opt/rankseo
cd /opt/rankseo
git clone https://github.com/dev-ahmed01/RankSEO.git .
git checkout main   # only after the merges in §1 are actually done

cp apps/api/.env.example apps/api/.env
chmod 600 apps/api/.env
```

Edit `apps/api/.env` — every value marked "CHANGE THIS" in the file
itself, plus these production-only additions the compose file needs
that are **not** in `.env.example` (that file is development-focused
and defaults to SQLite):

```bash
# Added for production - not in .env.example, which is SQLite-only
RANKSEO_ENV=production
RANKSEO_DATABASE_URL=postgresql+psycopg://rankseo:<strong-generated-password>@db:5432/rankseo
POSTGRES_PASSWORD=<the-same-strong-generated-password>
PGPASSWORD=<the-same-strong-generated-password>   # pg_dump/pg_restore/psql read this name, not POSTGRES_PASSWORD
RANKSEO_COOKIE_SECURE=true
RANKSEO_ALLOWED_ORIGINS=https://rankseo.example.com
# "api" is NOT optional or a typo - confirmed by actually running this
# production configuration end to end. web's same-origin proxy makes
# its request to the api container as http://api:8000/..., so the
# Host header Starlette's TrustedHostMiddleware sees for every
# internal web->api call is "api" (the literal Docker Compose service
# name, port stripped by the middleware before comparison) - never the
# public domain. Without "api" here, every single dashboard page load
# fails with "Invalid host header" in a real deployment, since the
# public domain alone only covers the external Caddy->web hop, not the
# internal web->api one.
RANKSEO_TRUSTED_HOSTS=rankseo.example.com,api
```

Generate the other required secrets exactly as `.env.example` instructs
(`RANKSEO_SECRET_KEY`, `RANKSEO_TOKEN_ENCRYPTION_KEY`). Then:

```bash
docker compose -f infra/docker-compose.prod.yml up -d --build
docker compose -f infra/docker-compose.prod.yml ps   # confirm all healthy

# First run only - create the first owner account:
docker compose -f infra/docker-compose.prod.yml exec api \
    python -m rankseo.cli create-owner --email you@example.com --workspace "Your company"
```

At this point `web` is listening on `127.0.0.1:3101` (loopback only,
confirmed by `curl -I http://127.0.0.1:3101/` returning `200` from
inside the VPS) but is **not yet reachable from the internet** - that
is deliberate. Complete §3a next.

### 3a. Reusing the existing shared Caddy ingress

CLAUDE.md is explicit: "Reuse the existing shared Caddy ingress. Do not
bind a second public Caddy instance to ports 80 and 443." This
development session has no access to the real VPS, so it cannot
inspect how that existing Caddy is actually deployed - `infra/Caddyfile`
in this repo is a **snippet to add to that existing config**, not a
file RankSEO's own compose loads (there is no `caddy` service in
`infra/docker-compose.prod.yml`). Before going live:

1. Find the existing Caddy's config file or Caddyfile-equivalent on the
   real server, and find out whether it runs directly on the host or
   inside its own Docker container - this changes which of the two
   options in `infra/Caddyfile`'s trailing comment applies (loopback
   `reverse_proxy 127.0.0.1:3101` if it runs on the host; joining
   RankSEO's `web` service to that Caddy's own Docker network and
   proxying to `web:3000` by Docker DNS name if it runs in a container).
2. Add the block, substituting the real domain for
   `rankseo.example.com`.
3. Reload (not restart) the existing Caddy so other applications it
   already serves are not interrupted.

Verify before calling it done: `curl -I https://your-real-domain.com/`
(expect `200` from the sign-in page), `docker compose -f infra/docker-compose.prod.yml exec api python -m rankseo.cli check-config`
(every production fail-closed check passes).

## 4. Scheduled jobs

The `worker` container already drains everything *enqueued* through the
API (crawls, syncs, opportunity runs, metadata generation, technical
audits, content intelligence, geo/AEO sync, competitor monitoring) with
no extra scheduling — a human or an automated trigger just has to
enqueue the job once (the dashboard's "Run audit" / "Run now" / "Sync
now" buttons do exactly this).

The one thing nothing triggers on its own schedule is `sweep-experiments`
(deliberately cron-driven, not an in-process beat scheduler — see
`docs/EXPERIMENTATION_ENGINE.md`):

```cron
# /etc/cron.d/rankseo-experiment-sweep
0 3 * * * root cd /opt/rankseo && docker compose -f infra/docker-compose.prod.yml --profile sweep run --rm experiment-sweep >> /var/log/rankseo-sweep.log 2>&1
```

The idempotency key on this job (`experiment_sweep:{site_id}:{date}`)
makes a second, overlapping invocation on the same day a safe no-op, not
a duplicate sweep — see `docs/JOB_SCHEDULING.md`.

**Known gap, not hidden**: Phases 7-9's own recurring work (technical
audits, content intelligence, geographic/AEO sync, competitor
monitoring) has no equivalent cron-driven sweep command yet — each
currently runs only when manually triggered via the dashboard or API.
For Customer Zero's Monitor Only phase this is actually fine (a human
reviewing before each run is the point), but before relying on these
running unattended, add a small CLI command following
`cmd_sweep_experiments`'s exact pattern in `rankseo/cli.py`. Tracked in
`docs/FEATURE_COMPLETENESS.md`.

## 5. Backups and restore

```cron
# /etc/cron.d/rankseo-backup
0 2 * * * root cd /opt/rankseo && docker compose -f infra/docker-compose.prod.yml --profile backup run --rm backup >> /var/log/rankseo-backup.log 2>&1
```

`infra/backup.sh` takes one `pg_dump --format=custom` backup into the
`rankseo-backups` named volume and prunes anything older than
`RANKSEO_BACKUP_RETENTION_DAYS` (default 14). Copy backups off the VPS
periodically (`docker cp`, `rsync`, or a volume-mounted object-storage
sync) — a backup that only ever lives on the same disk as the database
it backs up does not protect against disk failure.

**Restore** (`infra/restore.sh`) is deliberately destructive and
interactive (requires typing `yes`) — see the script's own header
comment for exact usage. Test the restore procedure on a disposable
VPS/container before you ever need it for real; an untested restore
procedure is not a backup strategy.

**Migrations after a restore**: a restored backup is only as current as
the moment it was taken. Run `docker compose -f infra/docker-compose.prod.yml run --rm migrate`
immediately after any restore to bring the schema up to the currently
deployed code's expectations.

## 6. Rollback procedure (application code, not data)

1. `git checkout <previous-known-good-tag-or-commit>` in `/opt/rankseo`.
2. `docker compose -f infra/docker-compose.prod.yml up -d --build` —
   rebuilds `api`/`worker`/`web` from the rolled-back source.
3. **Do not run `migrate` backwards.** Alembic migrations in this
   project are additive (new tables/nullable columns); rolling the
   application code back while leaving the schema at its newer version
   is safe because older code simply never queries the newer
   tables/columns. If a future migration is ever destructive (a column
   drop, a type change), that migration's own commit must document a
   tested `downgrade()` path before it can be rolled back this casually
   — none of Phases 1-9's migrations are destructive.
4. Published metadata/manifests: a bad publish is reversed at the
   application layer, not by infrastructure rollback — use the
   Publishing dashboard's rollback action (Phase 5), which issues a new,
   higher-versioned manifest restoring the prior content. See
   `docs/PUBLISHING_SECURITY.md`.

## 7. Structured logging and monitoring

Every container logs JSON-ish structured lines to stdout/stderr
(`logging.*` calls throughout `rankseo/`); `infra/docker-compose.prod.yml`
caps each container's log file at 10MB × 5 files
(`json-file` driver) so logs can't silently fill the disk on a modest
VPS. For anything beyond `docker compose logs` / `journalctl -u docker`,
ship these to an existing log aggregator you already run elsewhere
(Loki, a hosted log service, even a cron'd `docker compose logs --since` 
to a rotated file) — this project deliberately does not bundle a
logging stack of its own, consistent with "no microservice sprawl."

**Health checks already exist and are wired into Docker's own
`healthcheck:`** for every service (`GET /api/v1/health`, which checks
real DB connectivity, not just process liveness; `GET /api/v1/health/live`
for a lighter liveness-only check; the web container's own healthcheck
hits `/sign-in`). `docker compose ps` shows health status directly;
point an external uptime monitor (UptimeRobot, a cron'd curl + alert,
whatever you already use) at `https://your-domain/api/v1/health`
for the one check that actually confirms the database connection is
alive, not just that a process is running.

## 8. Coexisting with other applications on the same VPS

This VPS's actual existing tenants, as given: Workspace by Emlen, Accom
by Emlen, the Sponsor a Salah CRM, and the accommodation listing
website. This session has no access to inspect any of their real
configurations, so the points below are the general guarantees
RankSEO's own stack provides regardless of what those four specifically
do — confirm there's no unexpected conflict with each individually
using §0's commands before the first `docker compose up`.

- RankSEO publishes no container on 80/443 at all - see §3a. The
  existing shared Caddy already on this VPS owns those ports for every
  application it serves, RankSEO included; do not run a second process
  or container trying to bind them.
- `rankseo-internal`'s Docker network is isolated by Compose's own
  per-project network namespacing; no accidental port collisions with
  another Compose project's internal network.
- Postgres publishes no host port at all here — if another application
  also needs its own Postgres, run a second, separate `db` container
  (or a separate named database inside one shared instance) rather than
  sharing RankSEO's; this project's own backup/restore tooling assumes
  it owns its database exclusively.
- Resource limits (`deploy.resources.limits` in the compose file) are
  set conservatively (roughly 4.5 vCPU-equivalent and 4.5GB memory
  ceiling across all RankSEO containers combined) specifically so a
  modest VPS still has headroom for whatever else runs alongside it —
  tune these down further if the VPS is smaller, or up if RankSEO is the
  only tenant.

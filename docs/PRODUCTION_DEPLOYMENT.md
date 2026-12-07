# Production deployment

For a single, modest Ubuntu VPS running RankSEO alongside other
applications, using Docker and Caddy. This is the operational
counterpart to `docs/architecture.md`; read that first if you need the
system design rationale rather than the deployment steps.

## 1. Repository state and the merge sequence (do this first, carefully)

Three pull requests are open, each stacked on the last, all currently
**mergeable** and **CI-green** as of this writing (verified with
`gh pr list` and `gh pr checks` — re-verify before actually merging,
since this can go stale):

| PR | Branch | Base | Phases | CI |
|---|---|---|---|---|
| [#1](https://github.com/dev-ahmed01/RankSEO/pull/1) | `feat/batch-1-phases-1-3` | `main` | 1-3 (platform, crawling, search data, opportunities) | ✅ |
| [#2](https://github.com/dev-ahmed01/RankSEO/pull/2) | `feat/batch-2-phases-4-6` | `feat/batch-1-phases-1-3` | 4-6 (metadata, publishing, experiments/learning) + Batch 2.1 hardening | ✅ |
| [#3](https://github.com/dev-ahmed01/RankSEO/pull/3) | `feat/batch-3-phases-7-9` | `feat/batch-2-phases-4-6` | 7-9 (technical SEO, content/linking, competitor/geo/AI search) | ✅ |

Every Alembic migration across all three PRs forms **one single linear
chain** (`074d6422ae1f` → ... → the Phase 9 migration) — there is no
branching or merge-conflict risk in the migration history itself, and a
full from-scratch replay of the entire chain has been verified
zero-drift as of PR #3's last commit.

**None of these PRs has been merged.** This document does not merge
them — that requires your explicit authorisation. The safe sequence,
when you give it:

1. **Merge #1 into `main`.** A fast-forward or a merge commit both work
   (GitHub's default). After this, `main` has Phases 1-3.
2. **Re-target #2 to `main`** (GitHub does this automatically if you
   delete `feat/batch-1-phases-1-3` after step 1; otherwise edit the
   PR's base branch manually) and **re-run CI** on the retargeted diff
   before merging — the diff GitHub shows should now be exactly Phases
   4-6 + Batch 2.1 against the new `main`, with no unexpected changes.
   Merge once green.
3. **Re-target #3 to `main`** the same way, re-run CI, merge once green.
4. After all three are merged, run the full regression one more time
   directly on `main` (`pytest`, `tsc --noEmit`, `vitest run`,
   `next build`, the Alembic drift check) before considering `main`
   deployable — this is the one point where a rebasing mistake in steps
   2-3 could have silently introduced a conflict CI's per-branch runs
   never saw together.

Do not skip the "re-run CI after re-targeting" step: each PR's own CI
run only ever tested that branch against *its own* base at the time it
ran, not against what `main` will actually look like once the prior PR
is merged into it.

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
- **Caddy** — reverse proxy + automatic TLS, the only internet-facing
  container.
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
RANKSEO_TRUSTED_HOSTS=rankseo.example.com
```

Generate the other required secrets exactly as `.env.example` instructs
(`RANKSEO_SECRET_KEY`, `RANKSEO_TOKEN_ENCRYPTION_KEY`). Then:

```bash
# Replace the placeholder domain in infra/Caddyfile first.
sed -i 's/rankseo.example.com/your-real-domain.com/' infra/Caddyfile

docker compose -f infra/docker-compose.prod.yml up -d --build
docker compose -f infra/docker-compose.prod.yml ps   # confirm all healthy

# First run only - create the first owner account:
docker compose -f infra/docker-compose.prod.yml exec api \
    python -m rankseo.cli create-owner --email you@example.com --workspace "Your company"
```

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

- Caddy is the only container publishing 80/443. If another application
  on the same VPS also wants to own those ports, run a single shared
  Caddy instance (or any reverse proxy) in front of both, each with its
  own domain/subdomain block — do not run two processes both trying to
  bind 80/443 on the host.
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

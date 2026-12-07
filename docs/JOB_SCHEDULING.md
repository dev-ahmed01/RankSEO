# Scheduled job hardening (Batch 2.1)

Source of truth: `apps/api/rankseo/jobs.py` (the queue/worker itself,
unchanged in design — Batch 1's documented decision to use a
database-backed queue instead of Celery/Redis stands, per the hardening
brief's explicit instruction not to introduce a new scheduler service).
This document is the audit of that queue against the brief's checklist,
plus the two real gaps it found and fixed in the jobs Batch 2 added.

## What was already solid (verified, not changed)

| Requirement | Mechanism |
|---|---|
| Duplicate execution prevention | `enqueue(..., idempotency_key=...)`: a second enqueue with the same key raises `DuplicateJobError` while the first is still queued/running (`JobRun.idempotency_key` unique column) |
| Distributed locking | `_claim_next` uses `SELECT ... FOR UPDATE SKIP LOCKED` on PostgreSQL (the same dialect check used throughout Batch 2.1's publishing locks) |
| Job retries | `_finish_failure`: exponential backoff with jitter (`min(300, 2**attempts) * (0.5 + random())`), up to `max_attempts` |
| Missed execution recovery | `_claim_next` picks up any job with `run_after <= now()` regardless of how late a worker gets to it — nothing is lost, it just runs late |
| Worker interruption recovery | A `RUNNING` job whose `heartbeat_at` has gone stale (`job_stale_seconds`) is reclaimed by the next worker that polls, exactly like a freshly-queued one |
| Idempotency | Same mechanism as duplicate prevention above |
| Execution logging | Every `JobRun` row *is* the log: `attempts`, `status`, `error` (last 4000 chars + traceback), `progress`/`progress_message`, `started_at`/`finished_at`/`heartbeat_at`; `log.info`/`log.exception` additionally write to the process log |
| Stale job detection | Same `heartbeat_at`-based reclaim above |
| Scheduling timezone correctness | Every timestamp column uses the custom `UTCDateTime` type (`db.py`), and `utcnow()` is the single source of "now" throughout — there is no naive/local-time timestamp anywhere in the job queue to get a timezone wrong |

## Two real gaps found and fixed

Both were in **call sites**, not in the queue primitives above — the
primitives were already correct, but two Batch 2 jobs never actually used
the idempotency mechanism available to them.

1. **`POST /sites/{id}/optimisation/bulk` (Phase 4) had no idempotency
   key at all.** A double-click or a retried HTTP request would silently
   queue a second, fully independent bulk metadata-generation job for the
   same site rather than being refused — the `except DuplicateJobError`
   handler already in the route was dead code, since nothing ever
   triggered it. Fixed by adding `idempotency_key=f"metadata_generation:{site_id}"`.
   Regression test: `test_bulk_generate_twice_in_a_row_is_refused_not_double_queued`.
2. **`sweep-experiments` (Phase 6, added in this batch) had the same gap.**
   An overlapping or re-fired cron invocation (a slow previous run still
   finishing, an operator running the command twice by hand, a
   misconfigured schedule) could queue a second concurrent
   `experiment_sweep` job for the same site. Fixed with a
   deterministic, date-scoped key: `idempotency_key=f"experiment_sweep:{site_id}:{today_utc_date}"`
   — at most one sweep per site per UTC calendar day, regardless of how
   many times the command runs. Regression test:
   `test_sweep_experiments_cli_is_idempotent_within_the_same_day`.

Every *other* job-enqueueing call site in the codebase
(`site_crawl`, `gsc_sync`, `opportunity_run`, `csv_import`, `site_verify`,
all from Batch 1) already passed a deterministic idempotency key — this
was specifically a Batch 2 gap, now closed consistently with the
established pattern.

## Deployment: running scheduled jobs through Docker

`compose.yaml` already runs one long-lived `worker` service
(`python -m rankseo.worker`) that continuously polls and executes queued
jobs — this handles everything *enqueued* by the API (crawls, syncs,
opportunity runs, metadata generation) with no extra configuration.

The one thing Docker Compose does **not** do on its own is *enqueue*
`experiment_sweep` on a schedule — per `docs/EXPERIMENTATION_ENGINE.md`,
that is deliberately cron-driven, not an in-process beat scheduler. Two
supported ways to run it in a Docker deployment:

**Option A — host crontab calling into the running container (recommended for a single VPS):**

```cron
# /etc/cron.d/rankseo-experiment-sweep
0 3 * * * root docker compose -f /opt/rankseo/compose.yaml exec -T api \
    python -m rankseo.cli sweep-experiments >> /var/log/rankseo-sweep.log 2>&1
```

**Option B — a dedicated one-shot Compose service, triggered by the host's own scheduler** (`cron`, systemd timer, or a CI scheduled pipeline) instead of `exec` into the long-running container:

```yaml
# compose.yaml addition
  experiment-sweep:
    build:
      context: ./apps/api
    env_file:
      - ./apps/api/.env
    environment:
      RANKSEO_DATABASE_URL: postgresql+psycopg://rankseo:rankseo@db:5432/rankseo
    command: ["python", "-m", "rankseo.cli", "sweep-experiments"]
    profiles: ["sweep"]  # never started by `docker compose up`; run explicitly
    depends_on:
      db:
        condition: service_healthy
```

```cron
0 3 * * * cd /opt/rankseo && docker compose --profile sweep run --rm experiment-sweep
```

Either way, the idempotency key fixed above makes a second, overlapping
invocation on the same day a safe no-op rather than a duplicate sweep —
tested directly, not just asserted.

## Tests

`test_experimentation_engine.py::test_sweep_experiments_cli_is_idempotent_within_the_same_day`
and `::test_bulk_metadata_generation_job_also_has_an_idempotency_key`, both
passing alongside the full 648-test backend suite.

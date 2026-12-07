# Concurrent publishing safety (Batch 2.1)

Batch 2 shipped Phase 5 with a documented, honest limitation: "rate-limit
checks run inside the request's own transaction, not behind a row lock; a
true sub-second concurrent-publish race on the same page is not formally
excluded." This document records how that gap was closed.

## What was actually racy

`publish_recommendation`, `rollback_page`, and `set_emergency_freeze` each
read site-level state (the connector installation's
`current_manifest_version`, the publishing policy, a recommendation's
status, a page's current active `MetadataVersion`) and then wrote based on
what they read, with no lock between the read and the write. Two requests
arriving close enough together could both read the same "before" state and
both act on it, leading to: two versions allocated the same
`version_number`; a rollback and a publish both believing they were
operating on the one true current state; a duplicate publish of the same
recommendation; a freeze toggle and a publish racing to decide whether the
publish should have been allowed.

## The fix

### 1. A single site-wide lock, held for the whole operation

`rankseo/publish/deployment.py::lock_site_for_publishing` takes
`SELECT ... FOR UPDATE` locks on the site's `ConnectorInstallation` and
`PublishingPolicy` rows — on PostgreSQL only; SQLite has no real row
locking and this codebase's dev/test suite runs single-threaded against
it anyway, the same dialect check `jobs.py` already used for job claiming
(`session.get_bind().dialect.name == "postgresql"`). `publish_recommendation`,
`rollback_page`, and `set_emergency_freeze` all call it first and use only
the freshly-locked objects it returns — never the caller's own
possibly-stale references — which is what makes a publish, a rollback, and
a freeze change for the *same site* fully serialised against each other.
A second concurrent request simply waits for the lock; once it gets it, it
re-reads current state and makes the correct decision instead of the one
it would have made moments earlier.

Rollback additionally locks the specific page's current active
`MetadataVersion` row (`_lock_active_version_for_page`) and publish locks
the target `OptimisationRecommendation` row itself
(`_lock_recommendation`), so even within one site, two operations on two
different pages are only blocked on each other for as long as the shared
manifest-rebuild step takes, not for unrelated reasons.

### 2. Deterministic idempotency keys with a real unique constraint

Both `DeploymentManifest.idempotency_key` (`f"publish:{recommendation_id}"`
/ `f"rollback:{page_id}:{version_id}"`) are now genuinely deterministic —
previously `rollback`'s key included a wall-clock timestamp, which made it
useless for deduplication — and the column now carries a real
`UniqueConstraint` (previously none at all). Both `publish_recommendation`
and `rollback_page` check for an existing row with that key *before* doing
any work; if found, they return the original result rather than erroring
or double-processing. This covers the narrow crash-recovery window between
"manifest written" and "recommendation status updated" that the row lock
alone doesn't close, and is a database-level backstop if the lock were
ever bypassed.

### 3. Atomic version allocation

`MetadataVersion`'s `(site_id, version_number)` index was a plain,
non-unique index before this batch — meaning the database itself would
have silently accepted two pages on the same site claiming the same
version number. It is now a `UniqueConstraint`
(`uq_metadata_versions_site_version`), matching the one
`DeploymentManifest` already had. Combined with the site lock, allocation
of the next version number is now atomic: no other transaction can be
reading or writing that site's `MAX(version_number)` while the lock is
held, and the constraint is there in case that ever stopped being true.

One migration (`fda55141f624`), verified against a clean database with
zero autogenerate drift, same as every other migration in this project.

## What this protects against, mapped to the brief

| Risk | How it's closed |
|---|---|
| Concurrent publication to the same page | Site lock serialises; `OptimisationRecommendation` row lock + re-checked status |
| Concurrent rollback and publication | Same site lock covers both operations |
| Duplicate version allocation | Site lock + `UniqueConstraint(site_id, version_number)` |
| Out-of-order manifest activation | Site lock serialises every manifest increment-and-sign |
| Duplicate publishing requests | Row lock + deterministic idempotency key + unique constraint |
| Stale approval or policy state | Every mutating function re-fetches under lock; never trusts the caller's in-memory objects |
| Concurrent publishing freeze changes | `set_emergency_freeze` takes the identical site lock |

## Tests

`apps/api/tests/test_concurrency_postgres.py` — genuine concurrency tests:
two real Python threads, each with its own SQLAlchemy session and its own
PostgreSQL connection, synchronised with a `threading.Barrier` to maximise
actual transaction overlap rather than relying on timing luck. Three
scenarios: two concurrent publishes of the same recommendation (exactly
one `MetadataVersion` must result), a concurrent rollback and a publish of
a different recommendation on the same page (manifest versions must never
collide or go out of order), and a concurrent freeze-toggle and publish
(the outcome must be internally consistent — either the version exists or
the freeze denied it, never both or neither).

These tests are **skipped, not passed,** when no PostgreSQL is reachable —
see the module docstring for exact run instructions.

**Confirmed run**: `3 passed in 313.52s` against a real
`docker compose up -d db` (PostgreSQL 16-alpine) on the development
machine used for this batch. Barrier/thread-join timeouts are set
generously (180s/240s) because this session's host ran under severe
memory pressure (~820MB-1.2GB free RAM throughout): at shorter timeouts,
threads occasionally timed out reaching their own synchronisation point
*before* any lock contention happened, which is host scheduling slowness,
not a defect in the lock or idempotency logic — confirmed by this clean
pass once given enough headroom. A production CI runner with normal
headroom should pass comfortably within much shorter timeouts; the
generous values here are a deliberate accommodation for a constrained
development host, not a sign the underlying mechanism is slow.

## Known residual limitation

The lock is site-wide, not page-wide, for the manifest-rebuild step
specifically (the manifest is a full-site snapshot by design — see
`docs/CONNECTOR_SDK.md`), so two unrelated pages on a very high-traffic
site publishing at the same instant are serialised against each other for
the duration of one manifest rebuild-and-sign, not run fully in parallel.
This is a throughput trade-off, not a correctness gap, and matches the
already-documented O(active pages) cost of every manifest rebuild.

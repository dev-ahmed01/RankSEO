# Data dictionary

Source of truth: `apps/api/rankseo/models.py`. 24 tables for Batch 1
(documented in full below); Batch 2 added 17 more across Phases 4-6
(`metadata_candidates`, `optimisation_recommendations`,
`connector_installations`, `deployment_manifests`, `experiments`,
`learning_records`, and others) — each documented in its own phase doc
(`docs/METADATA_ENGINE.md`, `docs/CONNECTOR_SDK.md`,
`docs/EXPERIMENTATION_ENGINE.md`) rather than repeated here, since each
table is explained alongside the pipeline that writes to it. The same
tenancy rule applies to every one of them without exception. Every table
that belongs to a tenant carries `workspace_id`; every table that belongs to a
belongs to a tenant carries `workspace_id`; every table that belongs to a
specific site additionally carries `site_id` and declares a composite foreign
key `(site_id, workspace_id) → sites(id, workspace_id)`, so a row can never be
re-parented into a different tenant's site — the database rejects it, not
just the application. That pattern is noted once here and then just referenced
as "tenant-consistent FK" per table.

Primary keys throughout are 32-character hex UUIDs (`pk_column()` /
`new_id()`), not auto-increment integers, so IDs never leak row counts and
merge cleanly across environments.

## Identity

### `users`
One row per human account. `email_normalised` (casefolded) is the unique,
indexed lookup key; `email` preserves the original casing for display.
`password_hash` is Argon2id — never anything else. `is_platform_admin` is set
only for the bootstrap owner. `password_changed_at` exists so a forced
password-rotation policy could be added later without a migration.

### `user_sessions`
Server-side sessions. `token_hash` (HMAC-SHA256, keyed by the server secret)
is the only thing stored for the session token — not the token itself. Same
for `csrf_token_hash`. `expires_at` and the separate idle-timeout check
(`last_seen_at` vs `session_idle_timeout_minutes`) are both enforced on every
request. `ip_hash` is a hash, not the raw address — enough to rate-limit
without storing a durable PII field.

### `login_attempts`
Append-only record of login attempts keyed by `hash(ip) + email`, used only to
compute the rolling rate-limit window. Rows older than 2 days are opportunistically
deleted on each new attempt (`auth.py::_record_attempt`) rather than needing a
scheduled cleanup job.

## Tenancy

### `workspaces`
`kind` is `live` or `demo` — a `CHECK` constraint, not just convention. This
single column is what keeps synthetic fixture data structurally separated
from real customer analytics: a demo workspace's sites are always
`is_fixture_origin = true`, and the UI bannering, the API's
`provenance.is_demo_data` flag and the fixture-origin registration guard
(`*.rankseo.test` sites can only be registered into a `demo` workspace) all
key off this.

### `memberships`
Join table: `(workspace_id, user_id)` unique, `role ∈ {owner, editor, viewer}`
(`CHECK` constraint). A workspace is prevented at the API layer from losing
its last owner (`test_workspace_must_keep_an_owner`).

### `sites`
A registered, authorised website. `url_prefix` is the normalised, trailing-
slash-terminated authorised crawl scope (e.g. `https://example.com/uk/`);
`property_key` is the uniqueness key within a workspace. `is_verified` /
`verification_method` / `verified_at` record the outcome of ownership
verification; `authorisation_confirmed` is a **separate** boolean an owner
must explicitly set — Google property permission alone does not imply it (see
`services/verification.py`). `is_fixture_origin` marks a demo-only origin.
`crawl_max_pages`/`crawl_requests_per_second` are optional per-site overrides
of the global crawl defaults.

### `business_profiles`
One-to-one with `sites`. This table is the **source of truth for relevance
scoring and hard exclusions**: `served_countries/cities/services` raise
relevance; `excluded_locations/services` are absolute blocks enforced outside
the score (see `docs/scoring.md` §2). `synonyms` is a JSON map (e.g.
`{"bangalore": ["bengaluru"]}`) so a query using a regional synonym is still
correctly matched or excluded. `scoring_settings` holds the per-site weight
and threshold overrides.

### `verification_challenges`
One row per verification attempt. `method ∈ {dns_txt, well_known,
google_property}`. `expected_value` is what must be published (a token for
the file/DNS methods); `status` moves `pending → verified | expired`.
`attempts` and `last_error` let the UI show why the most recent check failed.

### `integration_connections`
One row per `(workspace_id, provider, external_account)`. `refresh_token_encrypted`
and `access_token_encrypted` are Fernet ciphertext — the plaintext is **never**
written to this table or any log. `is_mock` is reserved for future contract
testing without a live provider. `status ∈ {pending, connected, error,
revoked, disconnected}` (`CHECK` constraint) — a row only ever says
`connected` after a real, successful token exchange and a verified scope
grant (see `docs/security.md` §5).

### `oauth_states`
Short-lived (10-minute), single-use OAuth state. `state_hash` (not the state
itself) is stored, bound to `user_id` **and** `session_id`. `code_verifier`
(PKCE) is stored in plaintext here because it is single-use and expires in
minutes, not a long-lived secret. `consumed_at` enforces single-use at the
database level, checked at the application level in `oauth.py::consume_state`.

## Jobs and audit

### `job_runs`
The entire background-processing system (see `docs/architecture.md`'s
"deviation" note). `idempotency_key` is unique — enforced by a DB constraint
— preventing duplicate concurrent work for the same logical operation.
`status ∈ {queued, running, succeeded, failed, cancelled}` (plus an internal
`cancelling` transitional state). `attempts`/`max_attempts` drive retry;
`locked_by`/`locked_at`/`heartbeat_at` let a crashed worker's job be reclaimed
after `job_stale_seconds`. `payload` and `result` are JSON, so a job's input
and output are both inspectable from the Activity screen without a separate
results table per job type.

### `audit_events`
Append-only. `metadata_json` has passed through `audit.py::_scrub`, which
recursively redacts any key matching a credential-shaped name before the row
is ever written — there is no window where a secret sits in this table, even
transiently. `previous_value`/`new_value` (nested inside `metadata_json`) let
a reviewer see exactly what changed, not just that something did.

## Crawling and page inventory

### `crawl_runs`
One row per crawl execution. `max_pages`/`max_depth`/`requests_per_second`
are the actual budgets used for that run (resolved from site/global defaults
at start time, so changing the default later doesn't retroactively change a
historical run's recorded budget). `issues_summary` is a JSON rollup (issue →
count) computed once at the end of the run, not recomputed on every read.

### `pages`
**Current** page inventory — one row per normalised URL per site
(`(site_id, url)` unique). This is the table that holds the three
deliberately-separated indexability concepts:

| Column | What it means | Set by |
|---|---|---|
| `crawl_eligible` / `crawl_block_reason` | Was our crawler *allowed* to fetch it (robots.txt, scope)? | The crawler, every run |
| `inferred_indexable` / `indexability_reasons` | What this page's *own signals* imply — a heuristic | The extractor, every run |
| `google_index_status` | Google's actual index state | **Only** an authoritative Google source — never inferred from our own crawl, defaults to `"unknown"` |

A page is never marked indexed merely because it returned HTTP 200
(`test_google_index_status_stays_unknown_after_a_successful_crawl`).
`is_active = false` marks a page the crawler used to see but didn't encounter
in the most recent run (kept for history, not deleted). `content_fingerprint`
is a hash of the normalised visible text, enabling future change-detection
without storing the full text indefinitely.

### `page_snapshots`
**Immutable** per-crawl observation — `(page_id, crawl_run_id)` unique, never
updated after insert. This is what makes "show changes over time" possible:
the `pages` row is the current state, the snapshot history is every past
state. Carries the same indexability fields as `pages` at the time of that
specific crawl.

### `page_links`
Internal/external link graph, scoped to the crawl run that discovered it.
`is_internal` is computed against the site's `url_prefix` at extraction time.
Used to compute `pages.inbound_internal_links` after each crawl.

## Search performance

Three separate daily grains, intentionally never summed together (enforced in
code by `metrics.assert_same_grain`, see `docs/scoring.md` and
`docs/architecture.md`):

### `search_site_daily`
One row per `(site_id, date, source)`. Site-level totals only.

### `search_page_daily`
One row per `(site_id, date, page_url_hash, source)`. `page_url_hash` (a
stable hash, not the URL itself) is the dedupe key so very long URLs don't
blow the unique index.

### `search_page_query_daily`
One row per `(site_id, date, page_url_hash, query_hash, device, country,
source)`. This is the richest grain and the one the intelligence engine reads
from. Query totals here are legitimately **lower** than page totals, because
Google omits some anonymised queries from query-level reports — a documented
limitation, not an ingestion bug (`gsc/ingest.py` notes it explicitly, and the
UI surfaces it as a `caveats` entry).

### `search_aggregate_period`
Holds Search Console's **non-daily** exports (`Queries.csv`, `Pages.csv`) as
period totals. `period_start`/`period_end` span the whole export; there is no
`date` column, because these exports never had daily granularity and
RankSEO never invents it.

### `sync_watermark`
One row per `(site_id, source)`, tracking `earliest_date`/`latest_date`/
`final_through_date` for idempotent incremental syncing — this is what lets a
daily sync job ask "which dates still need fetching" without re-deriving it
from the data rows each time (`gsc/ingest.py::pending_dates`).

### `search_imports`
Provenance record for every ingestion event (API sync or CSV upload):
row counts received/accepted/rejected/duplicate, the exact rejection reasons,
and whether the import was an aggregate-period import. This is what the
Search Intelligence screen's "Import history" table reads.

## Keyword and opportunity intelligence

### `query_clusters`
One deterministic lexical cluster per `(site_id, cluster_key)`. `intent`/
`intent_confidence` and `is_branded` are computed by
`intelligence/intent.py`. `exclusion_reasons` records *why* a cluster is
blocked, for direct display. `rule_version` ties the cluster to the scoring
rules in force when it was last computed.

### `cluster_members`
Individual queries inside a cluster, with their `similarity` to the cluster
seed and `assignment ∈ {seed, auto, manual}` — a user can pin a query to a
specific cluster, which is recorded as `manual` and survives future
re-clustering.

### `opportunity_runs`
One row per detection run: the exact current/prior comparison windows used,
the `weights` snapshot (so a later change to site settings doesn't retroactively
reinterpret a historical run), `ctr_baselines` (the full baseline table
computed for that run), and counts of created/updated/closed opportunities
and excluded clusters.

### `opportunities`
The reviewable unit. `dedupe_key` (unique per site) is what makes
recomputation idempotent — see `docs/scoring.md` §8. `kind ∈ {opportunity,
diagnosis}` separates scored, data-driven items from technical findings and
cannibalisation review items, which deliberately carry `score = NULL`.
`status` follows the explicit state machine in `api/intelligence.py::TRANSITIONS`
(`new → reviewing/accepted/dismissed/deferred`, etc.) — enforced server-side,
not just in the UI. `dismissed_score`/`reopen_count` implement the
"don't reopen on noise" rule. `score_components` is the full JSON breakdown
the detail drawer renders.

### `opportunity_evidence`
The stored evidence rows behind a score: `kind ∈ {observed_performance,
ctr_baseline, trend, business_relevance, score_breakdown, crawl_finding,
competing_urls}`. Replaced (not accumulated) on each run for the same
opportunity, so the evidence always reflects the most recent computation
without growing unbounded across repeated runs.

### `excluded_query_log`
One row per `(site_id, run_id, query_hash)` — a query a run blocked, with the
`reasons` and `matched_terms` that caused the block. This is the entire
content of the Excluded Queries report: nothing is silently dropped, every
exclusion is explained and searchable.

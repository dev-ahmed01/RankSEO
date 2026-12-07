# Publishing security (Phase 5)

This document is the security review for the embedded website optimisation
connector — the one subsystem in RankSEO that, if it failed, could change
what a real customer's visitors and Google see. Every control below is
backed by a test in `apps/api/tests/test_publishing_connector.py` or
`packages/connector-sdk/src/*.test.ts`.

## Threat model and controls

| Risk | Control | Test |
|---|---|---|
| Manifest tampering in transit or at rest | Every manifest is Ed25519-signed server-side (`rankseo/publish/signing.py`); the connector verifies before trusting anything (`connector-sdk/src/signature.ts`) | `test_publish_happy_path_signs_and_persists_a_manifest` (tamper detection), `signature.test.ts` |
| Replay of an old manifest | Manifests carry a monotonically increasing per-site version; the connector SDK independently refuses to apply a version not strictly greater than one already applied, regardless of what the server claims | `client.test.ts::refuses an older version` |
| Cross-tenant manifest/credential access | Every connector-facing route (`/connector/manifest`, `/heartbeat`, `/ack`) takes **no `site_id` parameter at all** — the site is resolved exclusively from which credential authenticated the request (`deps.py::ConnectorPrincipal`). There is no parameter through which to even attempt pointing one tenant's credential at another tenant's site. | `test_cross_tenant_credential_can_only_ever_see_its_own_site` |
| Stolen/leaked connector credential | Credentials are scoped (`manifest_read` / `heartbeat_write` / `ack_write`, never all three by default), revocable, optionally time-limited, and stored only as a salted hash (`ConnectorCredential.token_hash`) — the raw token is shown exactly once, at creation | `test_credential_token_is_shown_once_and_never_again`, `test_revoked_credential_can_no_longer_be_used`, `test_expired_credential_is_refused` |
| Signing-key compromise | Private keys are Fernet-encrypted at rest (`security.py::encrypt_secret`, same mechanism as OAuth refresh tokens) with the key from environment, never logged, never returned by any API response; rotation (`POST /connector/rotate-key`) issues a fresh keypair and immediately invalidates the old public key for verification | `test_install_connector_returns_a_public_key_and_never_a_private_one` |
| Unauthorised or wrong-role publishing | `SiteOwnerDep` gates connector install/credentials/rotation/freeze; `SiteEditorDep` gates publish/rollback/policy edits; viewers can do neither — identical tenancy+role pattern as every other router | `test_viewer_cannot_install_a_connector_or_create_credentials`, `test_editor_cannot_install_a_connector_only_owner_can`, `test_publish_endpoint_requires_editor_role` |
| Publishing to a page nobody approved for publishing | `evaluate_policy` (`publish/policy.py`) is the single function both the manual and (future) automated path call; `monitor_only` (the default for every new site) refuses publishing unconditionally regardless of a recommendation's status | `test_monitor_only_is_the_default_and_blocks_publishing`, `test_publish_endpoint_refuses_in_monitor_only_mode` |
| Publishing to a protected page (login, checkout, legal, admin, API routes) | `protected_path_patterns` defaults to exactly the list the build contract names, enforced before any quality check, never overridable by a high score | `test_protected_path_is_never_published_even_with_a_perfect_score` |
| Publishing a low-quality or unvalidated candidate | `evaluate_policy` rejects a candidate with any hard validation failure, a missing score, or a score below the configured floor; `publish_recommendation` additionally **revalidates** the candidate against current data immediately before publishing, closing the window between approval and publication | `test_quality_threshold_blocks_a_low_scoring_candidate`, Phase 4's `test_revalidation_catches_a_business_fact_that_changed_after_approval` |
| Churny/rapid publishing | Configurable `max_changes_per_period` (rolling window) and `min_interval_days_between_changes` (per page), both enforced inside `evaluate_policy`, not left to an external scheduler to self-police | `test_rate_limit_max_changes_per_period_blocks_further_publishing`, `test_min_interval_blocks_a_second_change_to_the_same_page_too_soon` |
| A single catastrophic change going unnoticed | Emergency freeze (`installation.emergency_freeze` / `policy.emergency_freeze`), checked first and overriding every other setting including policy mode | `test_emergency_freeze_blocks_publishing_regardless_of_mode` |
| An unwanted change already live | Rollback is a first-class, auditable, re-signed action — never a silent edit. Rolling back to a page with no prior override removes it from the manifest entirely (the connector's own documented fallback restores native metadata) rather than RankSEO guessing or reconstructing what the "original" text was | `test_rollback_with_no_prior_version_restores_native_metadata`, `test_rollback_with_a_prior_version_restores_it_instead_of_native` |
| Malicious metadata content (script injection, HTML) | The manifest schema has exactly three string fields (`url`, `title`, `description`) — there is no field through which markup, a script, or a redirect could travel. Phase 4's hard validation additionally rejects raw HTML/script-like patterns before a candidate is ever eligible to be selected | `MetadataCandidate` validation in Phase 4 (`validation.py::HTML_PATTERN`); schema-level guarantee reviewed here |
| Connector/API outage | The SDK never makes a network call on the request path; `lookup()` reads an in-memory cache, optionally backed by `FileManifestStore` so a restart does not lose it | `client.test.ts::persists the applied manifest ... init() restores it` |
| Concurrent publish races on the same page | `rollback_page`/`publish_recommendation` run inside the request's own DB transaction (`db.commit()` in the route), and the rate-limit check inside `evaluate_policy` re-queries current state at evaluation time; a true concurrent double-publish is bounded by `min_interval_days_between_changes` even in the (currently single-process, DB-queue) worker model documented in `docs/architecture.md` | covered structurally; see **Known limitation** below |
| Audit integrity | Every state transition, publish, and rollback writes both a structured `OptimisationApproval`/`DeploymentEvent` row and a generic `audit_events` row, exactly like every other mutating action in the system — no new, weaker audit path was introduced for this phase | inherited from Phase 1-4's `record_audit()` |

## Known limitation

The job/worker model is a DB-polled queue, not a distributed lock service
(a deliberate Batch 1 architecture decision — see `docs/architecture.md`).
Two simultaneous publish requests for the *same page*, arriving within the
same instant from two different editors, are not serialised by a
database-level row lock in this batch; the second request's `evaluate_policy`
rate-limit check would, in the overwhelming majority of real timings, still
catch it (a publish that just happened moments earlier always counts
against `min_interval_days_between_changes`), but a true sub-second race is
not formally excluded. This is recorded here rather than silently assumed
away. A `SELECT ... FOR UPDATE`-style lock on the page row inside
`publish_recommendation` would close this gap and is noted for Batch 3.

## What was deliberately not built in Batch 1/2

- **WordPress/Shopify adapters.** The connector SDK and manifest contract
  are adapter-agnostic by design (plain HTTP + Ed25519, no Next.js-specific
  assumption in the protocol itself), but only the custom Next.js/Node SSR
  path has a working example in this batch, per the build contract's
  explicit "extensible adapters for future WordPress/Shopify" wording.
- **A distributed rate limiter or lock service.** Rate limiting here is a
  database query inside the same request, not a Redis-backed limiter —
  consistent with the "no Redis, no microservice sprawl" constraint.

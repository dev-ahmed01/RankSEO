# Batch 4 Implementation (Phases 10-12) — overview

This is the overview; each phase's own doc has the real detail:
`docs/REVENUE_INTELLIGENCE.md` (Phase 10), `docs/AGENCY_PLATFORM.md` /
`docs/WORDPRESS_CONNECTOR.md` / `docs/SHOPIFY_INTEGRATION.md` (Phase 11),
and `docs/BILLING.md` (Phase 12). `docs/BUILD_STATUS.md` has the
per-item status table and the actual test/CI results for this session.

Branch `feat/batch-4-phases-10-12`, from `feat/batch-3-phases-7-9` (PR
#3, itself stacked on PR #2, itself stacked on PR #1 — none of the four
has been merged). Built from `docs/BATCH_4_ROADMAP.md`, the
specification-only document the prior session wrote explicitly so this
batch would not start from a blank page.

## What this batch deliberately did and did not build

Three genuinely separate product surfaces — revenue attribution,
agency/CMS connectors, and billing — built as real, tested vertical
slices, following the same discipline every prior batch in this
repository has used: cover every required category from CLAUDE.md's
brief, reuse existing infrastructure aggressively instead of building a
second version of something that already exists, and document every
deliberately deferred sub-item explicitly rather than silently skip it
or fake it. Each phase doc linked above has its own "not built"/"known
gap" section.

## Cross-phase reuse (the brief's own explicit requirement)

- **Phase 10 reuses Phase 2's OAuth stack for GA4**, not a second OAuth
  implementation — `rankseo/gsc/oauth.py`'s `build_authorize_url`/
  `exchange_code` were generalised with `provider`/`scope`/
  `redirect_uri` parameters (defaulting to the original Search Console
  values, so GSC's own behaviour is provably unchanged), and GA4 is a
  second `IntegrationConnection` row rather than a new connection table.
- **Phase 10 reuses Phase 6's experiment engine for attribution** —
  `experiments/statistics.py` and `experiments/contamination.py` decide
  whether a revenue change is attributable to a specific published
  change, with the identical "insufficient evidence is a valid, honest
  outcome" principle Phase 6 already established, not a second
  statistical engine built for revenue specifically.
- **Phase 11 reuses Phase 1's membership model for agencies**, not a
  parallel tenancy system — `AgencyClientLink` is bookkeeping (which
  client workspaces an agency workspace is linked to), never an access
  grant by itself. Every read in `rankseo/api/agency.py` re-derives the
  actually-visible client set by joining the link table against the
  requesting user's own real `Membership` row in each client workspace;
  `test_different_agency_user_without_membership_sees_nothing` proves
  two members of the same agency can see different clients, or none.
- **Phase 11's WordPress connector reuses Phase 5's manifest protocol
  exactly** — same Ed25519-over-canonical-JSON scheme, same
  strictly-increasing-version replay protection, same poll-don't-push
  pull model (WP-Cron, never a per-request fetch) as `packages/
  connector-sdk`. **Phase 11's Shopify integration is the one documented
  exception to that pull model**, because Shopify's platform does not
  let an installed app poll an arbitrary external manifest from inside a
  merchant's storefront theme the way a self-hosted site can — Shopify
  apps work by pushing through the Admin API with an OAuth-granted
  access token instead. `rankseo/integrations/shopify_publish.py` writes
  only the two documented SEO metafields
  (`metafields_global_title_tag`/`metafields_global_description_tag`),
  never product content and never an arbitrary metafield — see
  `docs/SHOPIFY_INTEGRATION.md` for why this is a deliberate,
  narrowly-scoped exception rather than a weakening of Phase 5's trust
  model.
- **Phase 12's billing never touches `PublishingPolicy`** — the one
  guarantee this phase exists to prove (see `docs/BILLING.md`'s opening
  section and `test_subscriptions_module_never_imports_publish_package`,
  which checks the import graph directly, not just by convention).
  `Plan.limits`/`Plan.features` are JSON data seeded by
  `seed_default_plans()`, never `if plan == "x"` branches in the
  enforcement code, per CLAUDE.md's "plans are data, not hardcoded
  commercial assumptions."

## Database

Three new migrations this batch: `9ba8e154d787` (Phase 10, revenue),
`c49a78e5755f` (Phase 11, agency) and `4ab831d93088` (Phase 11,
Shopify) landed in prior commits on this branch; `3fc72397a249` (Phase
12: `plans`, `subscriptions`, `billing_webhook_events`,
`usage_counters`, `account_deletion_requests`, `platform_alerts`, plus
`suspended_at`/`suspended_reason`/`suspended_by_id` on `workspaces`) was
completed and verified this session. Full from-scratch replay
(`074d6422ae1f` through `3fc72397a249`, 11 migrations) and a fresh
`alembic revision --autogenerate` both confirmed **zero drift** this
session — see `docs/BUILD_STATUS.md` for the exact command output.

## Test totals (this session, confirmed by a fresh full run)

**752 backend tests pass** (`--ignore=tests/test_concurrency_postgres.py`;
the 3 real-PostgreSQL concurrency tests from Batch 2.1 are unaffected by
this batch and were not re-run against a live database this session —
no code they cover changed), including 52 tests across
`test_revenue_intelligence.py`, `test_agency_platform.py`,
`test_shopify_integration.py`, `test_billing.py` and
`test_admin_and_privacy.py`. `ruff check rankseo tests scripts` clean.
Connector SDK (16 tests) and web (22 tests) both still clean; `npx tsc
--noEmit` clean; `npx next build` succeeds for all 23 routes including
the new `/welcome` marketing page and `/revenue` screen.

**Not executed live, honestly recorded rather than claimed**: live
Google OAuth (GSC and now GA4), a real Stripe test-mode account, a real
Shopify Partner/development store, and a real WordPress installation —
no credentials or environments for any of these exist in this
development session. Every one of these paths is instead contract-
tested against a mocked or synthetically-signed transport, matching the
honesty standard every prior batch in this repository has used. See
each phase's own doc for exactly what that contract test does and does
not prove.

**Also not executed live this session**: the production Docker Compose
stack (`infra/docker-compose.prod.yml`) was validated for syntax and
secret/variable resolution (`docker compose config`, clean) but could
not be actually built and started, because the Docker daemon was not
running in this session's environment and could not be started from
within it (no accessible Docker Desktop backend process). The same
applies to a live `pg_dump`/`pg_restore` backup/restore rehearsal — no
running PostgreSQL instance was available. Both scripts were reviewed
statically against their documented behaviour instead. This is an
environment limitation of this session, not a defect found in either
script; re-run both for real the next time a session has a live Docker
daemon available, and record the actual output in `docs/BUILD_STATUS.md`
at that time.

## Security review performed this session

Every new Phase 10-12 route was checked for its authorization
dependency: `PlatformAdminDep` on every `/admin/*` route (independent of
workspace membership, by design — see `docs/BILLING.md` §12.5),
`WorkspaceOwnerDep` on billing/privacy mutations, `SiteDep`/
`SiteEditorDep` on revenue routes, and `WorkspaceDep` plus the explicit
membership re-check described above on agency routes. The two routes
that are deliberately *not* behind a browser-session dependency — the
Stripe webhook (`POST /billing/webhook`) and the conversion webhook
(`POST /sites/{id}/conversions/webhook`) — were confirmed to verify a
cryptographic signature (Stripe's HMAC-SHA256 scheme with its documented
300-second replay tolerance; an HMAC-SHA256-over-timestamp-and-body
scheme with the same replay-window check) before touching the database,
not merely trust the caller.

# Billing, Subscriptions, and Usage Metering (Phase 12.1-12.4)

No live Stripe keys exist in this environment. Every piece below is
implemented against Stripe's documented, versioned REST API shape and
its own documented webhook-signing scheme, contract-tested against a
mocked transport and a synthetically-signed payload
(`tests/test_billing.py`) — the same honesty standard already applied
to GSC/GA4/Shopify. **No live charge has ever been made. No payment
success has ever been fabricated.**

## The one guarantee this whole phase exists to prove

> "Keep Monitor Only as the default. Publishing must never be enabled
> merely because a user purchases a subscription."

`rankseo/billing/subscriptions.py` — the module that turns a Stripe
webhook into an activated subscription — **imports nothing from
`rankseo.publish`, in either direction**, and never touches
`PublishingPolicy` anywhere. This isn't a comment promising discipline;
it's a structural fact a test checks directly
(`test_subscriptions_module_never_imports_publish_package`,
`test_checkout_completed_activates_subscription_without_touching_publishing_policy`)
— the second one actually activates a subscription via the full
webhook path and then re-reads the site's `PublishingPolicy.mode` from
the database, asserting it is still `monitor_only`. There is no code
path in this codebase, in either direction, connecting a Stripe event
to a site's publishing mode.

## 12.1 Subscription architecture — plans are data, not code

CLAUDE.md: "do not hardcode unvalidated commercial assumptions into
the core architecture." `Plan.limits` and `Plan.features` are JSON
columns; `rankseo/billing/plans.py::DEFAULT_PLANS` is seed data loaded
by `seed_default_plans()` (idempotent — calling it twice creates
nothing the second time), not a set of `if plan == "growth"` branches
anywhere in the enforcement code. Changing a limit, adding a fifth
plan, or re-pricing an existing one is a database update to the `plans`
table, never a code change or a deploy. The four proposed plans
(Starter/Growth/Professional/Agency) are a reasonable, clearly labelled
starting point — not validated against real market data, since none
exists yet for this product.

## 12.2 Billing integration

- `rankseo/billing/stripe_client.py` — customer creation, Checkout
  Session creation (hosted, so **raw card data never transits
  RankSEO's server** — Stripe's own page/iframe collects it), and
  subscription cancellation, against the documented `/v1/*` REST shape.
- `verify_webhook_signature` implements Stripe's own documented scheme
  exactly (`Stripe-Signature: t=<ts>,v1=<sig>`, HMAC-SHA256 over
  `f"{ts}.{body}"`), including the 300-second replay tolerance window
  Stripe itself documents — the same replay-protection discipline
  already used for the connector SDK's manifest versions and the
  revenue webhook's HMAC auth.
- `rankseo/billing/subscriptions.py::process_webhook_event` is
  idempotent by Stripe event id (`BillingWebhookEvent.stripe_event_id`
  is unique) — a redelivered webhook (Stripe retries any non-2xx
  response, and can redeliver duplicates even on success) is a safe
  no-op, proven by `test_webhook_event_is_processed_exactly_once`.
  Handles `checkout.session.completed`, `customer.subscription.updated`
  /`.created`/`.deleted`, and `invoice.payment_failed`.

## 12.3 Usage metering — server-side, race-condition-safe

`rankseo/billing/usage.py`:
- `check_limit(session, workspace_id, metric, limit_key)` reads the
  workspace's **live** subscription + plan on every call (never a
  cached value) and raises `UsageLimitExceeded` if the current count
  is already at or over the plan's limit for that metric. Call this
  *before* the action that would consume the quota, not after.
- `increment()` is the enforcement-safe half: on PostgreSQL it's a
  single `INSERT ... ON CONFLICT DO UPDATE SET count = count + :by`
  statement — two concurrent first-writers for the same
  (workspace, metric, period) can never both reach a plain `INSERT`
  and violate the unique constraint, the real hazard a naive
  "`UPDATE`; if no row, `INSERT`" sequence has. On SQLite (this
  project's single-threaded dev/test database, same caveat as
  `jobs.py`'s PostgreSQL-only `SELECT ... FOR UPDATE`) it falls back to
  an atomic `UPDATE ... SET count = count + :by` with an `INSERT`
  fallback for the first write of a period.
- A metric with no configured limit on a plan (e.g. `api_requests` on
  every current plan) is treated as **unbounded by design**, not a
  missing signal masquerading as zero — `check_limit` returns
  immediately if `limits.get(limit_key)` is `None`.

**Correction, added after this was caught by a security review**: for
several sessions, `check_limit`/`increment` existed, were unit-tested,
and were accurately described above — but were never actually called
from any route that creates a site, team member, or competitor monitor,
so no plan's limits were enforced anywhere in practice regardless of
plan. Fixed: `check_standing_limit` (a sibling function for cumulative/
standing resources, where the limit is against the live row count, not
a monthly-resetting counter — `max_sites`/`max_team_members`/
`max_competitor_monitors` are "how many exist", never "how many this
month") is now called from `POST /workspaces/{id}/sites`,
`POST /workspaces/{id}/members`, and `POST /sites/{id}/competitors`
before the row is created, each rejecting with `402 plan_limit_exceeded`
once the plan's limit is reached. `max_pages_per_crawl` is now folded
into the existing page-count cap at `POST /sites/{id}/crawls`. See
`docs/BUILD_STATUS.md`'s security-review section for the rest of what
that review found and fixed.

## 12.4 Customer onboarding — already built across Phases 1, 2, 3, and 5

No new onboarding code was needed this phase; this section documents
the existing 10-step journey as a single reviewed path, confirming
nothing in Phase 12 altered its defaults:

1. Register the first owner (`POST /auth/register-owner`) — Argon2id
   password hashing, no hardcoded admin account (Phase 1).
2. Create/confirm the workspace (created atomically with step 1).
3. Register a site: HTTPS origin + URL prefix, business category,
   locale, served countries/cities/services, **excluded**
   locations/services, brand constraints (Phase 1 onboarding).
4. Verify the site: DNS TXT, well-known token, or authenticated Google
   property permission (Phase 1/2) — live crawl and GSC sync are
   blocked until this passes.
5. Run the first crawl (bounded, SSRF-protected, Phase 2).
6. Connect Search Console (OAuth) or import a CSV (Phase 2) — demo
   workspaces never mix with live analytics.
7. Review the page inventory and search analytics (Phase 2).
8. Run opportunity scoring, review/accept/dismiss (Phase 3).
9. **Connect a publishing connector, Monitor Only by default**
   (Phase 5) — `PublishingPolicy.mode` defaults to `monitor_only` for
   every new site at creation time, before any subscription exists.
10. **Subscribe to a paid plan (Phase 12)** — proven, by the test cited
    above, to never change step 9's setting.

Step 10 was deliberately placed last in this list, not because users
are forced through it last in the UI (they can subscribe at any point),
but to make the point explicit: nothing about reaching step 10 implies
or requires revisiting step 9.

## 12.5 Product administration

`User.is_platform_admin` already existed in the Phase 1 schema (set
`True` only for the bootstrap first-owner account by
`register-owner`/`create-owner`) — reused directly rather than
inventing a second admin flag. `rankseo/deps.py::PlatformAdminDep` is a
dependency wholly independent of workspace membership: a workspace
owner has zero access to `/admin/*` routes merely by owning their own
workspace, and a platform admin's access is to RankSEO's own
operational data (workspace list, system/job health, alerts,
suspension), never a bypass of a specific workspace's tenant-scoped
content. `rankseo/api/admin.py` provides workspace listing with plan/
subscription/suspension status, suspend/unsuspend (with a required
reason, audited), job-queue health counts, and open-alert management.

## 12.6 Data privacy and account management

`rankseo/api/privacy.py`:
- `GET /workspaces/{id}/privacy/export` — a reviewed, documented export
  of the workspace's own data (profile, sites, members, subscription
  status, recent audit events), not a raw table dump that could leak
  internal ids or other tenants' data; every query is scoped to the
  requesting workspace.
- `POST /workspaces/{id}/privacy/delete` — creates an
  `AccountDeletionRequest` with a 14-day grace period rather than an
  instant hard-delete, consistent with this codebase's general bias
  toward reversible steps; idempotent while a request is already
  pending. `POST .../delete/cancel` reverses it.
- **Known gap, explicitly not hidden**: the actual purge job (reading
  `AccountDeletionRequest` rows whose `scheduled_for` has passed and
  deleting the workspace's data) is not wired into a scheduled task
  this batch — the request/grace-period/cancel mechanism and its audit
  trail exist and are tested; execution of the purge itself is a
  follow-up, tracked in `docs/FEATURE_COMPLETENESS.md`.

## 12.7 Product website

The public marketing page is `apps/web/src/app/welcome/` (`/welcome`,
indexable — the root layout defaults every other route to
`robots: {index: false}` since the rest of the product is an
authenticated dashboard; this one route explicitly opts back in).
`docs/BATCH_4_IMPLEMENTATION.md` covers what it does and does not claim
(no fabricated testimonials, user counts, or SEO-improvement
guarantees, per CLAUDE.md). Its plans section reads live from
`GET /billing/plans` — the same seeded `Plan` rows the billing API
serves — rather than a hardcoded marketing table that could drift from
what a customer is actually charged.

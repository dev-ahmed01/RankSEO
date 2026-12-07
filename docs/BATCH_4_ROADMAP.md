# Batch 4 roadmap (Phases 10-12) — specification only, not implemented

Per CLAUDE.md: "Batch 4 phases 10-12: conversion attribution/
forecasting, agency/CMS connectors, billing/scaling. These are out of
scope now." This document defines architecture boundaries, acceptance
criteria, and dependencies for each phase, as instructed — **no code for
Batch 4 exists or should be written from this document alone**. Treat it
as the brief a future implementation session starts from, written with
the same evidence-first, no-fabrication constraints as every prior
phase.

## Phase 10 — Revenue attribution and forecasting

### What this phase actually needs that doesn't exist yet

RankSEO currently has **zero conversion data anywhere in its schema**.
Every Phase 3/6/8 metric is clicks/impressions/CTR/position from Search
Console — real, but not revenue. CLAUDE.md is explicit throughout:
"No revenue estimates without actual conversion data." Phase 10 cannot
begin with a scoring formula; it must begin with **where real
conversion data comes from**, because without that, this phase is
definitionally impossible to build honestly.

### Architecture boundary

- A new, clearly-provenanced data grain — e.g. `conversion_events`
  (site_id, page_id/url, date, conversion_type, count, value — nullable
  value, since not every conversion has a known monetary value) — fed by
  **an explicit integration the business owner configures**: a GA4
  property, a CRM webhook, or a manual CSV import (mirroring Phase 2.5's
  existing CSV import pattern exactly: downloadable schema, validation,
  preview, rejection report, provenance).
- This grain must stay structurally separate from
  `search_page_daily`/`search_page_query_daily` — joining them is a
  reporting-layer operation (join on page + date), never a write-time
  merge, so each retains its own, independently-auditable provenance.
- Attribution logic (which published change gets credit for a
  conversion change) reuses Phase 6's existing complete-equal-length-
  window comparison and contamination-detection machinery
  (`experiments/statistics.py`, `experiments/contamination.py`) rather
  than inventing a second statistical engine — the same "insufficient
  evidence is a valid, honest outcome" principle applies here with equal
  force, arguably more so, since revenue claims carry more business
  weight than a CTR claim.
- Forecasting (if attempted) must be built on the same
  renormalise-don't-zero, confidence-labelled pattern every other
  scoring module in this codebase uses — a forecast with low confidence
  must say so, never present a point estimate without its uncertainty.

### Acceptance criteria (for whoever implements this)

- No revenue or conversion-rate number appears anywhere in the product
  without a real, imported/connected conversion-data source backing it
  — verified by a test that asserts the absence of any revenue field
  render when no conversion source is configured (an explicit
  "Not measured"-style state, matching Phase 9's AI-visibility pattern).
- At least one real, tested CSV import path for conversion data, with
  the same validation/dedup/rejection-report rigor Phase 2.5's GSC CSV
  import already has.
- Attribution between a specific published metadata/content change and
  a measured conversion change must go through the existing experiment
  engine's window/contamination/confidence machinery, not a new,
  separate comparison method.
- Dedicated tests for: no-conversion-data state, a genuine conversion
  uplift correctly attributed, a confounded/contaminated window
  correctly refusing attribution, and insufficient-evidence handling.

### Dependencies

- Phase 6 (experimentation engine) — reused directly, not reimplemented.
- A real analytics/CRM integration decision from the business (GA4? A
  specific CRM? Manual CSV only, at least initially?) — this is a
  product decision CLAUDE.md does not make for this document, and
  neither does this roadmap; it is the first open question for whoever
  scopes this phase for real.

## Phase 11 — Agency accounts, WordPress, Shopify, and additional CMS integrations

### What already exists to build on

- `packages/connector-sdk` is **already adapter-agnostic by design** —
  plain HTTP + Ed25519 signature verification, no framework assumption
  baked into the manifest protocol itself. Only the Next.js/Node SSR
  example adapter exists today.
- The manifest schema (`schema_version`, `site_id`, `version`,
  `issued_at`, `entries: {url, title, description}`) is already
  framework-neutral.

### Architecture boundary

- **A new adapter per CMS, not a fork of the SDK.** A WordPress adapter
  is a PHP (or Node-via-REST-API) plugin that polls the exact same
  `GET /connector/manifest` endpoint, verifies the same Ed25519
  signature, and applies the override through WordPress's own
  `wp_title`/`wp_head` filters (or Yoast/RankMath's filter hooks, if
  present) — it does not get a different manifest shape or a different
  trust model than the existing SDK.
- A Shopify adapter is constrained by Shopify's own theming
  model (Liquid templates, or a Shopify Function if metafield-driven
  title/description override is preferred) — this needs a design
  decision specific to Shopify's actual extension points, not assumed
  from this document.
- **Agency accounts**: a new relationship above `Workspace`, not a
  replacement for it — an agency user needs to see/switch between
  multiple client workspaces they have a role in, without each client's
  own workspace membership model changing at all. The natural shape is
  a new `agency_memberships` table (agency_user_id, workspace_id, role)
  layered alongside the existing `memberships` table, with the same
  server-side resource checks every tenant-scoped query already uses —
  never a shared cross-tenant query path.

### Acceptance criteria

- A second, real, independently-testable connector adapter (WordPress
  is the natural first choice, given its market share) with its own
  test suite, mirroring `packages/connector-sdk`'s own test rigor.
- An agency user can see and act within multiple client workspaces,
  governed by real per-workspace role checks — a dedicated cross-tenant-
  isolation test suite (mirroring the existing IDOR/role tests from
  Phase 1) proving an agency user with access to workspace A cannot read
  or write workspace B's data without an explicit membership there too.
- No change to the manifest protocol's trust model — a new adapter
  verifies the same signature the existing SDK does, never a weaker or
  adapter-specific verification path.

### Dependencies

- Phase 5 (publishing connector) — the protocol this phase extends.
- Phase 1 (multi-tenancy) — the membership/role model agency accounts
  layer on top of.

## Phase 12 — Billing, subscription management, onboarding, and commercial scalability

### What this phase actually needs that doesn't exist yet

Zero payment processing, zero subscription/plan model, anywhere in this
codebase today. This is the most purely "new product surface" of the
three Batch 4 phases — it has the least to reuse from Phases 1-9.

### Architecture boundary

- **A payment provider integration (e.g. Stripe) at the edge, never a
  home-grown payment processor.** CLAUDE.md's "no paid services"
  constraint was about *this product's own* operating costs (crawling,
  scoring, AI), not about whether RankSEO itself can charge customers —
  a billing phase necessarily involves a real payment provider; that is
  not a contradiction of the earlier constraint.
- A new `subscriptions`/`plans` table scoped to `Workspace` (one
  subscription per workspace, matching the existing tenant boundary
  exactly — never a new, parallel tenant model).
- Plan-gated feature flags (e.g. "Monitor Only on the free tier, live
  publishing on a paid tier") should reuse `PublishingPolicy.mode`'s
  existing enum as the enforcement point wherever directly applicable,
  rather than introducing a second, overlapping gating mechanism.
- Commercial scalability concerns (more workspaces, more sites, more
  concurrent jobs) should be addressed by first re-running this
  project's own benchmark scripts
  (`scripts/benchmark_batch2.py`, `scripts/benchmark_batch3.py`) at a
  multi-tenant scale (many workspaces, not just one large site) before
  assuming the current single-process worker architecture needs to
  change — CLAUDE.md's "no microservice sprawl" constraint still applies
  until a real, measured bottleneck says otherwise.

### Acceptance criteria

- A real (test-mode) payment provider integration with webhook handling
  for subscription lifecycle events (created, payment failed,
  cancelled), each with its own test coverage against that provider's
  documented webhook payloads — mirroring how Phase 2's GSC OAuth
  contract is tested against mocked Google payloads, not a live account.
- Plan limits enforced server-side (never only in the UI) — a direct
  API call that would exceed a plan's limit must be rejected with a
  clear error, tested directly, the same rigor every other
  server-side-enforced constraint in this codebase already gets.
- No change to any existing tenant-isolation guarantee — billing adds a
  new dimension (what a workspace is allowed to do) without weakening
  the existing one (what a workspace can see).

### Dependencies

- Phase 1 (multi-tenancy) — the workspace boundary this phase bills
  against.
- Phase 11, if agency accounts and billing interact (e.g. an agency
  billed once for multiple client workspaces) — a product decision to
  make explicitly before implementation, not assumed here.

## A note on sequencing

These three phases are the least interdependent of any batch so far —
Phase 10 (revenue) and Phase 11 (CMS/agency) can genuinely be built in
either order or in parallel by different people; Phase 12 (billing)
is the one with a soft dependency on Phase 11 only if agency-level
billing is wanted, not a hard blocker otherwise. None of the three
blocks on the others structurally.

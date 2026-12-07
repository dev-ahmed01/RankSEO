# Revenue Intelligence (Phase 10)

## 10.1 — GA4 integration, reusing Phase 2's OAuth infrastructure directly

`rankseo/ga4/oauth.py` does not reimplement PKCE, state binding, or
token encryption — it calls `rankseo/gsc/oauth.py`'s now-generalised
`build_authorize_url`/`exchange_code` (new `provider`/`scope`/
`redirect_uri` parameters, all defaulting to the original Search Console
values, so GSC's own behaviour is unchanged) with GA4's scope
(`analytics.readonly`) and a separate callback path
(`/api/v1/integrations/ga4/callback`). Same Google Cloud OAuth client,
same security properties, a second `IntegrationConnection` row
(`provider="google_analytics"`) — no new connection table needed.

`rankseo/ga4/client.py` (GA4 Data API `runReport`, read-only) follows
`gsc/client.py`'s exact discipline: bounded pagination, retry with
jitter, every report filtered to `sessionDefaultChannelGroup = "Organic
Search"` so every row is already organic-only, the same scoping
Search Console's own impressions already have.

**Not live-verified** — same honest status as GSC (`docs/GOOGLE_OAUTH_SETUP.md`):
the OAuth wrapper reuses already-tested logic, but a live GA4 property
sync has not been exercised against a real Google account in this
environment. Do not claim otherwise.

## 10.2 — Conversion intelligence: the qualification problem, solved explicitly

The exact problem CLAUDE.md calls out ("do not treat every WhatsApp
button click as a qualified enquiry") is solved with one small table,
`ConversionGoalMapping` (site_id, source_event_name → conversion_type,
is_qualified): a business explicitly maps "whatsapp_click" to
`enquiry`/unqualified and "booking_confirmed" to `booking`/qualified.
An **unmapped** event name defaults to `enquiry`/unqualified — visible,
auditable, never silently promoted to qualified and never silently
dropped.

Three ingestion paths feed the same `ConversionEvent` table and the same
classification step: GA4 key events (via the sync job), a CSV import
(not yet built as a dedicated endpoint this batch — tracked in
`docs/FEATURE_COMPLETENESS.md`), and an authenticated webhook
(`POST /sites/{id}/conversions/webhook`). The webhook is HMAC-SHA256
signed over the raw body plus a timestamp (replay window: 5 minutes),
using a per-site secret only ever shown once at creation/rotation — the
same "shown once, hash/encrypt at rest" discipline every other credential
in this codebase already follows. Deduplication is structural:
`UniqueConstraint(site_id, source, external_id)` on `ConversionEvent`
means a replayed webhook delivery can never create a second row.

## 10.3 — Attribution: observed correlation, explicitly not causation

`rankseo/revenue/attribution.py::page_commercial_performance` joins GA4
page-daily data with Search Console page-daily data **on page + date
window** — a real, bounded, same-time-period correlation. It is **not**
query-level: this module never joins a specific Search Console keyword
to a specific conversion, because CLAUDE.md is explicit that doing so
would be an unsupported causal claim. A page with Search Console data but
no GA4 sessions in the window is excluded from the result entirely —
that is an honest coverage gap, never reported as a zero.

## 10.4 — Commercial opportunity prioritisation: bounded, never primary

`rankseo/revenue/opportunities.py::commercial_adjustment_for` follows
the exact pattern Batch 2.1 established for wiring the learning engine
into Phase 4 (`experiments/learning.py::strategy_ranking_adjustment`): a
bounded (±8/100) adjustment applied to an *already-computed* Phase 3
score, never a replacement score, and checked against
`Opportunity.is_excluded` **first** — an excluded opportunity gets a
`0.0` adjustment unconditionally, confidence `"not_applicable"`,
regardless of how much revenue the page generates. A site with no
conversion data gets a `0.0` adjustment on every opportunity — the
neutral default, not a guess.

## 10.5 — Forecasting: three scenarios, never a guarantee

`rankseo/revenue/forecasting.py::compute_forecast` always returns
conservative/baseline/optimistic scenarios (documented, editable
CTR-uplift assumptions: 5%/15%/30%), each independently gated on the
site having at least 28 days of real Search Console history — below
that, `scenarios == {}` and `is_provisional == True`, a visible
"insufficient data" state, never a fabricated number. No revenue/
conversion projection is ever produced without an explicit, user-
supplied conversion rate and revenue-per-conversion — these are not
invented defaults.

## 10.6 — ROI reporting: combines existing data, invents nothing new

`rankseo/revenue/reporting.py::build_roi_report_csv` is a CSV of metrics
this codebase already computes elsewhere (Search Console clicks/
impressions, GA4 sessions/conversions/revenue, accepted opportunities,
published metadata versions, resolved technical issues, concluded
experiments, qualified conversions, user-entered `SeoCostEntry` rows) —
no new metric is invented for the report. ROI is labelled `"observed"`
only when both real revenue and a real user-entered cost exist for the
period; otherwise it is labelled `"unavailable"`, never estimated.

## 10.7 — Dashboard: one combined page, not seven separate screens

CLAUDE.md's Phase 10.7 lists seven distinct screens (overview,
conversion intelligence, landing page performance, opportunity queue,
forecasting workspace, attribution settings, integration management,
reporting). Given this batch's scope across three entire phases, this
was deliberately built as **one combined Revenue Intelligence page**
(`apps/web/src/app/revenue/page.tsx`: GA4 connect/sync, forecast with
editable assumptions, commercial landing-page performance table, ROI CSV
download) covering the same real, persisted data rather than seven
thinner screens. Commercial opportunity prioritisation is visible
through the existing Opportunities screen's `score_components.commercial_evidence`
block, not a separate queue. A conversion-mappings management UI and a
dedicated attribution-settings screen are not built this batch — the API
(`/sites/{id}/conversions/mappings`) exists and is tested; only the
dedicated UI for it is deferred. Tracked in `docs/FEATURE_COMPLETENESS.md`.

## Tests

`apps/api/tests/test_revenue_intelligence.py`, 18 tests: GA4 ingestion
idempotency and page-matching (including the honest "unmatched page
stays unlinked" case), conversion classification (unmapped→unqualified,
mapped→qualified per configuration), dedup, page-URL resolution (a real
bug — stripping scheme/host from a full URL, not just the query string —
was caught and fixed by this exact test), tenant isolation, attribution's
both-sources-required rule, forecasting's insufficient-data and
three-scenario paths, commercial adjustment's exclusion-respects-first
rule and bounded-positive-adjustment path, and ROI reporting's
observed-vs-unavailable labelling.

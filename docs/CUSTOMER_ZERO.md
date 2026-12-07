# Customer Zero onboarding: Workspace by Emlen and Accom by Emlen

**What this document is not**: an inspection of Workspace by Emlen's or
Accom by Emlen's actual production architecture. This session has no
access to either product's codebase, hosting, or deployment pipeline —
per the brief's own instruction not to assume their architecture without
inspecting it, this guide is written **generically**, for any
already-live website, with the two places Accom specifically needs
different configuration called out explicitly (its London exclusion,
§4). Before onboarding either site for real, whoever has access to their
actual infrastructure must walk through §7 (the connector install step)
against their real deployment — that step cannot be completed sight
unseen.

**Starting mode for both: Monitor Only.** This is not a policy choice
layered on top of the product — `PublishingPolicy.mode` defaults to
`monitor_only` for every newly registered site
(`rankseo/models.py`), and RankSEO never changes that default itself.
Nothing publishes anything to either site until a human explicitly
changes this, and even then `approval_required` (the next step up) still
requires a human to approve each individual change before it goes live.
Do not set either site's mode to `policy_based_automation` as part of
this onboarding.

## 1. Register and verify the websites

1. Sign in, create (or select) the workspace for each business.
2. **Websites → Register website**: enter the site's canonical HTTPS
   origin and URL prefix (e.g. `https://workspace.example.com/` or a
   specific subpath, if only part of the site is in scope).
3. Choose a verification method and complete it before anything else
   proceeds — RankSEO will not crawl or sync an unverified site:
   - **`.well-known` file** — publish the shown token at
     `https://<site>/.well-known/rankseo-site-verification.txt`. Fastest
     if whoever controls deployment can add one static file.
   - **DNS TXT record** — add the shown
     `rankseo-site-verification=<token>` TXT record. No deployment
     access needed, just DNS access.
   - **Google Search Console property** — only if Search Console is
     already connected (§2) *and* an owner explicitly ticks "I am
     authorised to have RankSEO analyse this website." Google property
     access by itself is never sufficient — this is enforced in code.
4. Confirm the site shows **Verified** before continuing.

## 2. Connect Search Console (optional, recommended)

Follow `docs/GOOGLE_OAUTH_SETUP.md` in full. If Search Console access
isn't available yet, skip to §3 — the CSV import path (Phase 2.5) works
completely without it, and can be switched to live sync later without
losing any imported history (both are stored as separate, clearly
labelled grains, never merged or conflated).

## 3. Configure the business profile *before* the first crawl

**Settings → Business profile**, for each site:

- Business name, category, locale.
- **Served services** and **served cities/countries** — this is what
  the relevance engine (`intelligence/relevance.py`) uses to decide
  whether a query is even plausibly relevant; leaving this empty means
  every relevance score stays low and most things end up in "review
  required" rather than confidently scored.
- **Excluded locations** and **excluded services** — hard blocks,
  applied *before* any scoring, impossible to override by score alone.
  This is where Accom's London exclusion goes (§4).
- Optional conversion goals, brand terms, synonyms.

Filling this in accurately *before* the first crawl and opportunity run
matters: relevance scoring, content gap detection, geographic
intelligence, and competitive gap detection (Phases 3, 8, 9) all read
this profile directly. An inaccurate profile produces plausible-looking
but wrong recommendations — not a bug, just the natural consequence of
feeding the relevance engine incorrect facts.

## 4. Accom-specific: the London exclusion

Accom must exclude London from commercial optimisation recommendations.
Concretely, in Accom's business profile:

```
excluded_locations: ["London"]
```

What this actually does, end to end, verified by this project's own
test suite against exactly this scenario (the student-accommodation
fixture excluding London is the canonical test case running through
Phases 3, 4, 8, and 9):

- **Phase 3 (opportunities)**: any query cluster whose terms name
  London is marked `is_excluded` and its score is forced to 0/never
  computed as a positive opportunity, *regardless* of how much observed
  search demand it shows — including when London is the single
  highest-impression place name in the data. The demand is still
  visible (never hidden), just never treated as an opportunity.
- **Phase 4 (metadata generation)**: no metadata candidate naming
  London as a served location can pass validation.
- **Phase 8 (content gaps/internal linking)**: a page whose own title/
  H1/URL names London can never receive a content gap brief or be the
  destination of an internal link recommendation.
- **Phase 9 (geographic intelligence)**: London's `GeographicEntity` row
  is `is_served=false`, `is_excluded=true`, with its real observed
  impressions preserved and reported in a separate "excluded locations"
  dashboard section — visible for awareness, never actionable as a
  target.

If Accom later decides to serve London, this is a one-line profile
change (`excluded_locations: []`) and every downstream module picks up
the new, correctly-relaxed rule on its next run — no code change.

## 5. Crawl, review technical findings, and gate everything on Monitor Only

1. **Pages → Start crawl.** Respects robots.txt, the configured page
   budget (default 1,000) and rate limit (default 2 req/s) — tune these
   in the crawl configuration if the real site is larger or the host is
   more rate-sensitive than the defaults assume.
2. **Technical SEO → Run audit** once the crawl finishes. Review the
   health score breakdown and the issue queue — every finding has a
   severity, confidence, affected page count, and a plain-text
   remediation suggestion. Nothing here is ever auto-applied; issue
   status changes (reviewed → fix proposed → ... → resolved) are a
   human workflow, not automation.
3. **Search Intelligence** → sync (if Search Console is connected) or
   import a CSV export, then **Opportunities → Run detection**.

## 6. Review the new intelligence modules before generating anything

- **Opportunities**: the scored queue. Check the Excluded Queries report
  specifically for Accom — this is the direct, visible proof the London
  exclusion is actually working on real data, not just in a test
  fixture.
- **Content Intelligence**: gap briefs (missing coverage on a page that
  genuinely has real search demand) and content decay diagnoses
  (page-level decline, classified by cause — never presented as a
  confirmed root cause without review).
- **Internal Linking**: recommendations from topically similar pages to
  weakly-linked ones. Suggestion-only — see `docs/INTERNAL_LINKING_ENGINE.md`
  for exactly why automatic application isn't built yet.
- **Optimisation → Generate** metadata candidates for specific
  opportunities once you're satisfied the above looks right on real
  data, not the demo fixture. Review generated candidates in the
  Optimisation screen before approving any of them — approval is a
  distinct, explicit step from generation.

## 7. Install the server-side connector (only once ready to actually publish anything)

This step cannot be completed without access to each site's real
deployment, and should not happen until Monitor Only has run long enough
to build confidence in the recommendations themselves.

1. **Integrations → Connector** on the RankSEO dashboard generates a
   site-specific Ed25519 public key and a scoped bearer credential.
2. Whoever controls each site's deployment installs
   `packages/connector-sdk` (a real, independently-testable npm
   package — see `docs/CONNECTOR_SDK.md`) into their actual server-side
   rendering path, configuring the public key **out of band** (copied
   into their own deployment config, never fetched at runtime over the
   same channel it authenticates).
3. The connector polls `GET /connector/manifest` on its own schedule
   (a background interval, never inside a request handler —
   `lookup()` itself is synchronous, local, and now O(1) regardless of
   manifest size, per the connector-sdk performance fix in Batch 2.1),
   verifies the Ed25519 signature, and caches the result.
4. **Validate server-rendered metadata**: with the connector installed
   but the publishing policy still at Monitor Only (or
   `approval_required` with nothing yet approved), confirm the site's
   own rendered HTML is completely unaffected — the connector must have
   zero effect until a real manifest with real entries exists. Only
   after that is confirmed should the first metadata version actually
   be approved and published, and the published page's live HTML
   checked directly (`curl` or browser view-source) against what the
   Publishing dashboard says was published.
5. **Rollback**: the Publishing dashboard's rollback action issues a new,
   higher-versioned manifest restoring the prior content — tested
   directly in this project's own test suite
   (`test_publishing_connector.py`), and safe to use the first time it's
   needed for real without any additional setup.

## 8. Real-world experiment framework

Once at least one metadata change has actually been published (§7), an
experiment can measure whether it helped — using the Phase 6 engine
exactly as built, with its actual, real constraints below, not invented
ones:

- **Page selection**: a page that has been genuinely stable otherwise
  during the observation window — no simultaneous content rewrite,
  no concurrent technical fix, nothing else changing that could confound
  the result. The engine's own contamination detection
  (`experiments/contamination.py`) checks for this automatically, but
  picking an already-stable page in the first place avoids relying on
  that check catching a problem after the fact.
- **Baseline requirements**: a complete, equal-length prior window
  (default 28 days) with real Search Console data already present for
  that page — an incomplete or missing baseline produces
  `insufficient_evidence`, not a fabricated baseline.
- **Control-group eligibility** (if using `controlled_group` mode, not
  `single_page_observational`): at least 2 control pages for the
  cluster-robust variance calculation to apply properly
  (`MIN_CONTROL_PAGES_FOR_CLUSTER_VARIANCE` in `experiments/statistics.py`)
  — fewer than 2 still runs, but the confidence is downgraded
  accordingly rather than overstated. Control pages must themselves stay
  genuinely unchanged for the whole window, or they get flagged as
  contaminated and the experiment is marked compromised rather than
  silently biased.
- **Minimum evidence**: impressions below the engine's own sparse-data
  threshold produce `insufficient_evidence` as a first-class, honest
  outcome — not a forced decision.
- **Approval process**: unchanged from any other publish — a human
  approves the recommendation, publishes it, and *then* starts the
  experiment against that published version. The experiment itself
  never gates or blocks the publish.
- **Search Console reporting delay**: Google's own data typically has a
  few days' lag before it's "final" (`RANKSEO_GSC_FINAL_DATA_LAG_DAYS`,
  default 3) — the engine only ever compares complete, settled windows
  against each other, never an in-progress one against a finished one.
  Budget real calendar time for this; it is not configurable away.
- **Recrawl uncertainty**: Google's own re-crawl and re-indexing timing
  for a changed page is not something RankSEO controls or can predict —
  a published change may take an unknown number of days before Google's
  own crawlers even see it, let alone before any ranking/CTR effect
  could show up in Search Console data. This is a real-world constraint
  on how soon an experiment's observation window can meaningfully start,
  not a product limitation.
- **Observation periods**: default 28 days, extendable up to
  `MAX_WINDOW_EXTENSIONS` (2) before the engine forces a terminal
  `insufficient_evidence`/human-review outcome rather than extending
  indefinitely (the sequential-testing-inflation guard from Batch 2.1's
  statistical audit).
- **Conversion tracking**: this engine measures clicks/impressions/CTR/
  position from Search Console only. It has no conversion data and
  makes **no revenue or conversion-rate claim whatsoever** — CLAUDE.md
  is explicit that no revenue estimates may be produced without actual
  conversion data, and none exists here. If Workspace or Accom want a
  conversion-tied read on these changes, that requires their own
  analytics/conversion data joined in separately — out of scope for
  this engine as built.
- **Success criteria**: the engine's own decision vocabulary
  (`improved`, `declined`, `no_effect`, `experiment_compromised`,
  `insufficient_evidence`) — not a project-invented percentage target.
  **No expected uplift percentage is specified here, deliberately** —
  CLAUDE.md explicitly forbids inventing one, and this document doesn't
  either. Whether a measured `improved` result is "big enough to matter"
  for Workspace or Accom specifically is a business judgement for them
  to make per page, informed by the actual effect size and confidence
  the engine reports, not a number this document can supply in advance.
- **Rollback criteria**: a `declined` or `experiment_compromised` decision
  with the engine's own recommended action is `rollback` for a clearly
  negative result, or `extend`/`investigate` for an ambiguous one —
  reviewed by a human before acting, same as every other state change in
  this product.

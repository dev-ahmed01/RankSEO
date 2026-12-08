# WordPress Connector (Phase 11.4)

`packages/wordpress-connector/rankseo-connector/` — a real, structured
WordPress plugin, not a stub. **Runtime-validated** against a genuine,
disposable local WordPress + MySQL + PHP 8.2 Docker environment
(`infra/docker-compose.wordpress-test.yml`, not part of the product's
own deployment — a throwaway test harness only). Two real compatibility
bugs were found this way and are fixed in the committed source (below).
What follows records exactly what was run and what was not; nothing
here is claimed beyond what was actually executed and observed.

## What it implements

- Same manifest protocol as `packages/connector-sdk` (the Node/Next.js
  reference): fetches `GET /connector/manifest` with a bearer
  credential, verifies the Ed25519 signature over the canonical JSON
  payload, caches the result, refuses to apply anything whose signature
  doesn't verify or whose version isn't strictly greater than the
  cached one.
- **Polling, not per-request fetching**: `wp_schedule_event` registers
  a 5-minute WP-Cron hook; the manifest is only ever fetched there, never
  inside a page render. `RankSEO_Client::lookup()` (called from the
  title/meta-description filters) only ever reads the cached WordPress
  option — no network call, no database write, on the request path.
- Standard, documented WordPress hooks only: `document_title_parts`
  (the supported title-override filter since WP 4.4), `wp_head` (for
  the meta description, since WordPress core has no built-in meta
  description mechanism to filter). No core file is modified.
- **Yoast SEO / Rank Math compatibility, by filter, not by
  disabling anything**: `wpseo_title`/`wpseo_metadesc` and
  `rank_math/frontend/title`/`rank_math/frontend/description` are
  hooked directly, so RankSEO's value takes effect even with either
  plugin active, without needing the site owner to turn off that
  plugin's title feature. The meta-description `wp_head` fallback
  checks `defined('WPSEO_VERSION')` / `defined('RANK_MATH_VERSION')`
  at runtime and skips rendering if either is active, specifically to
  avoid a duplicate `<meta name="description">` tag. **This gate's logic
  was code-reviewed and the no-plugin-installed path was directly
  confirmed (exactly one `<meta name="description">` tag rendered, never
  zero or two); the actual Yoast/Rank Math filter hooks (`wpseo_title`
  etc.) were not exercised against a real installation of either plugin
  — neither was installed in this test environment. Still an open item.**
- Credential revocation / connection health / deployment
  acknowledgement: the settings screen (Settings → RankSEO Connector)
  shows the cached manifest's version and apply time, or an honest "Not
  yet connected" state; a heartbeat POST fires after every successful
  manifest apply (fire-and-forget, never blocking the cron run).

## PHP ⟷ Python canonical-JSON compatibility — now genuinely proven, not just reasoned

Signature verification only works if PHP's serialisation of the
manifest payload byte-for-byte matches
`rankseo/publish/manifests.py::canonical_bytes` (Python's
`json.dumps(payload, sort_keys=True, separators=(",", ":"),
ensure_ascii=True)`) — the exact same constraint
`packages/connector-sdk/src/canonical.ts` documents and solves for
Node. `RankSEO_Client::canonical_json()` recursively sorts every
associative array's keys (PHP's `json_encode` never does this on its
own) and passes `JSON_UNESCAPED_SLASHES` (PHP escapes `/` as `\/` by
default; Python does not).

**This was executed for real this session**, against a live RankSEO API
container and a live WordPress container on a shared Docker network: a
real connector installation and bearer credential were created through
the actual `/sites/{id}/connector/install` and
`/sites/{id}/connector/credentials` endpoints, the WP-Cron hook was
triggered directly (`wp cron event run rankseo_connector_fetch_manifest`),
and the plugin fetched, canonicalised, and Ed25519-verified a real
payload signed by the real Python backend — `verify_signature()`
returned `true` against genuine data, and the cached manifest option
matched the fetched payload exactly. The byte-for-byte compatibility
claim above is now a tested fact, not a reasoned-through assumption.

## Two real bugs found and fixed this session

Both were found by actually applying a fetched/cached manifest against
a running WordPress instance and checking the rendered page, not by
reading the code:

1. **The homepage could never receive a metadata override.**
   `RankSEO_Client::current_url()`'s original `home_url(add_query_arg(array(), $wp->request))`
   produces no trailing slash for the front page (`$wp->request` is
   `''` there), e.g. `http://example.com`. But RankSEO's own
   normaliser (`rankseo/crawl/urls.py::normalise_url`) sets an empty
   path to `"/"`, so every homepage URL a real manifest ever contains
   is stored *with* a trailing slash, e.g. `http://example.com/`. The
   two never matched. **Fixed**: `current_url()` now calls
   `trailingslashit()` specifically for the front-page case, confirmed
   by re-fetching and finding the homepage's title/description applied
   correctly afterward.
2. **Every page resolved to the same lookup key under WordPress's
   default "Plain" permalink structure.** `$wp->request` (the
   pretty-permalink path) is empty for *every* URL when a site uses
   query-string permalinks (`/?p=123`), not just the front page — so
   without a fix, a real manifest entry for the homepage would be
   silently applied to every other page on the site too. Confirmed
   directly: a second real page showed the homepage's title and
   description before the fix. **Fixed**: `current_url()` now checks
   `is_front_page()` and, for a non-front-page request with an empty
   `$wp->request`, rebuilds the lookup URL from the real query string
   (`$_SERVER['QUERY_STRING']`) instead — confirmed afterward: the
   homepage and a second page each correctly received their own,
   distinct override, and a third, unmapped page correctly fell
   through to its native title with no injected description.

Sites using pretty (path-based) permalinks were never affected by bug
2 — only the specific combination of default/plain permalinks is.

## What was validated this session, and how

| Behaviour | Result |
|---|---|
| Plugin activation on real WordPress (PHP 8.2, `sodium` loaded) | **Pass** — no fatal error, no PHP warning beyond an unrelated pre-existing uploads-directory permission note |
| Website connection (real `/connector/install` + `/connector/credentials` calls, cron fetch) | **Pass** |
| Signed manifest verification against a payload the real Python backend signed | **Pass** — see above |
| Metadata application (title + meta description) on the homepage | **Pass**, after fix #1 |
| Metadata application on a second, distinct page | **Pass**, after fix #2 |
| Native metadata fallback (a real page with no manifest entry) | **Pass** — own title shown, no injected description |
| Offline behaviour (API container stopped, cron fetch attempted) | **Pass** — fetch failed silently, last-known-good manifest kept, site kept rendering correctly |
| Credential revocation (revoked via the real `/connector/credentials/{id}/revoke` route, then re-fetched) | **Pass** — server returned 401, plugin again kept the last-known-good manifest and did not crash |
| Duplicate meta-description prevention | **Partially validated** — confirmed exactly one tag renders with no SEO plugin active; the Yoast/Rank Math suppression branch itself was not exercised (neither plugin was installed in this test environment) |
| Rollback (a republished, higher-versioned manifest restoring prior content) | **Not independently re-tested this session** — the version-must-strictly-increase replay-protection check is a direct integer comparison, code-reviewed, and the equivalent server-side rollback mechanism has its own real test coverage in `test_publishing_connector.py` |

## Packaging

The installable ZIP was built **after** the above validation succeeded,
per this project's own packaging rule:

```bash
cd packages/wordpress-connector
python3 -c "
import zipfile, os
with zipfile.ZipFile('rankseo-connector.zip', 'w', zipfile.ZIP_DEFLATED) as zf:
    for root, _, files in os.walk('rankseo-connector'):
        for f in files:
            p = os.path.join(root, f)
            zf.write(p, p)
"
```

(`zip` itself isn't installed in every dev shell; the Python one-liner
above is the reproducible equivalent and is what actually produced the
committed build.) The `.zip` output itself is gitignored
(`packages/wordpress-connector/*.zip`) — a build artifact, rebuilt from
source on demand, not committed to the repository.

## Still open before a real production rollout

1. Test against a real Yoast SEO and a real Rank Math installation
   specifically (the filter-hook code exists and is reasoned through,
   but the actual suppression branch was never exercised live).
2. Test on a real pretty-permalinks WordPress site matching a real
   RankSEO-crawled site's actual URL structure end-to-end (this session
   validated plain permalinks directly, pretty permalinks only via the
   unchanged original code path's own reasoning — not a live page).
3. A real rollback rehearsal against a live WordPress instance (the
   mechanism is proven server-side; the plugin's handling of a second,
   higher-versioned fetch replacing a first was not independently
   re-run this session after the fixes above, though nothing in the
   fix touches that logic).

Tracked in `docs/FEATURE_COMPLETENESS.md`.

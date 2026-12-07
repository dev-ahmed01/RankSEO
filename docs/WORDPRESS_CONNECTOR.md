# WordPress Connector (Phase 11.4)

`packages/wordpress-connector/rankseo-connector/` — a real, structured
WordPress plugin, not a stub. **Not yet tested against a live WordPress
installation** — no WordPress environment exists in this development
session. Do not package this as a tested release; do not claim live
validation anywhere this plugin is referenced.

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
  avoid a duplicate `<meta name="description">` tag — CLAUDE.md's own
  requirement. **This compatibility is implemented per each plugin's
  own documented filter hooks, but has not been verified against a
  real, active installation of either plugin.**
- Credential revocation / connection health / deployment
  acknowledgement: the settings screen (Settings → RankSEO Connector)
  shows the cached manifest's version and apply time, or an honest "Not
  yet connected" state; a heartbeat POST fires after every successful
  manifest apply (fire-and-forget, never blocking the cron run).

## PHP ⟷ Node canonical-JSON compatibility (the one subtle correctness risk)

Signature verification only works if PHP's serialisation of the
manifest payload byte-for-byte matches
`rankseo/publish/manifests.py::canonical_bytes` (Python's
`json.dumps(payload, sort_keys=True, separators=(",", ":"),
ensure_ascii=True)`) — the exact same constraint
`packages/connector-sdk/src/canonical.ts` documents and solves for
Node. `RankSEO_Client::canonical_json()` recursively sorts every
associative array's keys (PHP's `json_encode` never does this on its
own) and passes `JSON_UNESCAPED_SLASHES` (PHP escapes `/` as `\/` by
default; Python does not). PHP's `json_encode` already escapes non-ASCII
to `\uXXXX` by default, matching `ensure_ascii=True` without an extra
flag. **This has been reasoned through carefully but not executed
against a real signed manifest** — no PHP interpreter was available in
this development environment to run it. Before relying on this in
production, fetch one real manifest and confirm the signature verifies.

## Required before packaging/distributing this plugin

1. A real WordPress installation (local or staging), PHP ≥ 7.4 with the
   `sodium` extension (bundled by default since PHP 7.2).
2. Install and activate the plugin; confirm the settings screen saves.
3. Point it at a real (or the Batch 2 demo fixture's) RankSEO site with
   a connector installed; confirm the WP-Cron hook actually fires
   (`wp_next_scheduled('rankseo_connector_fetch_manifest')`) and a real
   manifest fetch succeeds — this is the one step that actually proves
   the canonical-JSON compatibility claim above.
4. Install Yoast SEO, then Rank Math, each on a clean test site, and
   confirm no duplicate meta description tag and the correct title
   renders.
5. Only after all four pass: build the installable ZIP
   (`zip -r rankseo-connector.zip rankseo-connector/`).

None of this has been done yet. Tracked in `docs/FEATURE_COMPLETENESS.md`.

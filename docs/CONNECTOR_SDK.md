# Connector SDK (Phase 5)

Package: `packages/connector-sdk` (`@rankseo/connector-sdk`). Published
nowhere yet — it is built, tested, and ready for a customer site to
`npm install` from this repository's path or a future registry publish, per
the build contract's instruction not to deploy or publish externally in
this batch.

## Why a pull model, not a push

RankSEO never sends code, markup, or a write request to a customer's
server. The connector *pulls* a signed manifest on its own schedule, over a
connection it initiates, authenticated by a credential it already holds.
This means:

- A compromised RankSEO account can at most have its own manifest signed
  incorrectly — it can never reach into a customer's server process.
- A customer's own outage or network policy can only ever cause the
  connector to keep serving its last-known-good manifest; it cannot cause
  RankSEO to attempt a write that then fails destructively.
- There is exactly one path by which customer-facing text changes: the
  connector's own `generateMetadata`/SSR call reading `lookup()`. No
  background job, migration, or admin action in this codebase writes to a
  customer's live site directly.

## What ships

- `src/canonical.ts` — a deterministic JSON serialiser that matches the
  backend's `json.dumps(sort_keys=True, ensure_ascii=True,
  separators=(",",":"))` byte-for-byte, including surrogate-pair escaping
  for non-ASCII text. Signature verification is only meaningful if both
  sides serialise identically; this is the reason it is hand-written rather
  than `JSON.stringify`.
- `src/signature.ts` — Ed25519 verification using Node's built-in `crypto`
  (no third-party cryptography dependency). A raw 32-byte public key is
  wrapped in the fixed 12-byte Ed25519 SPKI/DER prefix to build a
  `KeyObject`; this is a standard container format, not a different
  algorithm, so it verifies signatures produced by the backend's own
  `cryptography`-based Ed25519 signer.
- `src/client.ts` (`ConnectorClient`) — fetch, verify, cache, replay-check,
  look up, heartbeat, acknowledge. See its docstrings for the exact replay
  rule: a fetched manifest whose version is not strictly greater than one
  already applied is refused and the previous cache is left untouched.
- `src/store.ts` — `InMemoryManifestStore` (default) and
  `FileManifestStore` (persists to a local JSON file so a process restart
  does not lose the last-known-good manifest).
- `examples/nextjs-example/` — `instrumentation.ts` starts a background
  refresh once per server process; `app/blog/[slug]/page.tsx` shows
  `generateMetadata` reading `lookup()` with an explicit fallback to the
  page's own native metadata. This is genuinely server-side: the override
  becomes part of the HTML Next.js renders, not a client-side
  `document.title` rewrite that a crawler's renderer might never see
  (which would also be indistinguishable from cloaking).

## Tests (`npm test`, vitest)

16 tests, 3 files, all passing:

- `canonical.test.ts` — key-order independence, exact byte output, and a
  **cross-language fixture**: a payload canonicalised and signed by the
  real Python backend, asserted against the exact expected JS output.
- `signature.test.ts` — verifies a genuine signature produced by the real
  backend (not a self-signed fixture); rejects a tampered payload, a wrong
  key, and malformed input, all without throwing.
- `client.test.ts` — fetch/verify/cache; upgrading to a newer version;
  idempotent re-fetch of an unchanged version; **replay protection**
  (refusing an older version once a newer one has been applied, with the
  cache left unaffected); signature-rejection leaving the previous cache
  unaffected; persistence through a `ManifestStore` surviving a simulated
  process restart; heartbeat/acknowledge request shapes.

`npx tsc --noEmit` and `npx tsc -p tsconfig.json` (the real build, emitting
`dist/`) both pass cleanly. 0 npm audit vulnerabilities.

## Operational notes for a real integration

- The public key is configured once, out of band, from the RankSEO
  dashboard's connector-install screen into the site's own deployment
  configuration. It is never fetched at runtime from the same channel it
  authenticates.
- Fetching happens on a background interval (the example uses 5 minutes,
  itself just a deployment default) started once per server process — never
  inside a request handler. `lookup()` is synchronous and local.
- A key rotation (`POST /sites/{id}/connector/rotate-key`) invalidates the
  old public key for verification immediately; the connector must be given
  the new key before it can trust any manifest signed after the rotation —
  this is documented, not automatic, since the key is intentionally never
  transmitted over the connector's own channel.

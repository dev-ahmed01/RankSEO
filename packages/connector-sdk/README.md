# @rankseo/connector-sdk

The connector SDK used to apply RankSEO-approved metadata changes to a
site's actual server-rendered HTML. It has exactly three jobs:

1. **Fetch** a signed manifest from RankSEO (`GET /connector/manifest`).
2. **Verify** it with Ed25519 before trusting a single byte of it.
3. **Cache** it in memory (and optionally to disk) so your request handlers
   can look an override up with no network call and no added latency.

It never executes, renders, or forwards anything from the manifest beyond
plain `title`/`description` strings — there is no field through which
markup, a script, or a redirect could travel, by schema, not by a
validation rule that could be bypassed.

## Install

```bash
npm install @rankseo/connector-sdk
```

## Security model — read this before wiring it in

- **The public key is configured out of band.** Copy it once from the
  RankSEO dashboard into your own deployment's environment configuration
  (e.g. `RANKSEO_PUBLIC_KEY`). Never fetch it from RankSEO at request time —
  trusting a key delivered over the same channel it's meant to authenticate
  would make verification meaningless.
- **Every manifest fetch is verified before being trusted.**
  `ConnectorClient.fetchManifest()` throws `ManifestVerificationError` on a
  bad signature and leaves whatever was previously cached completely
  untouched.
- **Replay protection is enforced independently of the server.** A fetched
  manifest whose `version` is not strictly greater than one already applied
  is refused with `ManifestReplayError` — even if your RankSEO credential or
  network path were ever compromised, this client-side check is a second,
  independent line of defence.
- **No network call belongs on the request path.** `lookup()` only reads
  the manifest already cached in memory. Fetching happens on a background
  interval you control (see `examples/nextjs-example`) — RankSEO being slow
  or briefly unreachable can never slow down or break a real page request.
- **Offline-by-default.** Pass a `FileManifestStore` (or your own
  `ManifestStore`) so the last-known-good manifest survives a process
  restart; the site keeps serving exactly what it already was, with no
  RankSEO dependency on the critical path at all.

## Quick start

```ts
import { ConnectorClient, FileManifestStore } from "@rankseo/connector-sdk";

const client = new ConnectorClient({
  apiBaseUrl: "https://app.rankseo.example/api/v1",
  credential: process.env.RANKSEO_CONNECTOR_TOKEN!,
  publicKey: process.env.RANKSEO_PUBLIC_KEY!,
  store: new FileManifestStore("/var/lib/myapp/rankseo-manifest.json"),
});

await client.init();          // restore the last-known-good manifest, if any
await client.fetchManifest(); // then fetch the current one (run this on a timer, not per request)

const override = client.lookup("https://example.com/blog/my-post");
const title = override?.title ?? nativeTitle;
```

See `examples/nextjs-example/` for a complete Next.js App Router
integration using `instrumentation.ts` to start the background refresh and
`generateMetadata` to apply an override server-side, with a documented
fallback to the page's own native metadata whenever no override exists.

## API

- `new ConnectorClient(options)` — `apiBaseUrl`, `credential`, `publicKey`,
  optional `store` (defaults to in-memory only).
- `client.init()` — load the persisted manifest, if any, before the first
  fetch completes.
- `client.fetchManifest()` — fetch, verify, and cache the current manifest.
  Throws `ManifestVerificationError` or `ManifestReplayError` rather than
  ever silently applying something untrusted or stale.
- `client.lookup(url)` — the cached override for a URL, or `undefined`.
- `client.getCached()` — the raw cached manifest and when it was applied.
- `client.heartbeat(detail?)` / `client.acknowledge(versionNumber, applied)`
  — tell RankSEO the connector is alive and which version it has applied.
- `verifyManifestSignature(publicKey, payload, signature)` and
  `canonicalBytes(payload)` are exported directly if you need to verify a
  manifest outside the `ConnectorClient` (e.g. in a separate validation
  step of your own CI/CD pipeline).

## Development

```bash
npm install
npm test        # vitest — includes fixtures signed by the real Python backend
npm run build    # emits dist/
npm run typecheck
```

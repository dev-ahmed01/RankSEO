/**
 * Wires the RankSEO connector into a Next.js App Router site.
 *
 * This module is imported once per server process (Next.js module caching
 * guarantees that), so `client` and the refresh interval below are process
 * singletons — never created per-request. The manifest fetch itself runs
 * on a background timer, never inside a request handler, so a slow or
 * unreachable RankSEO API can never add latency to a customer's page load;
 * `generateMetadata` below only ever reads the already-cached manifest.
 */
import { ConnectorClient, FileManifestStore } from "@rankseo/connector-sdk";

export const rankseoClient = new ConnectorClient({
  apiBaseUrl: process.env.RANKSEO_API_BASE_URL ?? "https://app.rankseo.example/api/v1",
  credential: requireEnv("RANKSEO_CONNECTOR_TOKEN"),
  // Copied once from the RankSEO dashboard at connector-install time, into
  // this deployment's own configuration — never fetched from RankSEO itself.
  publicKey: requireEnv("RANKSEO_PUBLIC_KEY"),
  store: new FileManifestStore(process.env.RANKSEO_MANIFEST_CACHE_PATH ?? "/tmp/rankseo-manifest.json"),
});

function requireEnv(name: string): string {
  const value = process.env[name];
  if (!value) {
    throw new Error(`${name} is required to run the RankSEO connector.`);
  }
  return value;
}

let started = false;
const REFRESH_INTERVAL_MS = 5 * 60 * 1000; // 5 minutes — a deployment default, not fixed by RankSEO

/**
 * Call once at server startup (e.g. from `instrumentation.ts`). Loads the
 * last-known-good manifest from disk immediately, then refreshes on a
 * fixed interval in the background. If a fetch fails (network issue, a bad
 * signature, a replayed/stale version), the previous cache is kept and the
 * site keeps serving exactly what it was already serving — it never going
 * offline, blanks its metadata, or guesses, just because RankSEO is
 * temporarily unreachable.
 */
export async function startRankSeoConnector(): Promise<void> {
  if (started) return;
  started = true;
  await rankseoClient.init();
  const tick = async () => {
    try {
      await rankseoClient.fetchManifest();
      await rankseoClient.heartbeat();
    } catch (error) {
      console.warn("[rankseo] manifest refresh failed; continuing to serve the cached manifest:", error);
    }
  };
  await tick();
  setInterval(tick, REFRESH_INTERVAL_MS);
}

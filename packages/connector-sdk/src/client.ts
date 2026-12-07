import { verifyManifestSignature } from "./signature.js";
import { InMemoryManifestStore } from "./store.js";
import {
  ManifestReplayError,
  ManifestVerificationError,
  type AppliedManifest,
  type ManifestEntry,
  type ManifestPayload,
  type ManifestStore,
  type SignedManifestResponse,
} from "./types.js";

export const SDK_VERSION = "0.1.0";

export interface ConnectorClientOptions {
  /** RankSEO API base, e.g. "https://app.rankseo.example/api/v1". */
  apiBaseUrl: string;
  /** The scoped bearer credential issued for this site (manifest_read is
   * always required; include heartbeat_write / ack_write only if this
   * process also calls those methods). */
  credential: string;
  /**
   * The site's Ed25519 public key, base64url-encoded. **Must** be
   * configured out of band (copied from the RankSEO dashboard into this
   * deployment's own configuration) rather than fetched from RankSEO at
   * runtime — trusting a key delivered over the same channel it is meant
   * to authenticate would make verification pointless.
   */
  publicKey: string;
  /** Defaults to an in-process-only store; pass a `FileManifestStore` (or
   * your own) so a restart does not lose the last-known-good manifest. */
  store?: ManifestStore;
  fetchImpl?: typeof fetch;
}

/**
 * The connector's only job: pull a signed manifest, verify it, cache it,
 * and look entries up by URL. It never pushes anything to RankSEO except a
 * heartbeat and an acknowledgement, and it never executes or renders
 * anything from the manifest beyond plain title/description strings — the
 * schema has no field through which markup or code could travel.
 */
export class ConnectorClient {
  private readonly apiBaseUrl: string;
  private readonly credential: string;
  private readonly publicKey: string;
  private readonly store: ManifestStore;
  private readonly fetchImpl: typeof fetch;
  private cached: AppliedManifest | null = null;
  // An index built once whenever the cache updates, not on every lookup -
  // lookup() runs on every single page render, so it must be O(1), not a
  // linear scan over every entry in the manifest (see
  // docs/PERFORMANCE_BENCHMARKS.md's connector-rendering-overhead
  // benchmark, which is exactly what caught this before it shipped as a
  // per-page-render cost that grows with site size).
  private cachedIndex: Map<string, ManifestEntry> | null = null;

  constructor(options: ConnectorClientOptions) {
    this.apiBaseUrl = options.apiBaseUrl.replace(/\/+$/, "");
    this.credential = options.credential;
    this.publicKey = options.publicKey;
    this.store = options.store ?? new InMemoryManifestStore();
    this.fetchImpl = options.fetchImpl ?? fetch;
  }

  /** Load whatever last-known-good manifest the store already has, so
   * `lookup()` can serve correctly immediately after a process restart,
   * before the first network fetch has had a chance to run. Call this once
   * at startup. */
  async init(): Promise<void> {
    this.cached = await this.store.load();
    this.rebuildIndex();
  }

  private rebuildIndex(): void {
    if (!this.cached) {
      this.cachedIndex = null;
      return;
    }
    this.cachedIndex = new Map(this.cached.payload.entries.map((entry) => [entry.url, entry]));
  }

  /** The verified, cached manifest — never makes a network call. This is
   * what a request handler should call on every page render; the network
   * fetch belongs in a background interval, not the request path. */
  getCached(): AppliedManifest | null {
    return this.cached;
  }

  /** Look up the override for one URL in the cached manifest. Returns
   * `undefined` when there is none — callers must fall back to the page's
   * own native metadata in that case, never to a blank title. */
  lookup(url: string): ManifestEntry | undefined {
    return this.cachedIndex?.get(url);
  }

  /**
   * Fetch, verify, and cache the current manifest. Throws
   * `ManifestVerificationError` on a bad signature and `ManifestReplayError`
   * if the server ever serves a version older than one already applied —
   * in both cases the previously cached manifest is left untouched, so a
   * failed or malicious fetch can never roll the live site backwards.
   */
  async fetchManifest(): Promise<ManifestPayload> {
    const response = await this.fetchImpl(`${this.apiBaseUrl}/connector/manifest`, {
      headers: { Authorization: `Bearer ${this.credential}` },
    });
    if (!response.ok) {
      throw new Error(`RankSEO manifest fetch failed: HTTP ${response.status}`);
    }
    const body = (await response.json()) as SignedManifestResponse;

    if (!verifyManifestSignature(this.publicKey, body.payload, body.signature)) {
      throw new ManifestVerificationError(
        "Manifest signature did not verify against the configured public key; the previously cached manifest was kept unchanged."
      );
    }

    if (this.cached && body.payload.version < this.cached.payload.version) {
      throw new ManifestReplayError(
        `Refusing to apply manifest version ${body.payload.version}: an already-applied version ` +
          `${this.cached.payload.version} is newer. This is the replay-protection check — a version ` +
          `must strictly increase to be applied.`
      );
    }

    if (this.cached && body.payload.version === this.cached.payload.version) {
      return this.cached.payload; // idempotent re-fetch of the same version, not an error
    }

    const applied: AppliedManifest = { payload: body.payload, signature: body.signature, appliedAt: new Date().toISOString() };
    await this.store.save(applied);
    this.cached = applied;
    this.rebuildIndex();
    return applied.payload;
  }

  async heartbeat(detail?: Record<string, unknown>): Promise<void> {
    await this.fetchImpl(`${this.apiBaseUrl}/connector/heartbeat`, {
      method: "POST",
      headers: { Authorization: `Bearer ${this.credential}`, "Content-Type": "application/json" },
      body: JSON.stringify({ sdk_version: SDK_VERSION, applied_manifest_version: this.cached?.payload.version ?? null, ...detail }),
    });
  }

  async acknowledge(versionNumber: number, applied: boolean, detail?: Record<string, unknown>): Promise<void> {
    await this.fetchImpl(`${this.apiBaseUrl}/connector/ack`, {
      method: "POST",
      headers: { Authorization: `Bearer ${this.credential}`, "Content-Type": "application/json" },
      body: JSON.stringify({ version_number: versionNumber, applied, detail }),
    });
  }
}

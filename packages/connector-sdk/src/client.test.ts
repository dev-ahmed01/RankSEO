import { describe, expect, it, vi } from "vitest";
import { ConnectorClient } from "./client.js";
import { InMemoryManifestStore } from "./store.js";
import { ManifestReplayError, ManifestVerificationError } from "./types.js";

// Two manifests for the same site, same keypair, versions 1 and 2 — signed
// by the real Python backend (rankseo/publish/signing.py), not fabricated.
const PUBLIC_KEY = "W7A3F8GEarPXz5p-vZIJODfKm-q9G9dZ08rxK9KctFU=";
const V1 = {
  payload: {
    schema_version: 1,
    site_id: "site_client_test",
    version: 1,
    issued_at: "2026-03-01T12:00:00+00:00",
    entries: [{ url: "https://example.test/a", title: "Title A v1", description: "d" }],
  },
  signature:
    "z413NdTF3UZXyhB55PTBKxpL2L72Gf4DUos4dDGgg4EFaa6iRTqW8CTKw6ttwtBlpNiJIG5D-18SoyhQFT8DDQ==",
};
const V2 = {
  payload: {
    schema_version: 1,
    site_id: "site_client_test",
    version: 2,
    issued_at: "2026-03-01T12:00:00+00:00",
    entries: [{ url: "https://example.test/a", title: "Title A v2", description: "d" }],
  },
  signature:
    "bxFGCKsMvy8bKMdwt-pWoy-nTU-UrWnCHGIqXcRKaEbPYn2aF0YEUMwviWnUV1Lic3B3G5y6FeIydYhWHPQ6CA==",
};

function fakeFetch(responses: unknown[]): typeof fetch {
  let call = 0;
  return vi.fn(async () => {
    const body = responses[Math.min(call, responses.length - 1)];
    call += 1;
    return new Response(JSON.stringify(body), { status: 200 });
  }) as unknown as typeof fetch;
}

describe("ConnectorClient", () => {
  it("fetches, verifies, and caches a manifest; lookup() then works with no network call", async () => {
    const fetchImpl = fakeFetch([V1]);
    const client = new ConnectorClient({
      apiBaseUrl: "https://rankseo.test/api/v1",
      credential: "token",
      publicKey: PUBLIC_KEY,
      fetchImpl,
    });
    const payload = await client.fetchManifest();
    expect(payload.version).toBe(1);
    expect(fetchImpl).toHaveBeenCalledTimes(1);

    const entry = client.lookup("https://example.test/a");
    expect(entry?.title).toBe("Title A v1");
    expect(client.lookup("https://example.test/unknown")).toBeUndefined();
    // lookup() must not have triggered a second network call.
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("upgrades to a strictly newer version", async () => {
    const fetchImpl = fakeFetch([V1, V2]);
    const client = new ConnectorClient({ apiBaseUrl: "https://rankseo.test/api/v1", credential: "t", publicKey: PUBLIC_KEY, fetchImpl });
    await client.fetchManifest();
    const second = await client.fetchManifest();
    expect(second.version).toBe(2);
    expect(client.lookup("https://example.test/a")?.title).toBe("Title A v2");
  });

  it("re-fetching the same version is a harmless no-op", async () => {
    const fetchImpl = fakeFetch([V1, V1]);
    const client = new ConnectorClient({ apiBaseUrl: "https://rankseo.test/api/v1", credential: "t", publicKey: PUBLIC_KEY, fetchImpl });
    await client.fetchManifest();
    const second = await client.fetchManifest();
    expect(second.version).toBe(1);
  });

  it("refuses an older version than one already applied (replay protection)", async () => {
    const fetchImpl = fakeFetch([V2, V1]);
    const client = new ConnectorClient({ apiBaseUrl: "https://rankseo.test/api/v1", credential: "t", publicKey: PUBLIC_KEY, fetchImpl });
    await client.fetchManifest();
    await expect(client.fetchManifest()).rejects.toThrow(ManifestReplayError);
    // The cache must be unaffected by the rejected replay attempt.
    expect(client.lookup("https://example.test/a")?.title).toBe("Title A v2");
  });

  it("rejects a manifest whose signature does not verify, and keeps the previous cache", async () => {
    const tampered = { payload: { ...V2.payload, entries: [{ ...V2.payload.entries[0], title: "INJECTED" }] }, signature: V2.signature };
    const fetchImpl = fakeFetch([V1, tampered]);
    const client = new ConnectorClient({ apiBaseUrl: "https://rankseo.test/api/v1", credential: "t", publicKey: PUBLIC_KEY, fetchImpl });
    await client.fetchManifest();
    await expect(client.fetchManifest()).rejects.toThrow(ManifestVerificationError);
    expect(client.lookup("https://example.test/a")?.title).toBe("Title A v1"); // unchanged
  });

  it("persists the applied manifest through a provided store, and init() restores it", async () => {
    const store = new InMemoryManifestStore();
    const fetchImpl = fakeFetch([V1]);
    const first = new ConnectorClient({ apiBaseUrl: "https://rankseo.test/api/v1", credential: "t", publicKey: PUBLIC_KEY, fetchImpl, store });
    await first.fetchManifest();

    // Simulate a process restart: a brand new client sharing the same store.
    const restarted = new ConnectorClient({ apiBaseUrl: "https://rankseo.test/api/v1", credential: "t", publicKey: PUBLIC_KEY, store });
    expect(restarted.getCached()).toBeNull();
    await restarted.init();
    expect(restarted.lookup("https://example.test/a")?.title).toBe("Title A v1");
  });

  it("heartbeat and acknowledge send authenticated POSTs with the expected bodies", async () => {
    const calls: { url: string; init: RequestInit }[] = [];
    const fetchImpl = vi.fn(async (url: string, init: RequestInit) => {
      calls.push({ url: String(url), init });
      return new Response("{}", { status: 200 });
    }) as unknown as typeof fetch;
    const client = new ConnectorClient({ apiBaseUrl: "https://rankseo.test/api/v1", credential: "secret-token", publicKey: PUBLIC_KEY, fetchImpl });

    await client.heartbeat({ ok: true });
    await client.acknowledge(3, true);

    expect(calls[0].url).toBe("https://rankseo.test/api/v1/connector/heartbeat");
    expect((calls[0].init.headers as Record<string, string>).Authorization).toBe("Bearer secret-token");
    expect(JSON.parse(String(calls[0].init.body))).toMatchObject({ ok: true });

    expect(calls[1].url).toBe("https://rankseo.test/api/v1/connector/ack");
    expect(JSON.parse(String(calls[1].init.body))).toMatchObject({ version_number: 3, applied: true });
  });
});

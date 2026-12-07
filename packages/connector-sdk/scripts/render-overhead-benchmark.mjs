// Connector rendering overhead benchmark (Batch 2.1, item 5).
//
// Measures the actual per-page-render cost the RankSEO connector SDK adds
// to a `generateMetadata`-style call, against the same call with no
// RankSEO involvement at all (the "native, no connector" baseline). The
// SDK never makes a network call on the request path (see
// ConnectorClient.lookup's own docs), so this measures exactly what that
// claim is worth in practice: an in-memory array lookup against the
// already-cached manifest, nothing more.
//
// Run: node scripts/render-overhead-benchmark.mjs

import { ConnectorClient } from "../dist/client.js";

const PAGE_COUNT = 2000; // distinct URLs in the cached manifest
const ITERATIONS = 200_000; // simulated page renders

function buildManifestPayload(pageCount) {
  const entries = [];
  for (let i = 0; i < pageCount; i++) {
    entries.push({
      url: `https://example.test/page-${i}`,
      title: `Optimised Title ${i}`,
      description: `Optimised description for page ${i}.`,
    });
  }
  return { schema_version: 1, site_id: "bench", version: 1, issued_at: new Date().toISOString(), entries };
}

async function main() {
  const manifestPayload = buildManifestPayload(PAGE_COUNT);

  // A client whose cache is pre-populated directly (bypassing signature
  // verification and network I/O, which are one-time, not per-render
  // costs) — this isolates exactly the per-render cost `lookup()` adds.
  const client = new ConnectorClient({
    apiBaseUrl: "https://unused.test", credential: "unused", publicKey: "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
  });
  // @ts-ignore - reaching into the private cache field is intentional here: a
  // real fetchManifest() would require a live signed payload, which is a
  // one-time cost already benchmarked separately (signature.test.ts); this
  // benchmark is specifically about the per-render lookup cost.
  client["cached"] = { payload: manifestPayload, signature: "unused", appliedAt: new Date().toISOString() };

  function nativeMetadataFor(url) {
    // The "no RankSEO at all" baseline: whatever the site's own code would
    // have done anyway (e.g. read from a CMS object already in memory).
    return { title: "Native Title", description: "Native description." };
  }

  function withoutRankSeo(url) {
    const native = nativeMetadataFor(url);
    return { title: native.title, description: native.description };
  }

  function withRankSeo(url) {
    const native = nativeMetadataFor(url);
    const override = client.lookup(url);
    return { title: override?.title ?? native.title, description: override?.description ?? native.description };
  }

  const urls = Array.from({ length: ITERATIONS }, (_, i) => `https://example.test/page-${i % PAGE_COUNT}`);

  // Warm up (JIT) before timing either path.
  for (let i = 0; i < 10_000; i++) {
    withoutRankSeo(urls[i % urls.length]);
    withRankSeo(urls[i % urls.length]);
  }

  let baselineTotal = 0;
  const baselineStart = process.hrtime.bigint();
  for (let i = 0; i < ITERATIONS; i++) {
    const result = withoutRankSeo(urls[i]);
    baselineTotal += result.title.length;
  }
  const baselineEnd = process.hrtime.bigint();

  let rankseoTotal = 0;
  const rankseoStart = process.hrtime.bigint();
  for (let i = 0; i < ITERATIONS; i++) {
    const result = withRankSeo(urls[i]);
    rankseoTotal += result.title.length;
  }
  const rankseoEnd = process.hrtime.bigint();

  const baselineNs = Number(baselineEnd - baselineStart);
  const rankseoNs = Number(rankseoEnd - rankseoStart);
  const baselinePerCallNs = baselineNs / ITERATIONS;
  const rankseoPerCallNs = rankseoNs / ITERATIONS;
  const overheadPerCallNs = rankseoPerCallNs - baselinePerCallNs;

  console.log(JSON.stringify({
    page_count_in_manifest: PAGE_COUNT,
    iterations: ITERATIONS,
    baseline_no_rankseo_ms_total: (baselineNs / 1e6).toFixed(2),
    with_rankseo_ms_total: (rankseoNs / 1e6).toFixed(2),
    baseline_ns_per_call: baselinePerCallNs.toFixed(1),
    with_rankseo_ns_per_call: rankseoPerCallNs.toFixed(1),
    rankseo_overhead_ns_per_call: overheadPerCallNs.toFixed(1),
    rankseo_overhead_us_per_call: (overheadPerCallNs / 1000).toFixed(3),
    note: "Both paths call nativeMetadataFor() identically; the only difference is the client.lookup() call. No network I/O in either path - that is the entire point of the pull-and-cache design.",
    // Prevent dead-code elimination of the measured work by the JIT.
    _checksum: baselineTotal + rankseoTotal,
  }, null, 2));
}

main();

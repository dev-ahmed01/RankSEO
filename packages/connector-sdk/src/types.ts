export interface ManifestEntry {
  url: string;
  title: string;
  description: string;
}

export interface ManifestPayload {
  schema_version: number;
  site_id: string;
  version: number;
  issued_at: string;
  entries: ManifestEntry[];
}

export interface SignedManifestResponse {
  payload: ManifestPayload;
  signature: string;
}

/** A verified manifest, cached locally as "last known good". */
export interface AppliedManifest {
  payload: ManifestPayload;
  signature: string;
  appliedAt: string;
}

/**
 * Where the connector keeps its last-known-good manifest between restarts.
 * `InMemoryManifestStore` (the default) only survives the current process;
 * use `FileManifestStore` (or your own implementation backed by whatever
 * your deployment already persists) so a restart does not lose it and the
 * connector can keep serving the last applied overrides even while
 * RankSEO, or the connector's network path to it, is unreachable.
 */
export interface ManifestStore {
  load(): Promise<AppliedManifest | null>;
  save(manifest: AppliedManifest): Promise<void>;
}

export class ManifestVerificationError extends Error {}
export class ManifestReplayError extends Error {}

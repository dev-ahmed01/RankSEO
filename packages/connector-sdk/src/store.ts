import { readFile, writeFile, mkdir } from "node:fs/promises";
import { dirname } from "node:path";
import type { AppliedManifest, ManifestStore } from "./types.js";

/** Default store: survives for the life of the process, nothing more. */
export class InMemoryManifestStore implements ManifestStore {
  private current: AppliedManifest | null = null;

  async load(): Promise<AppliedManifest | null> {
    return this.current;
  }

  async save(manifest: AppliedManifest): Promise<void> {
    this.current = manifest;
  }
}

/**
 * Persists the last-known-good manifest to a local JSON file, so a process
 * restart (a deploy, a crash, a container restart) does not lose it and
 * the connector can keep serving the last applied metadata immediately,
 * before it has had a chance to reach RankSEO again.
 */
export class FileManifestStore implements ManifestStore {
  constructor(private readonly filePath: string) {}

  async load(): Promise<AppliedManifest | null> {
    try {
      const raw = await readFile(this.filePath, "utf8");
      return JSON.parse(raw) as AppliedManifest;
    } catch {
      return null;
    }
  }

  async save(manifest: AppliedManifest): Promise<void> {
    await mkdir(dirname(this.filePath), { recursive: true });
    await writeFile(this.filePath, JSON.stringify(manifest, null, 2), "utf8");
  }
}

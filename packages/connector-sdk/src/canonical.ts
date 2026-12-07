/**
 * A deterministic JSON serialiser that byte-for-byte matches the server's
 * own canonicalisation (`rankseo/publish/manifests.py::canonical_bytes`,
 * i.e. Python's `json.dumps(payload, sort_keys=True, separators=(",", ":"),
 * ensure_ascii=True)`). Signature verification only works if both sides
 * serialise identically: sorted object keys, no insignificant whitespace,
 * and every non-ASCII character escaped as `\uXXXX` (including surrogate
 * pairs for characters above U+FFFF, exactly as Python's `ensure_ascii`
 * does). Do not replace this with `JSON.stringify` — it does none of this.
 */

export type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue };

function escapeString(value: string): string {
  let out = '"';
  for (const char of value) {
    const code = char.codePointAt(0) ?? 0;
    if (char === '"') out += '\\"';
    else if (char === "\\") out += "\\\\";
    else if (code === 0x08) out += "\\b";
    else if (code === 0x0c) out += "\\f";
    else if (code === 0x0a) out += "\\n";
    else if (code === 0x0d) out += "\\r";
    else if (code === 0x09) out += "\\t";
    else if (code < 0x20 || code > 0x7e) {
      if (code > 0xffff) {
        const high = Math.floor((code - 0x10000) / 0x400) + 0xd800;
        const low = ((code - 0x10000) % 0x400) + 0xdc00;
        out += `\\u${high.toString(16).padStart(4, "0")}\\u${low.toString(16).padStart(4, "0")}`;
      } else {
        out += `\\u${code.toString(16).padStart(4, "0")}`;
      }
    } else {
      out += char;
    }
  }
  return out + '"';
}

function serialise(value: unknown): string {
  if (value === null || value === undefined) return "null";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) {
      throw new Error("canonicalBytes: cannot serialise a non-finite number");
    }
    return JSON.stringify(value);
  }
  if (typeof value === "string") return escapeString(value);
  if (Array.isArray(value)) return `[${value.map(serialise).join(",")}]`;
  if (typeof value === "object") {
    const keys = Object.keys(value).sort();
    return `{${keys.map((key) => `${escapeString(key)}:${serialise((value as Record<string, unknown>)[key])}`).join(",")}}`;
  }
  throw new Error(`canonicalBytes: unsupported value type ${typeof value}`);
}

/**
 * The exact bytes that were (or must be) signed for a given payload. Takes
 * any JSON-shaped value — a plain object literal or a concrete interface
 * like `ManifestPayload` — not only the `JsonValue` union; the parameter is
 * intentionally `unknown` rather than `JsonValue` so callers never need an
 * unsafe cast just to pass a typed object in.
 */
export function canonicalBytes(payload: unknown): Uint8Array {
  return new TextEncoder().encode(serialise(payload));
}

/**
 * Ed25519 signature verification using Node's built-in `crypto` module —
 * no third-party cryptography dependency. The server hands the connector a
 * raw 32-byte Ed25519 public key, base64url-encoded; Node's `crypto`
 * requires it wrapped in a minimal SPKI/DER container to construct a
 * `KeyObject`, so this module does exactly that fixed 12-byte wrap and
 * nothing else — no key material is generated, stored, or trusted beyond
 * what the server sent for this request.
 */

import { createPublicKey, verify as cryptoVerify } from "node:crypto";
import { canonicalBytes } from "./canonical.js";

// The fixed ASN.1 DER prefix for an Ed25519 SubjectPublicKeyInfo: a
// SEQUENCE containing the Ed25519 AlgorithmIdentifier (OID 1.3.101.112) and
// a 32-byte BIT STRING for the raw public key. This prefix never varies —
// only the 32 raw key bytes that follow do.
const ED25519_SPKI_PREFIX = Uint8Array.from([
  0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00,
]);

function base64UrlToBytes(value: string): Uint8Array {
  const normalised = value.replace(/-/g, "+").replace(/_/g, "/");
  return new Uint8Array(Buffer.from(normalised, "base64"));
}

/**
 * Verify that `signatureB64` is a valid Ed25519 signature of the canonical
 * bytes of `payload`, under `publicKeyB64`. Never throws on malformed
 * input — a malformed key or signature is simply not a valid signature.
 */
export function verifyManifestSignature(
  publicKeyB64: string,
  payload: unknown,
  signatureB64: string
): boolean {
  try {
    const rawPublicKey = base64UrlToBytes(publicKeyB64);
    if (rawPublicKey.length !== 32) return false;
    const der = Buffer.concat([Buffer.from(ED25519_SPKI_PREFIX), Buffer.from(rawPublicKey)]);
    const publicKey = createPublicKey({ key: der, format: "der", type: "spki" });
    const signature = Buffer.from(base64UrlToBytes(signatureB64));
    const data = Buffer.from(canonicalBytes(payload));
    return cryptoVerify(null, data, publicKey, signature);
  } catch {
    return false;
  }
}

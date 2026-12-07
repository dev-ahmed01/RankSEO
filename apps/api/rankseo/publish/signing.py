"""Ed25519 manifest signing.

Uses the ``cryptography`` package already pinned for Fernet (OAuth token
encryption) — no new dependency. Every site gets its own keypair, generated
once at connector installation (``issue_keypair``) and rotatable
(``rotate_keypair``, which immediately invalidates the old public key for
verification purposes — any manifest signed with the old key becomes
unverifiable going forward).

The private key is Fernet-encrypted before it is ever written to the
database and is never logged, returned in an API response, or sent to the
connector. The connector only ever receives the **public** key, over the
same authenticated channel as the manifest itself, and verifies signatures
with it — it never needs, and is never given, the private key.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from ..security import decrypt_secret, encrypt_secret


@dataclass(slots=True)
class Keypair:
    public_key_b64: str
    private_key_encrypted: str


def issue_keypair() -> Keypair:
    private_key = ed25519.Ed25519PrivateKey.generate()
    public_key = private_key.public_key()
    private_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_bytes = public_key.public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
    )
    return Keypair(
        public_key_b64=base64.urlsafe_b64encode(public_bytes).decode(),
        private_key_encrypted=encrypt_secret(base64.urlsafe_b64encode(private_bytes).decode()),
    )


def _load_private_key(encrypted: str) -> ed25519.Ed25519PrivateKey:
    raw = base64.urlsafe_b64decode(decrypt_secret(encrypted).encode())
    return ed25519.Ed25519PrivateKey.from_private_bytes(raw)


def _load_public_key(public_key_b64: str) -> ed25519.Ed25519PublicKey:
    raw = base64.urlsafe_b64decode(public_key_b64.encode())
    return ed25519.Ed25519PublicKey.from_public_bytes(raw)


def sign(private_key_encrypted: str, payload_bytes: bytes) -> str:
    """Return a base64url-encoded Ed25519 signature over ``payload_bytes``."""
    private_key = _load_private_key(private_key_encrypted)
    signature = private_key.sign(payload_bytes)
    return base64.urlsafe_b64encode(signature).decode()


def verify(public_key_b64: str, payload_bytes: bytes, signature_b64: str) -> bool:
    """True only if ``signature_b64`` is a valid Ed25519 signature of
    ``payload_bytes`` under the given public key. Never raises on a bad
    signature or malformed input — callers get a clean boolean."""
    try:
        public_key = _load_public_key(public_key_b64)
        signature = base64.urlsafe_b64decode(signature_b64.encode())
        public_key.verify(signature, payload_bytes)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False

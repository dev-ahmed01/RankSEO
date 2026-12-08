"""Password hashing, session tokens, CSRF, and at-rest token encryption."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken

from .config import get_settings

# Argon2id parameters: OWASP-recommended baseline (19 MiB, t=2, p=1).
_hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1, hash_len=32, salt_len=16)

MIN_PASSWORD_LENGTH = 12
TOKEN_BYTES = 32


class PasswordPolicyError(ValueError):
    pass


def validate_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters long")
    if len(password) > 256:
        raise PasswordPolicyError("Password must be at most 256 characters long")
    classes = sum(
        [
            any(c.islower() for c in password),
            any(c.isupper() for c in password),
            any(c.isdigit() for c in password),
            any(not c.isalnum() for c in password),
        ]
    )
    if classes < 3:
        raise PasswordPolicyError(
            "Password must combine at least three of: lower case, upper case, digits, symbols"
        )


def hash_password(password: str) -> str:
    validate_password(password)
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:  # pragma: no cover - defensive
        return True


def generate_token(nbytes: int = TOKEN_BYTES) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    """Keyed hash so a database leak alone cannot be replayed against the app."""
    settings = get_settings()
    return hmac.new(settings.secret_key.encode(), token.encode(), hashlib.sha256).hexdigest()


def constant_time_equals(left: str, right: str) -> bool:
    return hmac.compare_digest(left, right)


def hmac_sign(secret: str, body: bytes) -> str:
    """HMAC-SHA256 over the raw request body, hex-encoded. Used for
    Phase 10's conversion webhook and anywhere else an inbound payload
    needs sender authentication without a bearer token (the signature
    proves possession of the per-site secret, not just knowledge of a
    static token value that could leak in a log)."""
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def verify_hmac_signature(secret: str, body: bytes, signature: str) -> bool:
    return constant_time_equals(hmac_sign(secret, body), signature)


def hash_ip(ip: str | None) -> str | None:
    if not ip:
        return None
    settings = get_settings()
    return hmac.new(settings.secret_key.encode(), f"ip::{ip}".encode(), hashlib.sha256).hexdigest()[:32]


def stable_hash(value: str) -> str:
    """Non-keyed stable hash used for dataset dedupe keys (not a secret)."""
    return hashlib.sha1(value.encode("utf-8"), usedforsecurity=False).hexdigest()[:40]


def _fernet() -> Fernet:
    return Fernet(get_settings().effective_token_key.encode())


def encrypt_secret(plaintext: str | None) -> str | None:
    if plaintext is None:
        return None
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt_secret(ciphertext: str | None) -> str | None:
    if not ciphertext:
        return None
    try:
        return _fernet().decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:  # pragma: no cover - wrong key / tampering
        raise RuntimeError("Stored token could not be decrypted; check RANKSEO_TOKEN_ENCRYPTION_KEY") from exc


def session_expiry(now: datetime | None = None) -> datetime:
    settings = get_settings()
    base = now or datetime.now(timezone.utc)
    return base + timedelta(hours=settings.session_ttl_hours)


def pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, code_challenge) for OAuth PKCE S256."""
    import base64

    verifier = secrets.token_urlsafe(64)[:128]
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return verifier, challenge


def redact(value: str | None, keep: int = 4) -> str:
    """Render a credential-like value safe to log."""
    if not value:
        return ""
    if len(value) <= keep:
        return "*" * len(value)
    return "*" * (len(value) - keep) + value[-keep:]

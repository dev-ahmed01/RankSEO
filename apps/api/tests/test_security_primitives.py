"""Password hashing, token handling and secret encryption."""

from __future__ import annotations

import pytest

from rankseo.security import (
    PasswordPolicyError,
    decrypt_secret,
    encrypt_secret,
    hash_password,
    hash_token,
    pkce_pair,
    redact,
    validate_password,
    verify_password,
)


def test_argon2id_hash_round_trips_and_is_salted():
    password = "CorrectHorse!2026"
    first = hash_password(password)
    second = hash_password(password)
    assert first != second, "each hash must use a fresh salt"
    assert first.startswith("$argon2id$")
    assert verify_password(password, first)
    assert verify_password(password, second)
    assert not verify_password("wrong-password-entirely", first)


def test_password_hash_never_contains_the_password():
    password = "Unmistakable!Token2026"
    assert password not in hash_password(password)


@pytest.mark.parametrize(
    "password",
    ["short", "alllowercaseletters", "ALLUPPERCASELETTERS", "123456789012", "aaaaaaaaaaaa"],
)
def test_weak_passwords_are_rejected(password):
    with pytest.raises(PasswordPolicyError):
        validate_password(password)


def test_strong_password_accepted():
    validate_password("Str0ng-Passphrase!")


def test_verify_password_tolerates_malformed_hash():
    assert verify_password("anything", "not-a-hash") is False


def test_token_hash_is_keyed_and_deterministic():
    assert hash_token("abc") == hash_token("abc")
    assert hash_token("abc") != hash_token("abd")
    assert len(hash_token("abc")) == 64
    assert "abc" not in hash_token("abc")


def test_secret_encryption_round_trip():
    plaintext = "1//refresh-token-value"
    ciphertext = encrypt_secret(plaintext)
    assert ciphertext is not None
    assert plaintext not in ciphertext
    assert decrypt_secret(ciphertext) == plaintext
    assert encrypt_secret(None) is None
    assert decrypt_secret(None) is None


def test_encryption_is_non_deterministic():
    assert encrypt_secret("same") != encrypt_secret("same")


def test_pkce_pair_is_s256_and_url_safe():
    verifier, challenge = pkce_pair()
    assert 43 <= len(verifier) <= 128
    assert "=" not in challenge
    assert "+" not in challenge and "/" not in challenge


def test_redact_keeps_only_a_suffix():
    assert redact("supersecretvalue") == "************alue"
    assert redact("abc") == "***"
    assert redact(None) == ""

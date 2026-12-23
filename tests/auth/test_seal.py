"""Unit tests for the shared AES-GCM SecretSealer with key rotation and MFA reuse."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from beanie._b64 import b64url_decode, b64url_encode
from beanie.auth import (
    MFA,
    Auth,
    Identifier,
    Identifiers,
    MFARealm,
    Secrets,
    Session,
    Token,
    TokenSettings,
    User,
)
from beanie.auth._seal import SEAL_VERSION, SecretSealer, key_id
from beanie.exceptions import AuthSetupError, BeanieError

pytestmark = pytest.mark.unit

NEW = "n" * 40
OLD = "o" * 40
OLDER = "d" * 40
OTHER = "x" * 40


class SealUser(User):
    pass


class SealIdentifier(Identifier):
    pass


class SealToken(Token):
    pass


def test_seal_and_unseal_round_trip_including_empty_plaintext() -> None:
    ring = Secrets(current=NEW)
    sealer = SecretSealer.from_secrets(ring, "admin.keys")
    aad = b"user-1:openai"

    first = sealer.seal("sk-live-secret-1", aad=aad)
    second = sealer.seal("sk-live-secret-1", aad=aad)

    expected_prefix = f"{SEAL_VERSION}{key_id(ring.derive('admin.keys'))}:"
    assert first.startswith(expected_prefix)
    assert second.startswith(expected_prefix)
    assert first != second  # random 12-byte nonce each seal
    assert sealer.unseal(first, aad=aad) == ("sk-live-secret-1", False)

    # Empty string plaintext round-trips cleanly.
    empty_sealed = sealer.seal("", aad=aad)
    assert sealer.unseal(empty_sealed, aad=aad) == ("", False)


def test_unseal_with_multiple_previous_secrets_flags_rotation() -> None:
    aad = b"user-2:anthropic"
    older_sealer = SecretSealer.from_secrets(
        Secrets(current=OLDER), "admin.keys"
    )
    old_sealer = SecretSealer.from_secrets(Secrets(current=OLD), "admin.keys")
    sealed_older = older_sealer.seal("sk-ant-older", aad=aad)
    sealed_old = old_sealer.seal("sk-ant-old", aad=aad)

    rotated_sealer = SecretSealer.from_secrets(
        Secrets(current=NEW, previous=(OLD, OLDER)), "admin.keys"
    )
    assert rotated_sealer.unseal(sealed_old, aad=aad) == ("sk-ant-old", True)
    assert rotated_sealer.unseal(sealed_older, aad=aad) == (
        "sk-ant-older",
        True,
    )

    resealed = rotated_sealer.seal("sk-ant-old", aad=aad)
    assert rotated_sealer.unseal(resealed, aad=aad) == ("sk-ant-old", False)


def test_unseal_rejects_wrong_aad_wrong_key_corrupt_or_truncated() -> None:
    ring = Secrets(current=NEW)
    sealer = SecretSealer.from_secrets(ring, "admin.keys")
    other = SecretSealer.from_secrets(Secrets(current=OTHER), "admin.keys")
    kid = key_id(ring.derive("admin.keys"))
    aad = b"user-3:provider"
    sealed = sealer.seal("secret-value", aad=aad)

    assert sealer.unseal("", aad=aad) is None
    assert sealer.unseal(sealed, aad=b"user-3:other") is None
    assert other.unseal(sealed, aad=aad) is None
    assert sealer.unseal("v2:" + sealed[len(SEAL_VERSION) :], aad=aad) is None
    assert sealer.unseal(f"{SEAL_VERSION}no-colon-body", aad=aad) is None
    assert sealer.unseal(f"{SEAL_VERSION}deadbeef:AAAA", aad=aad) is None
    assert sealer.unseal(f"{SEAL_VERSION}{kid}:!!!", aad=aad) is None
    # Truncated payload shorter than 12-byte nonce
    assert sealer.unseal(f"{SEAL_VERSION}{kid}:AAAA", aad=aad) is None
    # Tampered ciphertext byte (XOR a payload byte so we never hit unused base64 padding bits)
    prefix, body = sealed.rsplit(":", 1)
    tampered = bytearray(b64url_decode(body))
    tampered[-1] ^= 0x01
    flipped = f"{prefix}:{b64url_encode(bytes(tampered))}"
    assert sealer.unseal(flipped, aad=aad) is None


def test_sealer_rejects_empty_keys_wrong_key_length_and_empty_label() -> None:
    with pytest.raises(AuthSetupError) as empty_err:
        SecretSealer(())
    assert isinstance(empty_err.value, BeanieError)
    assert "at least one" in str(empty_err.value).lower()
    assert "Secrets.derive_all" in (empty_err.value.beanie_hint or "")

    # 16 bytes is valid for AES-128 in cryptography, so this proves SecretSealer enforces 32-byte AES-256 keys.
    with pytest.raises(AuthSetupError) as short_err:
        SecretSealer((b"a" * 16,))
    assert isinstance(short_err.value, BeanieError)
    assert "32" in str(short_err.value)
    assert "32-byte" in (short_err.value.beanie_hint or "")

    # Wrong-length key in a non-first slot is also refused.
    with pytest.raises(AuthSetupError) as second_err:
        SecretSealer((b"a" * 32, b"b" * 16))
    assert isinstance(second_err.value, BeanieError)
    assert "32" in str(second_err.value)
    assert "32-byte" in (second_err.value.beanie_hint or "")

    # Empty purpose label is refused via Secrets.derive_all with a hint.
    with pytest.raises(AuthSetupError) as label_err:
        SecretSealer.from_secrets(Secrets(current=NEW), "")
    assert isinstance(label_err.value, BeanieError)
    assert "label" in str(label_err.value).lower()
    assert "mfa.seal" in (label_err.value.beanie_hint or "")


def test_mfa_uses_shared_secret_sealer() -> None:
    ring = Secrets(current=NEW, previous=(OLD,))
    auth: Auth[SealUser] = Auth(
        user_model=SealUser,
        identifier_model=SealIdentifier,
        token_model=SealToken,
        identifiers=[Identifiers.email()],
        secrets=ring,
        tokens=TokenSettings(policies={"web": Session()}),
        mfa=MFARealm.required(),
    )
    mfa = MFA(auth, issuer="beanie-test")
    user = SimpleNamespace(id="user-9")

    assert isinstance(mfa._sealer, SecretSealer)
    assert not hasattr(mfa, "_aesgcm")
    assert not hasattr(mfa, "_seal_key")
    assert not hasattr(mfa, "_seal_keys")

    # MFA._seal output is unsealed by SecretSealer and vice versa (including rotation).
    sealer = SecretSealer.from_secrets(ring, "mfa.seal")
    old_sealer = SecretSealer.from_secrets(Secrets(current=OLD), "mfa.seal")
    aad = b"user-9:totp"

    mfa_sealed = mfa._seal(user, "JBSWY3DPEHPK3PXP")
    assert sealer.unseal(mfa_sealed, aad=aad) == ("JBSWY3DPEHPK3PXP", False)

    old_sealed = old_sealer.seal("JBSWY3DPEHPK3PXP", aad=aad)
    assert mfa._unseal(user, old_sealed) == ("JBSWY3DPEHPK3PXP", True)

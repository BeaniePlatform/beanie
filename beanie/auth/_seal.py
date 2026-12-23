"""Shared AES-256-GCM sealing and unsealing with key rotation.

Derived keys come from `Secrets.derive_all(label)`: the first key seals new
values, and every key (current plus previous) can open existing values so
rotating the secret does not lock out stored secrets.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Sequence

from beanie._b64 import b64url_decode, b64url_encode
from beanie._optional import require
from beanie.auth._secrets import Secrets
from beanie.exceptions import AuthSetupError

SEAL_VERSION = "v1:"
KEY_BYTES = 32
NONCE_BYTES = 12


def key_id(key: bytes) -> str:
    """Short opaque identifier for a derived key, safe to store beside ciphertext."""
    return hashlib.sha256(b"kid:" + key).hexdigest()[:8]


class SecretSealer:
    """Seals and unseals text values with AES-256-GCM and AAD binding."""

    def __init__(
        self, keys: Sequence[bytes], *, extra: str = "auth-jwt"
    ) -> None:
        if not keys:
            raise AuthSetupError(
                "SecretSealer requires at least one 32-byte key",
                hint="Build keys with Secrets.derive_all(label) and pass them to SecretSealer.",
            )
        for key in keys:
            if not isinstance(key, bytes) or len(key) != KEY_BYTES:
                raise AuthSetupError(
                    f"each sealing key must be {KEY_BYTES} bytes",
                    hint="Derive 32-byte keys with Secrets.derive_all(label).",
                )
        aead = require(
            "cryptography.hazmat.primitives.ciphers.aead", extra=extra
        )
        exc = require("cryptography.exceptions", extra=extra)
        self._aesgcm = aead.AESGCM
        self._invalid_tag = exc.InvalidTag
        self._current = keys[0]
        self._current_kid = key_id(self._current)
        self._keys: dict[str, bytes] = {key_id(key): key for key in keys}

    @classmethod
    def from_secrets(
        cls,
        secret_ring: Secrets,
        label: str,
        *,
        extra: str = "auth-jwt",
    ) -> SecretSealer:
        """Build a sealer from a `Secrets` ring for a specific purpose `label`."""
        return cls(secret_ring.derive_all(label), extra=extra)

    def seal(self, plaintext: str, *, aad: bytes) -> str:
        """Encrypt `plaintext` with the current key and bind it to `aad`."""
        nonce = secrets.token_bytes(NONCE_BYTES)
        sealed = self._aesgcm(self._current).encrypt(
            nonce, plaintext.encode("utf-8"), aad
        )
        return f"{SEAL_VERSION}{self._current_kid}:" + b64url_encode(
            nonce + sealed
        )

    def unseal(self, token: str, *, aad: bytes) -> tuple[str, bool] | None:
        """Open `token` with `aad`; return `(plaintext, rotated)` or `None`."""
        if not token.startswith(SEAL_VERSION):
            return None
        kid, sep, body = token[len(SEAL_VERSION) :].partition(":")
        if not sep:
            return None
        key = self._keys.get(kid)
        if key is None:
            return None
        try:
            raw = b64url_decode(body)
            if len(raw) < NONCE_BYTES:
                return None
            plaintext = self._aesgcm(key).decrypt(
                raw[:NONCE_BYTES], raw[NONCE_BYTES:], aad
            )
        except (self._invalid_tag, ValueError):
            return None
        return plaintext.decode("utf-8"), key != self._current

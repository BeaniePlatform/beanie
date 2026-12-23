"""Seal and open a value with an algorithm of the own backend.

The stored value (the name of the key is stored in the header, with algorithm
IDs reserved for post-quantum public-key suites):

    format (1 byte, now 1)
    algorithm id (1 byte: 1 AesGcm256, 2 ChaCha20Poly1305, 3 AesGcmSiv,
                  4 AesSiv; 0x80 and up are reserved for public-key suites)
    length of the key name (2 bytes, big endian), the name (utf-8)
    version of the key (1 byte)
    body: nonce (12 bytes) and ciphertext with tag; AesSiv has no nonce

Everything before the body and the context of the field ("Model.field") are
authenticated data, so a value cannot be moved to another field or turned
into another algorithm by editing the header. The context never holds the id
of the document: AesSiv must give one ciphertext for one value so that an
equality search can find it. A value that cannot be opened is a
`StoredDataError` that never holds the value or the key.
"""

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from beanie._odm.fields.encrypted import (
    AesGcm256,
    AesGcmSiv,
    AesSiv,
    ChaCha20Poly1305,
)
from beanie._optional import require
from beanie.exceptions import (
    StoredDataError,
    UsageError,
)

FORMAT = 1
NONCE_SIZE = 12
PUBLIC_KEY_IDS = 0x80
MAX_NAME_BYTES = 0xFFFF

Algorithm = AesGcm256 | ChaCha20Poly1305 | AesGcmSiv | AesSiv

# never reuse an id: a stored value keeps its id for ever
_IDS: dict[type, int] = {
    AesGcm256: 1,
    ChaCha20Poly1305: 2,
    AesGcmSiv: 3,
    AesSiv: 4,
}
_BY_ID: dict[int, Algorithm] = {
    1: AesGcm256(),
    2: ChaCha20Poly1305(),
    3: AesGcmSiv(),
    4: AesSiv(),
}
# AES-256 everywhere; AesSiv holds two AES-256 keys
_KEY_SIZES: dict[type, int] = {
    AesGcm256: 32,
    ChaCha20Poly1305: 32,
    AesGcmSiv: 32,
    AesSiv: 64,
}


@dataclass(frozen=True)
class Header:
    """What the front of a stored value says."""

    algorithm: Algorithm
    key_name: str
    version: int
    size: int


def key_size(algorithm: Algorithm) -> int:
    """The size in bytes of the key an algorithm takes."""
    try:
        return _KEY_SIZES[type(algorithm)]
    except KeyError:
        raise UsageError(
            f"{algorithm!r} is not an algorithm of the own backend",
            hint="Use AesGcm256(), ChaCha20Poly1305(), AesGcmSiv() or "
            "AesSiv().",
        ) from None


def _ciphers() -> Any:
    """The module of `cryptography` that holds the four ciphers."""
    return require(
        "cryptography.hazmat.primitives.ciphers.aead", extra="encryption"
    )


def _cipher(algorithm: Algorithm, key: bytes) -> Any:
    aead = _ciphers()
    kind = type(algorithm)
    if kind is AesGcm256:
        return aead.AESGCM(key)
    if kind is ChaCha20Poly1305:
        return aead.ChaCha20Poly1305(key)
    if kind is AesGcmSiv:
        return aead.AESGCMSIV(key)
    return aead.AESSIV(key)


def _header_bytes(algorithm: Algorithm, key_name: str, version: int) -> bytes:
    name = key_name.encode()
    if not name or len(name) > MAX_NAME_BYTES:
        raise UsageError(
            "the name of a key is a short text",
            hint='Write a name such as "Person.card".',
        )
    if not 0 <= version <= 255:
        raise UsageError(
            "the version of a key is a number from 0 to 255",
            hint="Use the version of the key you seal with (0 for the first).",
        )
    return (
        bytes([FORMAT, _IDS[type(algorithm)]])
        + len(name).to_bytes(2, "big")
        + name
        + bytes([version])
    )


def _data(header: bytes, context: str) -> list[bytes]:
    return [header, context.encode()]


def _aad(header: bytes, context: str) -> bytes:
    """One byte string for the AEADs: the header and the context with its
    length, so the two cannot run into each other."""
    text = context.encode()
    return header + len(text).to_bytes(4, "big") + text


def seal(
    algorithm: Algorithm,
    key: bytes,
    key_name: str,
    context: str,
    plain: bytes,
    *,
    version: int = 0,
) -> bytes:
    """Seal `plain` with `key`. `key_name` and `version` are written in the
    value, `context` ("Model.field") is authenticated but not written."""
    size = key_size(algorithm)
    if not isinstance(key, bytes) or len(key) != size:
        raise UsageError(
            f"{type(algorithm).__name__} takes a key of {size} bytes",
            hint="Keys come from Keys(root=...), which makes them "
            "the right size.",
        )
    header = _header_bytes(algorithm, key_name, version)
    cipher = _cipher(algorithm, key)
    if isinstance(algorithm, AesSiv):
        return header + cipher.encrypt(plain, _data(header, context))
    nonce = os.urandom(NONCE_SIZE)
    return header + nonce + cipher.encrypt(nonce, plain, _aad(header, context))


def _broken(message: str, hint: str) -> StoredDataError:
    return StoredDataError(message, hint=hint)


def header_of(envelope: bytes) -> Header:
    """Read the front of a stored value: the algorithm, the name and the
    version of the key, and where the body starts."""
    if len(envelope) < 4:
        raise _broken(
            "an encrypted value is too short to be one",
            "The stored value is cut or was not written by Beanie.",
        )
    if envelope[0] != FORMAT:
        raise _broken(
            f"an encrypted value has format {envelope[0]}: it was written "
            "by a newer Beanie",
            "Update Beanie to read it.",
        )
    algorithm_id = envelope[1]
    if algorithm_id >= PUBLIC_KEY_IDS:
        raise _broken(
            f"an encrypted value uses algorithm {algorithm_id} (a public "
            "key): not supported yet",
            "Public-key fields come in a later version of Beanie.",
        )
    algorithm = _BY_ID.get(algorithm_id)
    if algorithm is None:
        raise _broken(
            f"an encrypted value uses algorithm {algorithm_id}: it was "
            "written by a newer Beanie",
            "Update Beanie to read it.",
        )
    length = int.from_bytes(envelope[2:4], "big")
    end = 4 + length
    if length == 0 or len(envelope) < end + 1:
        raise _broken(
            "an encrypted value is too short to be one",
            "The stored value is cut or was not written by Beanie.",
        )
    try:
        name = envelope[4:end].decode()
    except UnicodeDecodeError:
        raise _broken(
            "an encrypted value has a key name that is not text",
            "The stored value was changed or was not written by Beanie.",
        ) from None
    return Header(algorithm, name, envelope[end], end + 1)


def unseal(
    envelope: bytes,
    key_for: Callable[[str, int], bytes],
    context: str,
) -> bytes:
    """Open a stored value. `key_for(name, version)` gives the key the value
    names; `context` must be the one it was sealed with."""
    header = header_of(envelope)
    key = key_for(header.key_name, header.version)
    front = envelope[: header.size]
    body = envelope[header.size :]
    cipher = _cipher(header.algorithm, key)
    # after the cipher: the library is there when this line runs
    from cryptography.exceptions import InvalidTag

    try:
        if isinstance(header.algorithm, AesSiv):
            return bytes(cipher.decrypt(body, _data(front, context)))
        if len(body) < NONCE_SIZE:
            raise _broken(
                "an encrypted value is too short to be one",
                "The stored value is cut or was not written by Beanie.",
            )
        return bytes(
            cipher.decrypt(
                body[:NONCE_SIZE], body[NONCE_SIZE:], _aad(front, context)
            )
        )
    except StoredDataError:
        raise
    except (InvalidTag, ValueError):
        # what the library says is not shown: it is the answer "no" only
        raise _broken(
            "an encrypted value could not be opened: the key is not the "
            f"one that sealed it, or the value or its field "
            f"({context}) was changed",
            "Check the key (Keys(root=...)) and that the value was not "
            "copied from another field or edited.",
        ) from None

"""The key derivation of the own backend.

A key for a field is derived from the root of `Keys(root=...)` with
HKDF-SHA256 (RFC 5869): the algorithm, the name of the key and its version
are the context, so two names, two algorithms or two versions never share a
key (also not a part of one: a 64-byte AesSiv key is not the 32-byte key of
AesGcm256 plus more). The name is "Model.field" unless the field pins one
(`Encrypted(..., key="tokens")`).
"""

import base64
import binascii
import os

from pydantic import ValidationError

from beanie._b64 import b64url_decode
from beanie._encryption._backend import Algorithm, key_size
from beanie._env_names import EnvName
from beanie._odm.fields.encrypted import Keys
from beanie._odm.fields.sensitive_value import Sensitive
from beanie._optional import require
from beanie.exceptions import UsageError

# the salt names the use and the format of the derivation: a change of it or
# of the context below orphans every stored value, so it needs a new format
SALT = b"beanie/encryption/1"

_KEY_EXAMPLE = (
    '`python -c "import base64, secrets; '
    'print(base64.b64encode(secrets.token_bytes(32)).decode())"`'
)


def decode_root_key(text: str, *, source: str = EnvName.KEYS) -> Keys:
    """Decode a base64 (standard or urlsafe) encryption root key into `Keys`."""
    cleaned = text.strip()
    try:
        if "+" in cleaned or "/" in cleaned:
            raw = base64.b64decode(cleaned, validate=True)
        else:
            stripped = cleaned.rstrip("=")
            if len(cleaned) != len(stripped) and len(cleaned) % 4 != 0:
                raise binascii.Error("invalid base64 padding")
            raw = b64url_decode(stripped)
    except (binascii.Error, ValueError) as error:
        raise UsageError(
            f"invalid base64 encryption root key in {source}",
            hint=f"Encode at least 32 random bytes with base64, for example {_KEY_EXAMPLE}.",
        ) from error
    try:
        return Keys(root=Sensitive(raw))
    except ValidationError as error:
        raise UsageError(
            f"encryption root key in {source} is too short (need at least 32 bytes)",
            hint=f"Make one with {_KEY_EXAMPLE}.",
        ) from error


def encode_root_key(keys: Keys) -> str:
    """Encode `Keys` as standard base64 text for passing to a child process."""
    return base64.b64encode(keys.root.reveal()).decode("ascii")


def raw_key_from_env(env_name: str = EnvName.KEYS) -> str | None:
    """Return the trimmed root key text from `env_name` (default `BEANIE_KEYS`), or None."""
    return os.environ.get(env_name, "").strip() or None


def keys_from_env(env_name: str = EnvName.KEYS) -> Keys | None:
    """Load `Keys` from `env_name` (default `BEANIE_KEYS`), or None when unset."""
    value = raw_key_from_env(env_name)
    if value is None:
        return None
    return decode_root_key(value, source=env_name)


def derive(
    keys: Keys, algorithm: Algorithm, name: str, version: int = 0
) -> bytes:
    """The key of `name` for `algorithm`: as long as the algorithm takes."""
    hashes = require(
        "cryptography.hazmat.primitives.hashes", extra="encryption"
    )
    HKDF = require(
        "cryptography.hazmat.primitives.kdf.hkdf", extra="encryption"
    ).HKDF
    kind = type(algorithm).__name__.encode()
    label = name.encode()
    context = (
        len(kind).to_bytes(1, "big")
        + kind
        + len(label).to_bytes(4, "big")
        + label
        + bytes([version])
    )
    return HKDF(
        algorithm=hashes.SHA256(),
        length=key_size(algorithm),
        salt=SALT,
        info=context,
    ).derive(keys.root.reveal())

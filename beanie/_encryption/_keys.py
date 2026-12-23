"""The key derivation of the own backend.

A key for a field is derived from the root of `Keys(root=...)` with
HKDF-SHA256 (RFC 5869): the algorithm, the name of the key and its version
are the context, so two names, two algorithms or two versions never share a
key (also not a part of one: a 64-byte AesSiv key is not the 32-byte key of
AesGcm256 plus more). The name is "Model.field" unless the field pins one
(`Encrypted(..., key="tokens")`).
"""

from beanie._encryption._backend import Algorithm, key_size
from beanie._odm.fields.encrypted import Keys
from beanie._optional import require

# the salt names the use and the format of the derivation: a change of it or
# of the context below orphans every stored value, so it needs a new format
SALT = b"beanie/encryption/1"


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
